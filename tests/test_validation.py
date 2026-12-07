"""Exercise the validator using a tiny fake Maven build and real Git/subprocesses."""

import subprocess
from pathlib import Path

from orchestration.validation import validate


def git(repo, *args):
    return subprocess.check_output(["git", *args], cwd=repo, text=True).strip()


def test_validation_builds_exact_old_jar_and_runs_original_tests(tmp_path):
    repo = tmp_path / "project"
    repo.mkdir()
    git(repo, "init", "-q")
    git(repo, "config", "user.name", "Test")
    git(repo, "config", "user.email", "test@example.invalid")
    (repo / ".gitignore").write_text("target/\n")
    wrapper = repo / "mvnw"
    wrapper.write_text(
        "#!/bin/sh\nset -eu\nmkdir -p target/surefire-reports\n"
        "cp revision.txt target/app.jar\n"
        "cat src/test/java/test-input.txt\n"
        """echo '<testsuite tests="1" skipped="0"/>' > target/surefire-reports/TEST-app.xml\n"""
    )
    wrapper.chmod(0o755)
    java_tests = repo / "src/test/java"
    java_tests.mkdir(parents=True)
    (java_tests / "test-input.txt").write_text("original junit suite")
    (repo / "revision.txt").write_text("original jar")
    suite = repo / "acceptance"
    suite.mkdir()
    http = suite / "test_example.py"
    http.write_text(
        "import os, unittest\nfrom pathlib import Path\n"
        "class Original(unittest.TestCase):\n"
        "    def test_uses_candidate(self):\n"
        "        self.assertEqual(Path(os.environ['URLSHORTENER_JAR']).read_text(), 'candidate jar')\n"
    )
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "baseline")
    baseline = git(repo, "rev-parse", "HEAD")
    git(repo, "checkout", "--detach", baseline)
    (java_tests / "test-input.txt").write_text("new junit suite")
    (repo / "revision.txt").write_text("candidate jar")
    http.write_text(
        "import os, unittest\nfrom pathlib import Path\nBASELINE_REQUIRED = True\n"
        "class Changed(unittest.TestCase):\n"
        "    def test_migration_environment(self):\n"
        "        self.assertEqual(Path(os.environ['URLSHORTENER_BASELINE_JAR']).read_text(), 'original jar')\n"
        "        self.assertEqual(Path(os.environ['URLSHORTENER_JAR']).read_text(), 'candidate jar')\n"
        "        self.assertEqual(Path.cwd().resolve(), Path(os.environ['URLSHORTENER_TEST_DIR']).resolve())\n"
    )
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "candidate")

    evidence = tmp_path / "evidence"
    report = validate(repo, evidence, baseline)
    assert report["ok"], report["output"]
    assert report["checks"] == {"candidate-junit": 1, "original-junit": 1,
                                "original-http": 1, "candidate-http": 1}
    assert "original junit suite" in (evidence / "original-junit.log").read_text()
    assert all(cmd["exit_code"] == 0 for cmd in report["commands"])
    assert all(Path(path).exists() for path in report["artifacts"])
    assert git(repo, "status", "--short") == ""

    # A passing replacement suite must not hide a broken original contract.
    (repo / "revision.txt").write_text("regression")
    http.write_text(
        "import unittest\nclass Replacement(unittest.TestCase):\n"
        "    def test_trivial(self):\n        self.assertTrue(True)\n"
    )
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "candidate with a broken original contract")
    failed = validate(repo, tmp_path / "regression-evidence", baseline)
    assert not failed["ok"]
    assert "original-http exited 1" in failed["output"]
    assert "test_uses_candidate" in failed["output"]


def test_failed_build_keeps_exit_code_and_full_log(tmp_path):
    repo = tmp_path / "project"
    repo.mkdir()
    wrapper = repo / "mvnw"
    wrapper.write_text("#!/bin/sh\necho compile-failure >&2\nexit 7\n")
    wrapper.chmod(0o755)

    report = validate(repo, tmp_path / "evidence")
    assert not report["ok"]
    assert report["commands"][0]["exit_code"] == 7
    assert "compile-failure" in report["output"]
    assert Path(report["artifacts"][0]).read_text().strip() == "compile-failure"
