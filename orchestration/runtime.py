"""Local Git workspaces and artifacts for the workflow's live nodes."""
from __future__ import annotations

import hashlib
import json
import re
import subprocess
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory
from uuid import uuid4

from .codex import CHANGES_SCHEMA, PLAN_SCHEMA, Codex, record

PLANNER = """You are the planner. Use read-only shell inspection inside this checkout.
Read AGENTS.md, the Maven project, and the existing application, API, storage, schema and tests
before deciding what to change. Use cat or sed in a shell command to read actual files.
In inspected_files list only the exact repository-relative paths of tracked application files you read in
this checkout. Use git ls-files to check the list. Machine-local instructions and tools are outside this field.
The checkout is a scoped snapshot of source_revision with separate Git history. Use only this requirement.
If the product outcome is ambiguous, ask the human what question they want answered and return
no tasks. Otherwise set question to an empty string. Spell out the proposed API (status, JSON
shapes, errors) and schema (including defaults and existing-data impact). State exactly
which schema changes need human approval. Plan independent implementation and acceptance tasks
so their first wave can start in parallel. Include documentation in docs/service.md.
Each task is given its own description and acceptance checks, not the whole plan, so repeat
every applicable contract in each affected task. Include precise response field names, runtime
configuration names, package layout, and instructions to run. For each task declare contracts
as the list of api and/or schema entries on which it relies; use [] for independent work.
Use simple stable task IDs. Keep unchanged tasks word-for-word when revising a plan; update
only tasks actually affected by new decisions. Dependencies are IDs. Avoid ownership overlaps.
List exact relative filenames, never globs. Implementation owns src/main/ and pom.xml, acceptance
owns src/test/ and acceptance/, documentation owns docs/service.md. Prefer a few small tasks.
Read the PostgreSQL datasource configuration and committed HTTP checks. Each validation suite receives a fresh
PostgreSQL database via SPRING_DATASOURCE_URL, SPRING_DATASOURCE_USERNAME and SPRING_DATASOURCE_PASSWORD.
The validator runs ./mvnw clean verify and Python stdlib unittest in acceptance/test_*.py.
For HTTP acceptance launch java -jar using URLSHORTENER_JAR and temporary URLSHORTENER_TEST_DIR.
Consider the supplied decisions when revising. Respond in the required JSON format."""

WORKER = """Read the project conventions and relevant existing files in this checkout.
Perform only the assigned task. The filesystem is read-only. Return COMPLETE UTF-8 contents
for each changed file in files, or null for a deletion. Include no unchanged files. The
orchestrator applies these edits, builds, tests and records the outcome. Preserve unrelated
behavior. Use only exact paths from the assignment. Use only local project context.
The graph verified assignment.design_approval for this plan. It authorizes the assigned work.
Earlier review messages in the requirement are historical. Use their product decisions and the current
assignment. The graph owns approval and release gates.
Report status completed with the proposed changes, already_satisfied with empty files and a summary
identifying the existing code that meets the assignment, or blocked with empty files and the reason.
A missing prerequisite is blocked. The orchestrator runs the build and tests after the task waves.
The 'prerequisites' summaries refer to files already present in your checkout.
The Maven project is at its root. Validation supplies a disposable PostgreSQL database via the standard
SPRING_DATASOURCE_URL, SPRING_DATASOURCE_USERNAME and SPRING_DATASOURCE_PASSWORD variables.
Use the supplied database for JUnit and HTTP tests. HTTP acceptance uses Python unittest under acceptance/,
psql with libpq environment variables, URLSHORTENER_JAR and URLSHORTENER_TEST_DIR."""


BASELINE_TESTS = """
A reviewed HTTP suite already exists. The validator runs its original copy against the candidate
JAR, including on a Java-free greenfield baseline. Add coverage alongside it and flag any
conflict with the new requirement for design review. If the baseline has a runnable service
and a test needs the old binary, set module-level
BASELINE_REQUIRED = True in that test module and use URLSHORTENER_BASELINE_JAR to launch it.
Use a disposable directory and retain the recorded checks in test output."""


