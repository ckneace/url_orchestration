"""Regression coverage for task reuse when a reviewed contract or repaired file changes."""

from test_workflow import CONFIG, INITIAL, MockAgent, decide, opened, plan, task

from orchestration.plan import invalidated_tasks


def test_replanning_reexecutes_discarded_repair_owners_and_preserves_unrelated_tasks(tmp_path):
    initial = plan()
    initial["tasks"].append(task("unrelated", "documentation"))
    revised = plan()
    revised["tasks"].append(task("unrelated", "documentation"))
    revised["tasks"][0]["description"] = "Adjust the service logic"

    class RepairingAgent(MockAgent):
        def work(self, requirement, task, revision, artifacts, attempt, failure=""):
            result = super().work(requirement, task, revision, artifacts, attempt, failure)
            if task["role"] == "repair":
                result["files"] = ["tests.txt"]
            return result

    agent = RepairingAgent()
    agent.proposals = [initial, revised]
    agent.validations = [False, True, True]
    with opened(agent, tmp_path) as graph:
        first = graph.invoke(INITIAL, CONFIG)
        release = decide(graph, first, "approve")
        design = decide(graph, release, "revise", "Adjust the service logic")
        assert set(design["results"]) == {"unrelated"}
        event = [e for e in design["events"] if e["event"] == "tasks_invalidated"][-1]
        assert set(event["task_ids"]) == {"service", "tests", "guide"}
        assert event["discarded_repair_task_ids"] == ["tests"]
        verified = decide(graph, design, "approve")
        assert verified["status"] == "release_review"
        assert sum(c[:2] == ("work", "unrelated") for c in agent.calls) == 1
        assert sum(c[:2] == ("work", "tests") for c in agent.calls) == 2


def test_contract_change_invalidates_consumers_even_when_task_text_is_unchanged():
    old, new = plan(), plan()
    for proposal in (old, new):
        proposal["tasks"][0]["contracts"] = ["schema"]
        proposal["tasks"][1]["contracts"] = ["api"]
        proposal["tasks"][2]["contracts"] = []
    new["api"] = "Revised response contract"
    new["tasks"].append(task("extra", "documentation"))
    assert invalidated_tasks(old, new) == {"tests", "guide"}
