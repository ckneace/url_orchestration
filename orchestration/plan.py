"""Validate the planner's JSON before displaying it for approval."""

from graphlib import TopologicalSorter
from pathlib import PurePosixPath
import re

CONTRACTS = ("api", "schema")


def index_tasks(plan):
    return {task["id"]: task for task in plan["tasks"]}


def task_order(plan):
    return list(TopologicalSorter({
        task["id"]: task["depends_on"] for task in plan["tasks"]
    }).static_order())


def validate_plan(plan):
    for key in ("question", "overview", "api", "schema"):
        if not isinstance(plan.get(key), str):
            raise ValueError(f"expected a string for plan.{key}")
    for key in ("tasks", "inspected_files"):
        if not isinstance(plan.get(key), list):
            raise ValueError(f"expected a list for plan.{key}")
    if not all(isinstance(path, str) for path in plan["inspected_files"]):
        raise ValueError("inspected_files must contain paths")
    for task in plan["tasks"]:
        if not isinstance(task.get("id"), str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,79}", task["id"]):
            raise ValueError("invalid task id")
        if task.get("role") not in {"implementation", "acceptance", "documentation"}:
            raise ValueError("unknown task role")
        if not isinstance(task.get("description"), str) or not task["description"].strip():
            raise ValueError("task needs an assignment")
        for key in ("files", "acceptance", "depends_on"):
            items = task.get(key)
            if not isinstance(items, list) or not all(isinstance(item, str) and item.strip() for item in items):
                raise ValueError(f"invalid {key} for task {task['id']}")
        if not task["files"] or not task["acceptance"]:
            raise ValueError("each task needs affected files and acceptance checks")
        if "contracts" in task and (not isinstance(task["contracts"], list)
                                      or any(key not in CONTRACTS for key in task["contracts"])):
            raise ValueError("task contracts must name approved API or schema inputs")
        for name in task["files"]:
            path = PurePosixPath(name)
            if path.is_absolute() or not path.parts or ".." in path.parts or "\\" in name:
                raise ValueError(f"invalid affected path {name!r}")
    tasks = index_tasks(plan)
    if len(tasks) != len(plan["tasks"]):
        raise ValueError("duplicate task id")
    for task in tasks.values():
        missing = set(task["depends_on"]) - tasks.keys()
        if missing:
            raise ValueError(f"unknown dependencies for {task['id']}: {sorted(missing)}")
    task_order(plan)  # raises CycleError before anyone can approve a cyclic plan
    if not plan["question"].strip():
        roles = {task["role"] for task in tasks.values()}
        if not {"implementation", "acceptance"} <= roles:
            raise ValueError("an actionable plan needs implementation and acceptance assignments")
        if not all(plan[key].strip() for key in ("overview", "api", "schema")):
            raise ValueError("an actionable plan needs an overview, API and storage design")


def invalidated_tasks(previous, current, extra=()):
    """Invalidate changed assignments, changed input contracts and all downstream work."""
    old, new = index_tasks(previous), index_tasks(current)
    changed = {field for field in CONTRACTS if previous[field] != current[field]}
    stale = set(extra)
    downstream = {}
    for key, task in old.items():
        if task != new.get(key) or changed.intersection(task.get("contracts", CONTRACTS)):
            stale.add(key)
    for task in [*old.values(), *new.values()]:
        for parent in task["depends_on"]:
            downstream.setdefault(parent, set()).add(task["id"])
    pending = list(stale)
    while pending:
        children = downstream.get(pending.pop(), set()) - stale
        pending.extend(children)
        stale.update(children)
    return stale