def git(cwd: Path, *args: str, data: bytes | None = None) -> bytes:
    process = subprocess.run(
        ["git", "-c", "core.hooksPath=/dev/null", "-c", "user.name=URL Workflow",
         "-c", "user.email=workflow@localhost", *args],
        cwd=cwd, input=data, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    if process.returncode:
        raise RuntimeError(process.stderr.decode(errors="replace").strip() or f"git {args[0]} failed")
    return process.stdout


def app_file(path: str) -> bool:
    return path in {"pom.xml", "mvnw", "mvnw.cmd", "AGENTS.md", "docs/service.md"} or path.startswith(
        ("src/main/", "src/test/", "acceptance/", ".mvn/")
    )


def allowed_path(path: str, role: str) -> bool:
    if not isinstance(path, str) or not re.fullmatch(r"[A-Za-z0-9_/.-]+", path):
        return False
    if any(part.startswith(".") or not part for part in path.split("/")):
        return False
    if PurePosixPath(path).is_absolute():
        return False
    return (
        (role in {"implementation", "repair"} and (path.startswith("src/main/") or path == "pom.xml"))
        or (role in {"acceptance", "repair"} and path.startswith(("src/test/", "acceptance/")))
        or (role in {"documentation", "repair"} and path == "docs/service.md")
    )


def tree(cwd: Path, revision: str) -> dict[str, tuple[str, str]]:
    entries = {}
    for line in git(cwd, "ls-tree", "-r", "-z", revision).split(b"\0"):
        if line:
            header, name = line.split(b"\t", 1)
            mode, kind, oid = header.decode().split()
            if kind == "blob":
                entries[name.decode()] = (mode, oid)
    return entries


def blob_id(entries: dict, path: str) -> str | None:
    return entries[path][1] if path in entries else None


class Runtime:
    def __init__(self, repo: Path, run_dir: Path, baseline: str):
        self.run_dir = Path(run_dir).resolve()
        self.run_dir.mkdir(parents=True, exist_ok=True)
        self.checkout = self.run_dir / "checkout"
        self.evidence = self.run_dir / "evidence"
        self.evidence.mkdir(exist_ok=True)
        self.baseline = baseline
        self.agent = Codex()
        if not self.checkout.exists():
            # Stage the complete clone before making it the resumable integration checkout.
            with TemporaryDirectory(dir=self.run_dir) as directory:
                staging = Path(directory) / "repo"
                git(Path(repo), "clone", "--no-local", "--no-checkout", "--", str(Path(repo).resolve()), str(staging))
                git(staging, "checkout", "--detach", baseline)
                staging.rename(self.checkout)

    def revision(self) -> str:
        return git(self.checkout, "rev-parse", "HEAD").decode().strip()

    def _evidence_dir(self) -> Path:
        path = self.evidence / uuid4().hex
        path.mkdir()
        return path

    def _snapshot(self, destination: Path, entries: dict) -> None:
        # Materialize a fresh Git checkout without remotes, source history or sibling scenarios.
        git(destination, "init", "--quiet")
        for path, (mode, oid) in entries.items():
            if not app_file(path):
                continue
            if mode not in {"100644", "100755"}:
                raise ValueError(f"Unsupported application file mode: {mode} {path}")
            target = destination / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(git(self.checkout, "cat-file", "blob", oid))
            if mode == "100755":
                target.chmod(0o755)
        git(destination, "add", "-f", ".")
        git(destination, "commit", "--quiet", "--allow-empty", "-m", "Scoped application snapshot")

    def plan(self, requirement: str, revision: str, feedback: list[dict], previous_plan: dict | None) -> dict:
        evidence = self._evidence_dir()
        entries = tree(self.checkout, revision)
        inputs = {"source_revision": revision, "requirement": requirement,
                  "decisions": feedback, "previous_plan": previous_plan}
        with TemporaryDirectory(prefix="url-plan-") as directory:
            checkout = Path(directory)
            self._snapshot(checkout, entries)
            guidance = BASELINE_TESTS if any(path.startswith("acceptance/test_") for path in entries) else ""
            result = self.agent.call(checkout, PLANNER + guidance + "\n" + json.dumps(inputs), PLAN_SCHEMA,
                                     evidence, {"task_id": "planner", "revision": revision,
                                                "run_id": self.run_dir.name, "attempt_id": evidence.name})
        inspected = result["inspected_files"]
        if not inspected or any(path not in entries or not app_file(path) for path in inspected):
            raise ValueError(f"Planner inspection references do not match its checkout. See {evidence}")
        # Make missing inspection of an existing layer explicit before the design gate.
        for prefixes in [("src/main/java/",), ("src/main/resources/",), ("src/test/", "acceptance/")]:
            if any(path.startswith(prefixes) for path in entries) and not any(path.startswith(prefixes) for path in inspected):
                raise ValueError(f"Planner missed inspection of {prefixes}. See {evidence}")
        for task in result["tasks"]:
            for name in task["files"]:
                if not allowed_path(name, task["role"]):
                    raise ValueError(f"Planner proposed a path outside {task['role']} ownership: {name}")
        return result

    def work(self, requirement: str, task: dict, revision: str, artifacts: list[dict],
             attempt: int, failure: str = "") -> dict:
        evidence = self._evidence_dir()
        allowed = set(task["files"])
        role = task["role"]
        if not all(allowed_path(path, role) for path in allowed):
            raise ValueError(f"Invalid files in {role} assignment {task['id']}")
        entries = tree(self.checkout, revision)
        visible = tree(self.checkout, self.baseline)
        dependencies = [{"summary": item["summary"], "files": item["files"]} for item in artifacts]
        for path in allowed.union(*(item["files"] for item in dependencies)):
            if path in entries:
                visible[path] = entries[path]
            else:
                visible.pop(path, None)
        inputs = {"requirement": requirement, "assignment": task, "prerequisites": dependencies,
                  "validation_failure": failure}
        with TemporaryDirectory(prefix="url-worker-") as directory:
            checkout = Path(directory)
            self._snapshot(checkout, visible)
            guidance = BASELINE_TESTS if any(path.startswith("acceptance/test_") for path in visible) else ""
            result = self.agent.call(checkout, WORKER + guidance + "\n" + json.dumps(inputs), CHANGES_SCHEMA,
                                     evidence, {"task_id": task["id"], "attempt": attempt, "revision": revision,
                                                "run_id": self.run_dir.name, "attempt_id": evidence.name})
        status = result.get("status")
        if status not in {"completed", "already_satisfied", "blocked"}:
            raise ValueError(f"Missing or invalid worker status. Evidence: {evidence}")
        summary = result["summary"].strip()
        if not summary:
            raise ValueError(f"Worker status {status} requires an explanation. Evidence: {evidence}")
        if status == "blocked":
            raise ValueError(f"Worker blocked: {summary}. Evidence: {evidence}")
        if status == "already_satisfied" and result["files"]:
            raise ValueError(f"Already-satisfied work cannot include changes. Evidence: {evidence}")

        changes = {}
        seen = set()
        for change in result["files"]:
            path = change["path"]
            if path not in allowed or path in seen:
                raise ValueError(f"Out-of-scope or duplicate worker change: {path}")
            seen.add(path)
            before = blob_id(entries, path)
            content = change["content"]
            old_content = None if before is None else git(self.checkout, "cat-file", "blob", before)
            new_content = None if content is None else content.encode("utf-8")
            if new_content != old_content:
                changes[path] = {"before": before, "content": content}
        if status == "completed" and not changes:
            raise ValueError(f"Worker reported completion without changes. Evidence: {evidence}")
        manifest = evidence / "changes.json"
        record(manifest, changes)
        return {"ref": evidence.name, "sha256": hashlib.sha256(manifest.read_bytes()).hexdigest(),
                "task_id": task["id"], "role": role, "files": sorted(changes), "summary": summary,
                "status": status}

    def integrate(self, revision: str, results: list[dict]) -> str:
        # Validate the entire batch before touching the isolated integration checkout.
        entries = tree(self.checkout, revision)
        changes = {}
        for item in results:
            if not re.fullmatch(r"[0-9a-f]{32}", item["ref"]):
                raise ValueError("Invalid artifact reference")
            data = (self.evidence / item["ref"] / "changes.json").read_bytes()
            if hashlib.sha256(data).hexdigest() != item["sha256"]:
                raise ValueError("Worker artifact digest changed")
            for path, change in json.loads(data).items():
                if path in changes or not allowed_path(path, item["role"]):
                    raise ValueError(f"Conflicting or unapproved path: {path}")
                if blob_id(entries, path) != change["before"]:
                    raise ValueError(f"Cannot replay stale artifact onto changed file {path}")
                changes[path] = change["content"]
        # This checkout is entirely workflow-owned. Always restore on a failed integration.
        self.rollback(revision)
        try:
            for path, content in changes.items():
                target = self.checkout / path
                if target.resolve() != target or target.is_symlink():
                    raise ValueError(f"Symbolic link in worker path: {path}")
                if content is None:
                    target.unlink()
                else:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_text(content, encoding="utf-8")
            if changes:
                git(self.checkout, "add", "-f", "-A", "--", *changes)
                staged = git(self.checkout, "diff", "--cached", "--no-renames", "--name-only", "-z").decode().split("\0")
                if not set(filter(None, staged)) <= set(changes):
                    raise ValueError("Staged changes differ from the worker assignments")
                if any(staged):
                    tasks = ", ".join(item["task_id"] for item in results)
                    git(self.checkout, "commit", "-m", f"Implement {tasks}")
            return self.revision()
        except Exception:
            self.rollback(revision)
            raise

    def rollback(self, revision: str) -> str:
        git(self.checkout, "reset", "--hard", revision)
        git(self.checkout, "clean", "-ffdx")
        head = self.revision()
        if head != revision or git(self.checkout, "status", "--porcelain", "--ignored"):
            raise RuntimeError(f"Failed to restore isolated checkout to {revision}")
        return head

    def validate(self, revision: str) -> dict:
        from .validation import validate
        self.rollback(revision)
        return validate(self.checkout, self._evidence_dir(), self.baseline)
