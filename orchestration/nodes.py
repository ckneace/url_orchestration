"""Lifecycle nodes. Worker processes never receive a checkpointer or approval store."""

from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from hashlib import sha256
import json
from typing import TypedDict

from langgraph.types import interrupt

from .plan import CONTRACTS, index_tasks, invalidated_tasks, task_order, validate_plan


class RunState(TypedDict, total=False):
    run_id: str
    baseline: str
    revision: str
    requirement: str
    status: str
    plan: dict
    work_plan: dict
    plan_number: int
    plan_revision: str
    results: dict
    decisions: list
    validations: list
    events: list
    rebuild: bool
    repair_attempted: bool
    repaired_tasks: list
    failure: str


def now():
    return datetime.now(timezone.utc).isoformat()


def event(state, name, **details):
    return {
        "event": name, "at": now(), "run_id": state["run_id"],
        "revision": state.get("revision", state["baseline"]),
        "plan_revision": state.get("plan_revision"), **details,
    }


def events(state, *entries):
    return [*state.get("events", []), *entries]


def gate(state, kind, question, actions):
    revision = state["plan_revision"]
    if kind == "release":
        revision = f"{revision}@{state['revision']}"
    payload = {
        "kind": kind, "run_id": state["run_id"], "question": question,
        "revision": revision, "plan_revision": state["plan_revision"],
        "code_revision": state["revision"], "plan": state["plan"],
        "actions": list(actions),
    }
    if kind == "release":
        payload["validation"] = state["validations"][-1]
    reply = interrupt(payload)
    if not isinstance(reply, dict) or reply.get("revision") != revision:
        raise ValueError("review reply must identify the revision displayed at this checkpoint")
    action, message = reply.get("action"), reply.get("message", "")
    if action not in actions:
        raise ValueError(f"expected one of {actions}")
    if not isinstance(message, str) or (action in {"revise", "answer"} and not message.strip()):
        raise ValueError("please supply the decision text")
    decision = {
        "at": now(), "kind": kind, "action": action, "message": message.strip(),
        "revision": revision, "code_revision": state["revision"],
        "plan_revision": state["plan_revision"], "question": question,
    }
    return decision, {
        "decisions": [*state.get("decisions", []), decision],
        "events": events(state, event(state, "decision", decision=decision)),
    }


def revise(state, decision, updates):
    return {
        **updates, "status": "replanning",
        "requirement": (f"{state['requirement']}\n\nHuman decision on {decision['revision']}"
                        f"\n{decision['question']}\n{decision['message']}"),
    }


def design_approval(state):
    revision = state["plan_revision"]
    for decision in reversed(state.get("decisions", [])):
        if (decision.get("kind") == "design" and decision.get("action") == "approve"
                and decision.get("plan_revision") == decision.get("revision") == revision
                and not decision.get("stale_by")):
            return decision
    return None


def failure_updates(state, message, entries=()):
    return {
        "status": "rolling_back", "failure": message,
        "events": events(state, *entries, event(state, "failure_detected", error=message)),
    }


