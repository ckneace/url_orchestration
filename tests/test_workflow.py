"""Deterministic mock-agent tests. No test in this file invokes Codex or Maven."""

import copy
import threading
from contextlib import contextmanager
from graphlib import CycleError

import pytest
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.types import Command

from orchestration.graph import build_graph
from orchestration.nodes import Nodes
from orchestration.plan import validate_plan


def task(key, role, dependencies=()):
    return {"id": key, "role": role, "description": f"Produce {key}", "depends_on": list(dependencies),
            "files": [f"{key}.txt"], "acceptance": [f"Verify {key}"]}


def plan():
    return {"question": "", "overview": "A small sample change", "api": "One operation", "schema": "One table",
            "inspected_files": ["pom.xml"], "tasks": [
                task("service", "implementation"), task("tests", "acceptance"),
                task("guide", "documentation", ["service", "tests"])]}


class MockAgent:
    def __init__(self):
        self.proposals = [plan()]
        self.calls = []
        self.head = "base"
        self.count = 0
        self.validations = [True]
        self.restores = []
        self.barrier = None

    def plan(self, requirement, revision, feedback, previous_plan):
        self.calls.append(("plan", requirement))
        return copy.deepcopy(self.proposals.pop(0))

    def work(self, requirement, task, revision, artifacts, attempt, failure=""):
        key = task["id"]
        self.calls.append(("work", key, attempt, failure))
        if self.barrier and key in {"service", "tests"} and attempt == 1:
            self.barrier.wait(5)
        return {"task_id": key, "revision": revision, "artifact": key + ".json", "files": task["files"]}

    def integrate(self, revision, results):
        self.count += 1
        self.head = f"commit-{self.count}"
        self.calls.append(("join", sorted(r["task_id"] for r in results)))
        return self.head

    def validate(self, revision):
        self.calls.append(("validate", revision))
        ok = self.validations.pop(0)
        return {"ok": ok, "output": "passed" if ok else "expected 4, received 3", "exit_code": int(not ok)}

    def rollback(self, revision):
        self.head = revision
        self.restores.append(revision)
        return self.head


CONFIG = {"configurable": {"thread_id": "test-run"}}
INITIAL = {"run_id": "test-run", "requirement": "A single task input", "baseline": "base"}


@contextmanager
def opened(agent, tmp_path):
    with SqliteSaver.from_conn_string(str(tmp_path / "graph.sqlite")) as db:
        yield build_graph(agent, db)


def gate(result):
    return result["__interrupt__"][0].value


def decide(graph, result, action, message=""):
    answer = dict(action=action, revision=gate(result)["revision"], message=message)
    return graph.invoke(Command(resume=answer), CONFIG)


def test_persisted_reviews_and_parallel_join(tmp_path):
    agent = MockAgent()
    agent.barrier = threading.Barrier(2)
    with opened(agent, tmp_path) as graph:
        first = graph.invoke(INITIAL, CONFIG)
        assert gate(first)["kind"] == "design"
        assert agent.calls == [("plan", INITIAL["requirement"])]
    with opened(agent, tmp_path) as resumed:
        second = decide(resumed, first, "approve")
        assert gate(second)["kind"] == "release"
        assert agent.calls.index(("join", ["service", "tests"])) < next(
            i for i, call in enumerate(agent.calls) if call[:2] == ("work", "guide"))
        assert agent.calls[-1][0] == "validate"
        final = decide(resumed, second, "approve")
        assert final["status"] == "released"
        assert final["revision"] == agent.head
        assert [d["kind"] for d in final["decisions"]] == ["design", "release"]


@pytest.mark.parametrize("outcomes,expected", [([False, True], "release_review"), ([False, False], "failed")])
def test_exactly_one_repair_then_validation_or_restore(tmp_path, outcomes, expected):
    agent = MockAgent()
    agent.validations = outcomes.copy()
    with opened(agent, tmp_path) as graph:
        first = graph.invoke(INITIAL, CONFIG)
        result = decide(graph, first, "approve")
        assert result["status"] == expected
        assert len(result["validations"]) == 2
        repairs = [c for c in agent.calls if c[0] == "work" and c[2] == 2]
        assert len(repairs) == 1 and "expected 4" in repairs[0][3]
        if expected == "failed":
            assert agent.head == agent.restores[-1] == "base"
            assert any(e["event"] == "rollback" and e["ok"] for e in result["events"])
        else:
            assert gate(result)["kind"] == "release"


