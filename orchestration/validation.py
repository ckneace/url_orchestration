"""Build a candidate and exercise it against disposable databases via HTTP."""

from __future__ import annotations

import ast
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path


def _requires_baseline(suite: Path) -> bool:
    for path in suite.glob("test_*.py"):
        for node in ast.parse(path.read_text(), filename=str(path)).body:
            if isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant):
                if node.value.value is True and any(
                    isinstance(target, ast.Name) and target.id == "BASELINE_REQUIRED"
                    for target in node.targets
                ):
                    return True
    return False


def _changed_suite(original: Path, current: Path) -> bool:
    for path in original.rglob("*"):
        if path.is_file():
            candidate = current / path.relative_to(original)
            if not candidate.is_file() or candidate.read_bytes() != path.read_bytes():
                return True
    return False


def _jar(project: Path) -> Path:
    jars = list((project / "target").glob("*.jar"))
    if len(jars) != 1:
        raise ValueError(f"Expected one executable JAR in {project / 'target'}, found {len(jars)}")
    return jars[0]


def validate(checkout: Path, evidence_dir: Path, baseline_revision: str | None = None) -> dict:
    """Record the real process exits and logs for one immutable candidate/attempt."""

    checkout = checkout.resolve()
    evidence_dir = evidence_dir.resolve()
    evidence_dir.mkdir(parents=True, exist_ok=True)
    commands = []
    checks = {}
    result = {"ok": False, "commands": commands, "checks": checks, "artifacts": [], "output": ""}

    def run(label, argv, cwd, env=None):
        log = evidence_dir / f"{label}.log"
        started = time.monotonic()
        timestamp = datetime.now(timezone.utc).isoformat()
        with log.open("x") as stream:
            with subprocess.Popen(
                argv, cwd=cwd, env=env, stdout=stream, stderr=subprocess.STDOUT,
                start_new_session=True,
            ) as process:
                try:
                    exit_code = process.wait(timeout=600)
                except subprocess.TimeoutExpired:
                    os.killpg(process.pid, signal.SIGKILL)
                    exit_code = process.wait()
                    stream.write("\nValidation timed out after 600 seconds.\n")
        commands.append({"step": label, "argv": list(map(str, argv)), "cwd": str(cwd),
                         "started_at": timestamp, "duration_seconds": round(time.monotonic() - started, 3),
                         "exit_code": exit_code, "log": str(log)})
        result["artifacts"].append(str(log))
        output = log.read_text(errors="replace")
        if exit_code:
            raise ValueError(f"{label} exited {exit_code}\n{output[-8000:]}")
        return output

    def clone(project, revision, label):
        run(f"{label}-clone", ["git", "clone", "--quiet", "--no-local", "--no-checkout",
                              str(checkout), str(project)], work)
        run(f"{label}-checkout", ["git", "checkout", "--quiet", "--detach", revision], project)

    def junit(project, label, phase):
        db = work / f"{label}.db"
        env = {**os.environ, "SHORTENER_DB": str(db)}
        env.pop("SPRING_DATASOURCE_URL", None)
        run(label, ["./mvnw", "-B", "-ntp", "-DfailIfNoTests=true", "clean", phase], project, env)
        executed = 0
        for xml in (project / "target/surefire-reports").glob("TEST-*.xml"):
            suite = ET.parse(xml).getroot()
            executed += int(suite.attrib["tests"]) - int(suite.get("skipped", 0))
        if executed == 0:
            raise ValueError(f"{label} did not execute any JUnit tests")
        checks[label] = executed

    def acceptance(suite, label, env):
        data = work / label
        data.mkdir()
        env = {**env, "URLSHORTENER_TEST_DIR": str(data), "PYTHONDONTWRITEBYTECODE": "1",
               "SHORTENER_DB": str(data / "shortener.db")}
        env.pop("SPRING_DATASOURCE_URL", None)
        output = run(label, [sys.executable, "-m", "unittest", "discover", "-v",
                             "-s", str(suite), "-p", "test_*.py"], data, env)
        tests = re.search(r"^Ran (\d+) tests? in ", output, re.MULTILINE)
        skipped = re.search(r"^OK \(skipped=(\d+)", output, re.MULTILINE)
        executed = int(tests[1]) if tests else 0
        if skipped:
            executed -= int(skipped[1])
        if executed <= 0:
            raise ValueError(f"{label} did not execute any acceptance tests")
        checks[label] = executed

    try:
        with tempfile.TemporaryDirectory(prefix="shortener-verify-") as directory:
            work = Path(directory)
            junit(checkout, "candidate-junit", "verify")
            suite = checkout / "acceptance"
            if not list(suite.glob("test_*.py")):
                raise ValueError("Expected an executable HTTP suite in acceptance/test_*.py")
            env = os.environ.copy()
            env.pop("URLSHORTENER_BASELINE_JAR", None)
            env["URLSHORTENER_JAR"] = str(_jar(checkout))
            needs_baseline = _requires_baseline(suite)
            if needs_baseline and not baseline_revision:
                raise ValueError("These acceptance tests require a baseline Git revision")
            if baseline_revision:
                old = work / "baseline"
                clone(old, baseline_revision, "baseline")
                if needs_baseline or _requires_baseline(old / "acceptance"):
                    run("baseline-package", ["./mvnw", "-B", "-ntp", "-DskipTests", "package"], old)
                    env["URLSHORTENER_BASELINE_JAR"] = str(_jar(old))
                if _changed_suite(old / "src/test", checkout / "src/test"):
                    regression = work / "regression"
                    clone(regression, "HEAD", "regression")
                    tests = regression / "src/test"
                    if tests.exists():
                        shutil.rmtree(tests)
                    shutil.copytree(old / "src/test", tests)
                    junit(regression, "original-junit", "test")
                if _changed_suite(old / "acceptance", suite):
                    acceptance(old / "acceptance", "original-http", env)
            acceptance(suite, "candidate-http", env)
            result.update(ok=True, output="All build and acceptance checks passed.")
    except (OSError, ValueError, SyntaxError, ET.ParseError) as exc:
        result["output"] = str(exc)
    return result
