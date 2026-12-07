"""A scripted, local mock agent drives the real Git isolation and artifact code."""
import json
from pathlib import Path

import pytest

from orchestration.runtime import Runtime, git


class MockAgent:
    def __init__(self, files, status, summary):
        self.files = files
        self.status = status
        self.summary = summary

    def call(self, checkout, prompt, schema, evidence, context):
        assert not (checkout / "examples").exists()
        assert not (checkout / "orchestration").exists()
        assert not (checkout / "README.md").exists()
        assert not git(checkout, "remote")
        assert git(checkout, "rev-list", "--count", "HEAD").strip() == b"1"
        self.prompt = prompt
        assert self.status in schema["properties"]["status"]["enum"]
        return {"status": self.status, "summary": self.summary, "files": self.files}


@pytest.fixture
def runtime(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    git(source, "init", "-q")
    for name in ("AGENTS.md", "pom.xml", "README.md", "examples/later.md", "orchestration/nodes.py"):
        target = source / name
        target.parent.mkdir(exist_ok=True)
        target.write_text(name)
    git(source, "add", ".")
    git(source, "commit", "-qm", "starting point")
    revision = git(source, "rev-parse", "HEAD").decode().strip()
    return Runtime(source, tmp_path / "evidence-store", revision)


def work(runtime, task_id, files, result, revision=None, artifacts=(), *,
         status="completed", summary="mock result"):
    runtime.agent = MockAgent(result, status, summary)
    approval = {"kind": "design", "action": "approve", "revision": "p1-approved",
                "plan_revision": "p1-approved", "code_revision": runtime.baseline}
    assignment = {"id": task_id, "files": files, "role": "implementation", "design_approval": approval}
    return runtime.work("current requirement", assignment, revision or runtime.baseline, list(artifacts), 1)


def test_git_integration_replay_and_rollback(runtime):
    name = "src/main/java/One.java"
    changes = [{"path": name, "content": "one\n"}]
    artifact = work(runtime, "first", [name], changes)
    revision = runtime.integrate(runtime.baseline, [artifact])
    assert (runtime.checkout / name).read_text() == "one\n"

    next_name = "src/main/java/Two.java"
    dependent = work(runtime, "second", [next_name], [{"path": next_name, "content": "two\n"}],
                     revision, [artifact])
    assert name in runtime.agent.prompt
    second = runtime.integrate(revision, [dependent])
    assert second != revision

    (runtime.checkout / "untracked").write_text("temporary build output")
    assert runtime.rollback(runtime.baseline) == runtime.baseline
    assert not (runtime.checkout / "untracked").exists()
    runtime.integrate(runtime.baseline, [dependent])
    assert (runtime.checkout / next_name).is_file()
    assert not (runtime.checkout / name).exists()


def test_runtime_rejects_overlaps_and_stale_or_tampered_artifacts(runtime):
    changes = [{"path": "pom.xml", "content": "new"}]
    artifact = work(runtime, "build", ["pom.xml"], changes)
    with pytest.raises(ValueError, match="Conflicting"):
        runtime.integrate(runtime.baseline, [artifact, artifact])
    assert runtime.revision() == runtime.baseline
    revision = runtime.integrate(runtime.baseline, [artifact])
    with pytest.raises(ValueError, match="stale"):
        runtime.integrate(revision, [artifact])
    manifest = runtime.evidence / artifact["ref"] / "changes.json"
    manifest.write_text(json.dumps({}))
    with pytest.raises(ValueError, match="digest"):
        runtime.integrate(revision, [artifact])


@pytest.mark.parametrize("path", ["../audit.json", "src/main/../../audit.json", "src/main/.git/config",
                                  "orchestration/graph.py", "acceptance/test_api.py"])
def test_runtime_rejects_paths_outside_assignment(runtime, path):
    with pytest.raises(ValueError, match="Invalid files"):
        work(runtime, "implementation", [path], [])
    with pytest.raises(ValueError, match="Out-of-scope"):
        work(runtime, "implementation", ["pom.xml"], [{"path": path, "content": "bad"}])


@pytest.mark.parametrize("status,changes", [
    ("blocked", []),
    ("blocked", [{"path": "pom.xml", "content": "partial work"}]),
    ("completed", []),
    ("completed", [{"path": "pom.xml", "content": "pom.xml"}]),
])
def test_runtime_rejects_undelivered_worker_results(runtime, status, changes):
    with pytest.raises(ValueError):
        work(runtime, "app", ["pom.xml"], changes, status=status)
    assert runtime.revision() == runtime.baseline


def test_runtime_accepts_verified_no_change_for_satisfied_task(runtime):
    artifact = work(runtime, "app", ["pom.xml"], [], status="already_satisfied",
                    summary="Checked pom.xml at the assigned revision. It already has the requested build setup.")
    assert not artifact["files"]
    assert runtime.integrate(runtime.baseline, [artifact]) == runtime.baseline
