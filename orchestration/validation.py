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

from .postgres import postgres_cluster


# Baselines approved for the single-endpoint daily analytics migration.
ANALYTICS_BASELINE = "1d4361ad36ee2aa09a0c5184ac5b646a9a9a8911"
EXPIRATION_BASELINE = "ebcdaa338d084b3e56145a2a70b0977a500f95bc"
CONTRACTS = Path(__file__).resolve().parent / "contracts"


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
        env = database_env(label)
        run(label, ["./mvnw", "-B", "-ntp", "-DfailIfNoTests=true", "clean", phase], project, env)
        executed = 0
        for xml in (project / "target/surefire-reports").glob("TEST-*.xml"):
            suite = ET.parse(xml).getroot()
            executed += int(suite.attrib["tests"]) - int(suite.get("skipped", 0))
        if executed == 0:
            raise ValueError(f"{label} did not execute any JUnit tests")
        checks[label] = executed

    def acceptance(suite, label, jars, pattern="test_*.py", group=None):
        data = work / label
        data.mkdir()
        env = {**database_env(label), **jars, "URLSHORTENER_TEST_DIR": str(data),
               "PYTHONDONTWRITEBYTECODE": "1"}
        output = run(label, [sys.executable, "-m", "unittest", "discover", "-v",
                             "-s", str(suite), "-p", pattern], data, env)
        tests = re.search(r"^Ran (\d+) tests? in ", output, re.MULTILINE)
        skipped = re.search(r"^OK \(skipped=(\d+)", output, re.MULTILINE)
        executed = int(tests[1]) if tests else 0
        if skipped:
            executed -= int(skipped[1])
        if executed <= 0:
            raise ValueError(f"{label} did not execute any acceptance tests")
        key = group or label
        checks[key] = checks.get(key, 0) + executed

    def apply_contract(project, name, label):
        filename = f"daily-analytics-{name}.patch"
        patch = evidence_dir / filename
        if not patch.exists():
            shutil.copyfile(CONTRACTS / filename, patch)
            result["artifacts"].append(str(patch))
        run(label, ["git", "apply", "--no-index", "--whitespace=error", str(patch)], project)

    def analytics_http(source, label, jars, legacy_jars):
        # The same reviewed deltas are applied to both disposable suites. All
        # discovered modules execute, with the old binary required by each.
        project = work / (label + "-fixtures")
        suite = project / "acceptance"
        shutil.copytree(source, suite)
        apply_contract(project, "http", label + "-contract")
        for test in sorted(suite.glob("test_*.py")):
            migration = legacy_jars if test.name == "test_expiration_upgrade.py" else jars
            acceptance(suite, label + "-" + test.stem, migration, test.name, label)

    try:
        with (tempfile.TemporaryDirectory(prefix="shortener-verify-") as directory,
              postgres_cluster(Path(directory)) as database_env):
            work = Path(directory)
            junit(checkout, "candidate-junit", "verify")
            suite = checkout / "acceptance"
            if not list(suite.glob("test_*.py")):
                raise ValueError("Expected an executable HTTP suite in acceptance/test_*.py")
            jars = {"URLSHORTENER_JAR": str(_jar(checkout))}
            analytics = (baseline_revision == ANALYTICS_BASELINE and
                         (checkout / "src/main/resources/schema-analytics.sql").is_file())
            needs_baseline = _requires_baseline(suite)
            if needs_baseline and not baseline_revision:
                raise ValueError("These acceptance tests require a baseline Git revision")
            if baseline_revision:
                old = work / "baseline"
                clone(old, baseline_revision, "baseline")
                if needs_baseline or _requires_baseline(old / "acceptance"):
                    if analytics:
                        junit(old, "baseline-junit", "verify")
                    else:
                        run("baseline-package", ["./mvnw", "-B", "-ntp", "-DskipTests", "package"],
                            old, database_env("baseline-package"))
                    jars["URLSHORTENER_BASELINE_JAR"] = str(_jar(old))
                if analytics:
                    for module in ("test_daily_analytics.py", "test_daily_analytics_upgrade.py"):
                        if not (suite / module).is_file():
                            raise ValueError(f"Missing approved analytics acceptance module {module}")
                    candidate = run("candidate-revision", ["git", "rev-parse", "HEAD"], checkout).strip()
                    jars.update(URLSHORTENER_BASELINE_REVISION=baseline_revision,
                                URLSHORTENER_CANDIDATE_REVISION=candidate)
                    legacy = work / "v1"
                    clone(legacy, EXPIRATION_BASELINE, "v1")
                    run("v1-package", ["./mvnw", "-B", "-ntp", "-DskipTests", "package"],
                        legacy, database_env("v1-package"))
                    legacy_jars = {**jars, "URLSHORTENER_BASELINE_JAR": str(_jar(legacy)),
                                   "URLSHORTENER_BASELINE_REVISION": EXPIRATION_BASELINE}
                    # First exercise the untouched expiration release and its
                    # original HTTP contract against the authentic v1 binary.
                    acceptance(old / "acceptance", "baseline-http",
                               {**legacy_jars, "URLSHORTENER_JAR": str(_jar(old)),
                                "URLSHORTENER_CANDIDATE_REVISION": baseline_revision})
                if (old / "src/test/java").is_dir():
                    regression = work / "regression"
                    clone(regression, "HEAD", "regression")
                    tests = regression / "src/test"
                    if tests.exists():
                        shutil.rmtree(tests)
                    shutil.copytree(old / "src/test", tests)
                    if analytics:
                        apply_contract(regression, "junit", "original-junit-contract")
                    junit(regression, "original-junit", "test")
                if list((old / "acceptance").glob("test_*.py")):
                    if analytics:
                        analytics_http(old / "acceptance", "original-http", jars, legacy_jars)
                    else:
                        acceptance(old / "acceptance", "original-http", jars)
            if analytics:
                analytics_http(suite, "candidate-http", jars, legacy_jars)
            else:
                acceptance(suite, "candidate-http", jars)
            result.update(ok=True, output="All build and acceptance checks passed.")
    except (OSError, ValueError, SyntaxError, ET.ParseError, subprocess.TimeoutExpired) as exc:
        result["ok"] = False
        result["output"] = str(exc)
    return result
