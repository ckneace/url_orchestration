"""Operator commands for starting, reviewing and resuming a local run."""

import argparse
import fcntl
import json
import os
import re
import shlex
import subprocess
import sys
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.types import Command

from .codex import codex_executable
from .graph import build_graph
from .metrics import metrics
from .runtime import Runtime


def git(repo, *args):
    result = subprocess.run(["git", "-C", str(repo), *args], text=True, capture_output=True)
    if result.returncode:
        raise ValueError(result.stderr.strip())
    return result.stdout.strip()


def read_json(path):
    return json.loads(path.read_text())


def write_json(path, data):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n")
    tmp.replace(path)


@contextmanager
def run_lock(directory):
    with (directory / "lock").open("a") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ValueError("Another operator is running this checkpoint.") from exc
        yield


def arguments():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("start", "resume", "status", "retry", "metrics"):
        cmd = commands.add_parser(name)
        if name != "metrics":
            cmd.add_argument("--run-id", required=True)
        if name == "start":
            cmd.add_argument("--requirement", required=True, type=Path)
            cmd.add_argument("--base", default="HEAD", help="Git revision to plan against")
        if name == "resume":
            cmd.add_argument("--revision", required=True, help="Token printed at review")
            cmd.add_argument("--action", choices=["answer", "approve", "revise", "reject"], required=True)
            cmd.add_argument("--message", default="")
    return parser.parse_args()


def publish(repo, runtime, run_id, revision):
    branch = f"refs/heads/codex/reviewed/{run_id}"
    ref = subprocess.run(["git", "-C", str(repo), "rev-parse", "--verify", branch],
                         text=True, capture_output=True)
    if ref.returncode == 0:
        if ref.stdout.strip() != revision:
            raise ValueError(f"Existing reviewed ref {branch} points to a different revision.")
    else:
        git(repo, "fetch", "--no-tags", str(runtime.checkout), f"{revision}:{branch}")
    return branch.removeprefix("refs/heads/")


def command_line(command, run_id, *args):
    return shlex.join([".venv/bin/python", "-m", "orchestration.cli", command, "--run-id", run_id, *args])


def gate_for(snapshot):
    for task in snapshot.tasks:
        if task.interrupts:
            return task.interrupts[0].value
    return None


def report(directory, meta, snapshot):
    state = dict(snapshot.values)
    gate = gate_for(snapshot)
    write_json(directory / "state.json", {**state, "gate": gate})
    if state.get("plan"):
        write_json(directory / "plan.json", state["plan"])
    status = state.get("status", "planning")
    print(f"Run {meta['run_id']}  |  {status}  |  {state.get('revision', meta['baseline'])}")
    print(f"Evidence: {directory}")
    if gate:
        print(f"\n{gate['question']}")
        print(f"Review: {directory / 'plan.json'}")
        if gate["kind"] == "release":
            print(f"Validation records: {directory / 'state.json'}")
        args = ["--revision", gate["revision"], "--action"]
        if gate["kind"] == "clarification":
            args += ["answer", "--message", "YOUR ANSWER"]
        else:
            args += ["approve"]
        print(command_line("resume", meta["run_id"], *args))
    elif status == "failed":
        print(json.dumps(state.get("events", [])[-2:], indent=2))
    elif status == "released":
        print(f"Reviewed branch: codex/reviewed/{meta['run_id']}")
    elif snapshot.next:
        print(f"Pending step: {', '.join(snapshot.next)}")
        print(command_line("retry", meta["run_id"]))
    return status


def main():
    args = arguments()
    repo = Path(git(Path.cwd(), "rev-parse", "--show-toplevel"))
    root = repo / ".runs"
    # The only remote operation performed by the workflow is the authorized Codex call.
    for key in ("LANGSMITH_TRACING", "LANGCHAIN_TRACING_V2", "LANGCHAIN_TRACING"):
        os.environ[key] = "false"
    if args.command == "metrics":
        print(json.dumps(metrics(root), indent=2))
        return 0
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,63}", args.run_id):
        raise ValueError("Choose a run ID of 1–64 lowercase letters, digits and hyphens.")
    directory = root / args.run_id
    if args.command == "start":
        baseline = git(repo, "rev-parse", "--verify", "--end-of-options", args.base + "^{commit}")
        requirement = args.requirement.read_text().strip()
        if not requirement:
            raise ValueError("The requirement is empty.")
        directory.mkdir(parents=True, exist_ok=False, mode=0o700)
        write_json(directory / "run.json", dict(run_id=args.run_id, baseline=baseline,
                   requirement=requirement, started_at=datetime.now(timezone.utc).isoformat()))
    if not (directory / "run.json").is_file():
        raise ValueError(f"Unknown run {args.run_id}")
    with run_lock(directory), SqliteSaver.from_conn_string(str(directory / "graph.sqlite")) as db:
        meta = read_json(directory / "run.json")
        runtime = Runtime(repo, directory, meta["baseline"])
        graph = build_graph(runtime, db)
        config = {"configurable": {"thread_id": args.run_id}, "recursion_limit": 200}
        initial = {key: meta[key] for key in ("run_id", "baseline", "requirement")}
        snapshot = graph.get_state(config)
        gate = gate_for(snapshot)
        if args.command == "resume":
            if not gate or gate["revision"] != args.revision:
                raise ValueError("This revision has no pending review. Use status for the current gate.")
            allowed = {"answer"} if gate["kind"] == "clarification" else {"approve", "revise", "reject"}
            if args.action not in allowed or (args.action in {"answer", "revise"} and not args.message.strip()):
                raise ValueError("Supply a valid decision and text for an answer or revision.")
            if gate["kind"] == "design" and args.action == "approve":
                codex_executable()  # Keep the review pending if workers cannot launch.
            value = Command(resume=dict(action=args.action, revision=args.revision, message=args.message))
        elif args.command == "start" or (args.command == "retry" and not snapshot.values):
            value = initial
        else:
            value = None

        invoke = args.command in {"start", "resume"} or (args.command == "retry" and not gate
                                                        and (snapshot.next or not snapshot.values))
        if invoke:
            try:
                graph.invoke(value, config)
            except Exception as exc:
                snapshot = graph.get_state(config)
                report(directory, meta, snapshot)
                print(f"Workflow interrupted: {exc}\n{command_line('retry', args.run_id)}", file=sys.stderr)
                return 1
        snapshot = graph.get_state(config)
        if snapshot.values.get("status") == "released":
            publish(repo, runtime, args.run_id, snapshot.values["revision"])
        return int(report(directory, meta, snapshot) in {"failed", "rejected"})


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (ValueError, OSError, RuntimeError) as exc:
        sys.exit(str(exc))
