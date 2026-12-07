import json
import subprocess
from pathlib import Path

import pytest

from orchestration import promote as promotion


@pytest.fixture
def repository(tmp_path, monkeypatch):
    monkeypatch.setattr(promotion, "ROOT", tmp_path)

    def git(*args):
        return subprocess.run(
            ["git", *args], cwd=tmp_path, check=True, capture_output=True, text=True
        ).stdout.strip()

    git("init", "-q", "-b", "main")
    git("config", "user.name", "Test")
    git("config", "user.email", "test@example.com")
    git("commit", "-q", "--allow-empty", "-m", "Java-free baseline")
    git("branch", "greenfield")
    git("branch", "brownfield")
    return git


def commit(git, filename, contents):
    path = promotion.ROOT / filename
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(contents)
    git("add", "--", filename)
    git("commit", "-q", "-m", filename)
    return git("rev-parse", "HEAD")


def release(git, stage):
    run_id = "live-" + stage
    base = git("rev-parse", "HEAD")
    git("checkout", "-q", "-b", "codex/reviewed/" + run_id)
    sha = commit(git, "src/main/java/Feature.java", stage)
    git("checkout", "-q", "main")
    state = {
        "run_id": run_id, "status": "released", "baseline": base, "revision": sha,
        "decisions": [{"kind": "release", "action": "approve", "code_revision": sha}],
        "validations": [{"ok": True, "revision": sha}],
    }
    live = promotion.ROOT / ".runs" / run_id
    live.mkdir(parents=True)
    (live / "state.json").write_text(json.dumps(state))
    (live / "lock").touch()
    return sha


def test_greenfield_promotes_first_release_to_main_and_brownfield(repository):
    git = repository
    baseline = git("rev-parse", "greenfield")
    candidate = release(git, "greenfield")

    promotion.promote("greenfield")

    assert git("rev-parse", "main", "brownfield", "v1-greenfield").splitlines() == [candidate] * 3
    assert git("rev-parse", "greenfield") == baseline


@pytest.mark.parametrize("stage", ["brownfield", "analytics"])
def test_workflow_updates_preserve_stage_application_baseline(repository, stage):
    git = repository
    greenfield = git("rev-parse", "greenfield")
    first = commit(git, "src/main/java/ShortLink.java", "class ShortLink {}")
    git("tag", "v1-greenfield")
    git("branch", "-f", "brownfield", first)
    if stage == "analytics":
        commit(git, "src/main/java/Expiration.java", "class Expiration {}")
        git("tag", "v2-expiration")
    workflow = commit(git, "orchestration/graph.py", "# updated runner instructions")
    if stage == "brownfield":
        git("branch", "-f", "brownfield", workflow)
    brownfield = git("rev-parse", "brownfield")
    candidate = release(git, stage)

    promotion.promote(stage)
    promotion.promote(stage)

    assert git("rev-parse", "main") == candidate
    assert git("rev-parse", "v1-greenfield") == first
    assert git("rev-parse", "greenfield") == greenfield
    assert git("rev-parse", "brownfield") == brownfield
    if stage == "brownfield":
        assert git("rev-parse", "v2-expiration") == candidate
    assert (promotion.ROOT / ".runs" / "archive" / "live-releases" / f"live-{stage}" / "state.json").is_file()


@pytest.mark.parametrize("obstacle", ["app-change", "diverged-main", "existing-tag"])
def test_brownfield_refuses_conflicting_changes_before_updating_refs(repository, obstacle):
    git = repository
    release_v1 = commit(git, "src/main/java/ShortLink.java", "class ShortLink {}")
    git("tag", "v1-greenfield")
    git("branch", "-f", "brownfield", release_v1)
    if obstacle == "app-change":
        commit(git, "src/main/resources/application.yml", "port: 1234")
    candidate = release(git, "brownfield")
    if obstacle == "diverged-main":
        commit(git, "README.md", "operator change after approval")
    elif obstacle == "existing-tag":
        git("tag", "v2-expiration", release_v1)
    original_main = git("rev-parse", "main")

    with pytest.raises(ValueError):
        promotion.promote("brownfield")

    assert git("rev-parse", "main") == original_main
    assert git("rev-parse", "brownfield") == release_v1
    assert git("rev-parse", "codex/reviewed/live-brownfield") == candidate
    assert git("tag", "-l", "v2-expiration") == ("v2-expiration" if obstacle == "existing-tag" else "")


def test_docs_landing_records_both_shas_and_recovers_after_refs_update(repository, monkeypatch, capsys):
    git = repository
    git("tag", "v2-expiration")
    candidate = release(git, "analytics")
    commit(git, "README.md", "Clarified setup")
    commit(git, "examples/03-analytics.md", "Clarified brief")
    git("merge", "--no-ff", "-m", "Land approved code alongside docs", candidate)
    landing = git("rev-parse", "main")

    def interrupt_archive(self, target):
        raise OSError("archive temporarily unavailable")

    with monkeypatch.context() as patch:
        patch.setattr(Path, "rename", interrupt_archive)
        with pytest.raises(OSError, match="archive temporarily unavailable"):
            promotion.promote("analytics")
    assert not git("branch", "--list", "codex/reviewed/live-analytics")
    promotion.promote("analytics")
    promotion.promote("analytics")

    assert git("rev-parse", "main") == landing
    assert git("rev-parse", "v3-analytics") == candidate
    assert candidate != landing
    receipt = promotion.ROOT / ".runs/archive/live-releases/live-analytics/promotion.json"
    assert json.loads(receipt.read_text()) == {"reviewed_revision": candidate, "main_revision": landing}
    assert f"reviewed at {candidate}, promoted to main at {landing}" in capsys.readouterr().out


@pytest.mark.parametrize("path", ["src/main/java/Feature.java", "orchestration/nodes.py",
                                   "tests/test_workflow.py", "examples/plans/unreviewed.md"])
def test_promotion_refuses_unreviewed_changes_after_candidate(repository, path):
    git = repository
    git("tag", "v2-expiration")
    candidate = release(git, "analytics")
    git("merge", "--ff-only", candidate)
    head = commit(git, path, "unreviewed change")
    with pytest.raises(ValueError, match="already contain the reviewed commit"):
        promotion.promote("analytics")
    assert git("rev-parse", "main") == head
    assert git("rev-parse", "codex/reviewed/live-analytics") == candidate
    assert not git("tag", "--list", "v3-analytics")


def test_missing_review_ref_for_new_docs_landing_requires_prior_promotion_receipt(repository):
    git = repository
    git("tag", "v2-expiration")
    candidate = release(git, "analytics")
    git("merge", "--ff-only", candidate)
    commit(git, "README.md", "Operator notes")
    git("branch", "-D", "codex/reviewed/live-analytics")
    with pytest.raises(ValueError, match="published release ref"):
        promotion.promote("analytics")
    assert not git("tag", "--list", "v3-analytics")
