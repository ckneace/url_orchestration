"""Exercise the validator using a tiny fake Maven build and real Git/subprocesses."""

import os
import shutil
import subprocess
from contextlib import contextmanager
from pathlib import Path

import pytest

from orchestration.postgres import postgres_cluster

from orchestration.validation import validate


def git(repo, *args):
    return subprocess.check_output(["git", *args], cwd=repo, text=True).strip()


@pytest.fixture
def test_databases(monkeypatch):
    calls = []

    @contextmanager
    def cluster(work):
        def database_env(label):
            calls.append(label)
            return {**os.environ, "SHORTENER_TEST_DATABASE": label}
        yield database_env

    monkeypatch.setattr("orchestration.validation.postgres_cluster", cluster)
    return calls


def test_validation_builds_exact_old_jar_and_runs_original_tests(tmp_path, test_databases):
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
    assert test_databases == ["candidate-junit", "baseline-package", "original-junit",
                              "original-http", "candidate-http"]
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


def test_failed_build_keeps_exit_code_and_full_log(tmp_path, test_databases):
    repo = tmp_path / "project"
    repo.mkdir()
    wrapper = repo / "mvnw"
    wrapper.write_text("#!/bin/sh\necho compile-failure >&2\nexit 7\n")
    wrapper.chmod(0o755)

    report = validate(repo, tmp_path / "evidence")
    assert not report["ok"]
    assert test_databases == ["candidate-junit"]
    assert report["commands"][0]["exit_code"] == 7
    assert "compile-failure" in report["output"]
    assert Path(report["artifacts"][0]).read_text().strip() == "compile-failure"


@pytest.mark.skipif(not (shutil.which("pg_ctl") or shutil.which("pg_config")),
                    reason="PostgreSQL server tools are required for the database integration test")
def test_postgres_isolates_databases_and_stops_after_error(tmp_path, monkeypatch):
    def sql(env, query):
        return subprocess.check_output(["psql", "-XAtw", "-v", "ON_ERROR_STOP=1", "-c", query],
                                       text=True, env=env).strip()

    monkeypatch.setenv("PGSERVICE", "operator-connection-must-be-ignored")
    monkeypatch.setenv("SPRING_DATASOURCE_URL", "jdbc:postgresql://do-not-connect.invalid/production")
    with pytest.raises(RuntimeError, match="simulated failure"):
        with postgres_cluster(tmp_path) as database_env:
            junit = database_env("candidate-junit")
            http = database_env("candidate-http")
            for env in (junit, http):
                assert env["PGHOST"] == "127.0.0.1"
                assert env["SPRING_DATASOURCE_URL"] == (
                    f"jdbc:postgresql://127.0.0.1:{env['PGPORT']}/{env['PGDATABASE']}"
                )
                assert env["PGDATABASE"] == env["SHORTENER_TEST_DATABASE"] == sql(env, "SELECT current_database()")
                assert sql(env, "SELECT rolsuper FROM pg_roles WHERE rolname = current_user") == "f"
                assert env["SPRING_DATASOURCE_USERNAME"] == env["PGUSER"]
                assert env["SPRING_DATASOURCE_PASSWORD"] == env["PGPASSWORD"]
            sql(junit, "CREATE TABLE isolated (id integer PRIMARY KEY)")
            assert sql(http, "SELECT to_regclass('isolated') IS NULL") == "t"
            sql(http, "CREATE DATABASE brownfield_restore")
            raise RuntimeError("simulated failure")
    assert not (tmp_path / "postgres-data/postmaster.pid").exists()