def test_release_feedback_invalidates_dependents_and_keeps_other_result(tmp_path):
    agent = MockAgent()
    amended = plan()
    amended["tasks"][0]["description"] = "Use the revised algorithm"
    agent.proposals.append(amended)
    agent.validations = [True, True]
    with opened(agent, tmp_path) as graph:
        first = graph.invoke(INITIAL, CONFIG)
        release = decide(graph, first, "approve")
        revised = decide(graph, release, "revise", "Use the revised algorithm")
        assert gate(revised)["kind"] == "design"
        assert gate(first)["revision"] != gate(revised)["revision"]
        stale = [e for e in revised["events"] if e["event"] == "tasks_invalidated"][-1]
        assert set(stale["task_ids"]) == {"service", "guide"}
        assert stale["approval_revisions"]
        second_release = decide(graph, revised, "approve")
        assert gate(second_release)["kind"] == "release"
        assert sum(c[:2] == ("work", "tests") for c in agent.calls) == 1
        assert sum(c[:2] == ("work", "guide") for c in agent.calls) == 2


def test_clarification_revises_requirement_before_dispatch(tmp_path):
    agent = MockAgent()
    agent.proposals.insert(0, {**plan(), "question": "Which question should analytics answer?", "tasks": []})
    with opened(agent, tmp_path) as graph:
        first = graph.invoke(INITIAL, CONFIG)
        assert gate(first)["kind"] == "clarification"
        revised = decide(graph, first, "answer", "Report the busiest day")
        assert gate(revised)["kind"] == "design"
        assert "busiest day" in revised["requirement"]
        assert "busiest day" in agent.calls[-1][1]
        assert revised["decisions"][0]["kind"] == "clarification"
        assert all(c[0] == "plan" for c in agent.calls)


def test_invalid_dependency_and_cycle_are_rejected_before_review():
    invalid = plan()
    invalid["tasks"][0]["depends_on"] = ["absent"]
    with pytest.raises(ValueError, match="unknown dependencies"):
        validate_plan(invalid)
    invalid["tasks"][0]["depends_on"] = ["guide"]
    with pytest.raises(CycleError):
        validate_plan(invalid)


def test_revised_approval_reaches_workers_and_repair(tmp_path):
    class RecordingAgent(MockAgent):
        def __init__(self):
            super().__init__()
            self.worker_approvals = []

        def work(self, requirement, task, revision, artifacts, attempt, failure=""):
            self.worker_approvals.append((task["id"], task["design_approval"]))
            return super().work(requirement, task, revision, artifacts, attempt, failure)

    agent = RecordingAgent()
    changed = plan()
    changed["tasks"][0]["description"] = "Apply the operator-only change"
    agent.proposals.append(changed)
    agent.validations = [True, False, True]
    with opened(agent, tmp_path) as graph:
        first = graph.invoke(INITIAL, CONFIG)
        release = decide(graph, first, "approve")
        next_design = decide(graph, release, "revise", "Keep the revised design pending for my approval.")
        assert gate(next_design)["revision"] != gate(first)["revision"]
        agent.worker_approvals.clear()
        checked = decide(graph, next_design, "approve")
        current = checked["decisions"][-1]
        assert current["kind"] == "design" and current["action"] == "approve"
        assert current["revision"] == current["plan_revision"] == gate(next_design)["revision"]
        assert current["code_revision"] == gate(next_design)["code_revision"]
        assert {key for key, _ in agent.worker_approvals} == {"service", "guide", "_repair"}
        assert all(approval == current for _, approval in agent.worker_approvals)
        assert gate(checked)["kind"] == "release"


@pytest.mark.parametrize("outdated", [{"plan_revision": "other"}, {"stale_by": "later"}])
@pytest.mark.parametrize("method", ["dispatch", "repair"])
def test_no_worker_runs_on_outdated_approval(tmp_path, method, outdated):
    agent = MockAgent()
    with opened(agent, tmp_path) as graph:
        design = graph.invoke(INITIAL, CONFIG)
    gate_revision = gate(design)["revision"]
    approval = {"kind": "design", "action": "approve", "revision": gate_revision,
                "plan_revision": gate_revision, "code_revision": "base", **outdated}
    # A persisted decision can survive replanning as historical evidence.
    state = {**design, "decisions": [approval], "failure": "original validation failed"}
    result = getattr(Nodes(agent), method)(state)
    assert result["status"] == "rolling_back"
    assert all(call[0] != "work" for call in agent.calls)