class Nodes:
    def __init__(self, runtime):
        self.runtime = runtime

    def planner(self, state):
        previous = state.get("plan")
        revision = state.get("revision", state["baseline"])
        entries = [] if previous else [event(state, "run_started")]
        decisions = state.get("decisions", [])
        plan = self.runtime.plan(state["requirement"], revision, decisions, previous)
        validate_plan(plan)
        number = state.get("plan_number", 0) + 1
        material = json.dumps([state["requirement"], revision, plan], sort_keys=True)
        plan_revision = f"p{number}-{sha256(material.encode()).hexdigest()[:12]}"
        entries.append(event(state, "planned", plan_revision=plan_revision, revision=revision))
        # A clarification has no approved replacement task contracts yet. Retain
        # candidates until the answer gives the planner enough detail to compare.
        comparison = state.get("work_plan", previous)
        actionable = not plan["question"].strip()
        stale = invalidated_tasks(comparison, plan) if comparison and actionable else set()
        results = state.get("results", {})
        rebuild = bool(stale.intersection(results))
        repaired = state.get("repaired_tasks", [])
        if rebuild and repaired:
            # A repair is a joint patch made after integration. The stored task
            # artifacts predate it, so replaying them alone would lose its edits.
            stale = invalidated_tasks(comparison, plan, extra=repaired)
        stale_approvals = []
        decisions = [dict(d) for d in decisions]
        if previous:
            for decision in decisions:
                if decision["action"] == "approve" and not decision.get("stale_by"):
                    decision["stale_by"] = plan_revision
                    stale_approvals.append(decision["revision"])
            entries.append(event(
                state, "tasks_invalidated", task_ids=sorted(stale),
                approval_revisions=stale_approvals, plan_revision=plan_revision,
                discarded_repair_task_ids=repaired if rebuild else [],
            ))
        return {
            "plan": plan, "plan_number": number, "plan_revision": plan_revision,
            "work_plan": plan if actionable else comparison or {},
            "revision": revision, "results": {k: v for k, v in results.items() if k not in stale},
            "rebuild": state.get("rebuild", False) or rebuild,
            "repaired_tasks": [] if rebuild else repaired,
            "repair_attempted": False, "failure": "", "decisions": decisions,
            "validations": state.get("validations", []), "events": events(state, *entries),
            "status": "clarification" if plan["question"].strip() else "design_review",
        }

    def clarification(self, state):
        decision, updates = gate(state, "clarification", state["plan"]["question"], ("answer",))
        return revise(state, decision, updates)

    def design(self, state):
        decision, updates = gate(
            state, "design", "Approve this API, schema, task scope and acceptance plan?",
            ("approve", "revise", "reject"),
        )
        if decision["action"] == "revise":
            return revise(state, decision, updates)
        return {**updates, "status": "working" if decision["action"] == "approve" else "rejected"}

    def prepare(self, state):
        if not state["rebuild"]:
            return {"status": "working"}
        # Replay only accepted deltas on a clean base. A removed task's files must disappear.
        try:
            revision = self.runtime.rollback(state["baseline"])
            if revision != state["baseline"]:
                raise ValueError("replan restored the wrong baseline")
            for task_id in task_order(state["plan"]):
                if task_id in state["results"]:
                    revision = self.runtime.integrate(revision, [state["results"][task_id]])
            return {
                "revision": revision, "rebuild": False, "status": "working",
                "events": events(state, event(state, "rebuilt", revision=revision,
                                              retained_task_ids=sorted(state["results"]))),
            }
        except Exception as exc:
            return failure_updates(state, f"could not replay retained artifacts: {exc}")

    def dispatch(self, state):
        approval = design_approval(state)
        if approval is None:
            return failure_updates(state, "Cannot dispatch without approval of the current design.")
        results = dict(state["results"])
        tasks = index_tasks(state["plan"])
        batch = [task for key, task in tasks.items()
                 if key not in results and set(task["depends_on"]) <= results.keys()]
        if not batch:
            if results.keys() == tasks.keys():
                return {"status": "validating"}
            return failure_updates(state, "no eligible task in the approved plan")

        entries = []
        errors = []
        artifacts = {}
        with ThreadPoolExecutor(max_workers=min(len(batch), 8)) as pool:
            pending = {}
            for task in batch:
                task_id = task["id"]
                inputs = [results[key] for key in task["depends_on"]]
                entries.append(event(state, "task_started", task_id=task_id, attempt=1))
                design = {key: state["plan"][key] for key in task.get("contracts", CONTRACTS)}
                assignment = {**task, "design": design, "design_approval": approval}
                future = pool.submit(self.runtime.work, state["requirement"], assignment,
                                     state["revision"], inputs, 1)
                pending[future] = task_id
            for future in as_completed(pending):
                task_id = pending[future]
                try:
                    artifact = future.result()
                    artifacts[task_id] = artifact
                    entries.append(event(state, "task_finished", task_id=task_id, attempt=1,
                                         outcome="success", artifact=artifact))
                except Exception as exc:
                    errors.append(f"{task_id}: {exc}")
                    entries.append(event(state, "task_finished", task_id=task_id, attempt=1,
                                         outcome="failed", error=str(exc)))
        if errors:
            return failure_updates(state, "\n".join(errors), entries)

        try:
            revision = self.runtime.integrate(state["revision"], [artifacts[t["id"]] for t in batch])
        except Exception as exc:
            return failure_updates(state, f"integration failed: {exc}", entries)
        results.update(artifacts)
        return {
            "results": results, "revision": revision, "events": events(
                state, *entries, event(state, "integrated", revision=revision, task_ids=list(artifacts))),
            "status": "validating" if results.keys() == tasks.keys() else "working",
        }

    def validate(self, state):
        try:
            result = self.runtime.validate(state["revision"])
        except Exception as exc:
            return failure_updates(state, f"validation runner failed: {exc}")
        result = {**result, "at": now(), "revision": state["revision"],
                  "plan_revision": state["plan_revision"], "attempt": 2 if state["repair_attempted"] else 1}
        updates = {
            "validations": [*state["validations"], result],
            "events": events(state, event(state, "validated", ok=result["ok"],
                                         attempt=result["attempt"])),
        }
        if result["ok"]:
            return {**updates, "status": "release_review"}
        return {
            **updates, "failure": result["output"],
            "status": "rolling_back" if state["repair_attempted"] else "repairing",
        }

    def repair(self, state):
        approval = design_approval(state)
        if approval is None:
            return failure_updates(state, "Cannot repair without approval of the current design.")
        tasks = state["plan"]["tasks"]
        task = {
            "id": "_repair", "role": "repair",
            "description": "Diagnose the recorded validation failure and correct its cause. "
                           "Preserve the approved API, acceptance criteria and original tests.",
            "files": sorted({path for t in tasks for path in t["files"]}),
            "acceptance": [check for t in tasks for check in t["acceptance"]],
            "depends_on": [t["id"] for t in tasks],
            "design": {key: state["plan"][key] for key in CONTRACTS},
            "design_approval": approval,
        }
        entries = [event(state, "repair_started", task_id=task["id"], attempt=2)]
        try:
            artifact = self.runtime.work(state["requirement"], task, state["revision"],
                                         list(state["results"].values()), 2, state["failure"])
            entries.append(event(state, "task_finished", task_id=task["id"], attempt=2,
                                 outcome="success", artifact=artifact))
            revision = self.runtime.integrate(state["revision"], [artifact])
        except Exception as exc:
            entries.append(event(state, "repair_failed", task_id=task["id"], attempt=2, error=str(exc)))
            return {**failure_updates(state, f"repair failed: {exc}", entries), "repair_attempted": True}
        changed = set(artifact["files"])
        affected = {t["id"] for t in tasks if changed.intersection(t["files"])}
        return {
            "repair_attempted": True, "revision": revision, "status": "validating",
            "repaired_tasks": sorted(affected.union(state["repaired_tasks"])),
            "events": events(state, *entries, event(state, "integrated", revision=revision, task_ids=["_repair"])),
        }

    def release(self, state):
        decision, updates = gate(state, "release", "Release this validated Git revision?",
                                 ("approve", "revise", "reject"))
        if decision["action"] == "revise":
            return revise(state, decision, updates)
        if decision["action"] == "reject":
            return {**updates, "status": "rejected"}
        return {**updates, "status": "released",
                "events": [*updates["events"], event(state, "released")]}

    def rollback(self, state):
        try:
            restored = self.runtime.rollback(state["baseline"])
            if restored != state["baseline"]:
                raise ValueError(f"expected {state['baseline']}, restored {restored}")
            recovery = event(state, "rollback", ok=True, target_revision=restored)
        except Exception as exc:
            restored = state["revision"]
            recovery = event(state, "rollback", ok=False, target_revision=state["baseline"], error=str(exc))
        return {
            "status": "failed", "revision": restored, "events": events(
                state, recovery, event(state, "failed", revision=restored, error=state["failure"])),
        }
