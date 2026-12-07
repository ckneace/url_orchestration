"""Promote an approved release from main and archive its validation records."""
import argparse
import fcntl
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
# A stage can pick up operator instructions and runner fixes on top of its release.
WORKFLOW_PATHS = ("README.md", "AGENTS.md", "examples/", "orchestration/", "tests/",
                  "requirements.txt", "pytest.ini")
STAGES = {
    "greenfield": (None, "v1-greenfield"),
    "brownfield": ("v1-greenfield", "v2-expiration"),
    "analytics": ("v2-expiration", "v3-analytics"),
}


def git(*args, data=None):
    result = subprocess.run(["git", *args], cwd=ROOT, text=True, input=data, capture_output=True)
    if result.returncode:
        raise ValueError(result.stderr.strip() or f"git {' '.join(args)} failed")
    return result.stdout.strip()


def promote(stage):
    run_id = "live-" + stage
    before, tag = STAGES[stage]
    runs = ROOT / ".runs"
    live = runs / run_id
    archived = runs / "archive" / "live-releases" / run_id
    if not live.exists():
        if archived.is_dir():
            print(f"{run_id} was already promoted. Release records: {archived}")
            return
        raise ValueError(f"{run_id} has no approved release yet.")
    if archived.exists():
        raise ValueError(f"Archive path is already in use: {archived}")

    with (live / "lock").open("r") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        s = json.loads((live / "state.json").read_text())
        base, sha = s["baseline"], s["revision"]
        approved = any(d["kind"] == "release" and d["action"] == "approve" and
                       d["code_revision"] == sha and not d.get("stale_by") for d in s.get("decisions", []))
        test = (s.get("validations") or [{}])[-1]
        if (s.get("run_id") != run_id or s.get("status") != "released" or not approved
                or not test.get("ok") or test.get("revision") != sha):
            raise ValueError("Passing validation and release approval must identify the same commit.")
        seed = "refs/tags/" + before if before else "refs/heads/greenfield"
        seed_sha = git("rev-parse", seed + "^{commit}")
        if base != seed_sha:
            if before is None:
                raise ValueError(f"The run did not start at {seed}.")
            git("merge-base", "--is-ancestor", seed_sha, base)
            excludes = [f":(exclude){path}" for path in WORKFLOW_PATHS]
            if git("diff", "--name-only", "--no-renames", seed_sha, base, "--", ".", *excludes):
                raise ValueError(f"The baseline contains changes outside the workflow since {before}.")
        if git("symbolic-ref", "--short", "HEAD") != "main":
            raise ValueError("Promote from the main checkout.")
        head = git("rev-parse", "HEAD")
        landing = sha
        receipt = live / "promotion.json"
        if head not in (seed_sha, base, sha):
            if (git("merge-base", sha, head) != sha or
                    git("diff", "--name-only", "--no-renames", sha, head, "--", ".",
                        ":(top,exclude,literal)README.md", ":(top,exclude,glob)examples/*.md")):
                raise ValueError("main must already contain the reviewed commit with only README or example Markdown changes.")
            landing = head
        if git("status", "--porcelain", "--untracked-files=no"):
            raise ValueError("Review tracked changes in the main checkout before promotion.")
        git("merge-base", "--is-ancestor", base, sha)

        refs = dict(line.split() for line in git("for-each-ref","--format=%(refname) %(objectname)").splitlines())
        review = "refs/heads/codex/reviewed/" + run_id
        published = refs.get(review)
        if published != sha:
            # A prior invocation may have completed the refs before archiving the evidence.
            resumed_landing = (landing != sha and receipt.is_file() and
                               json.loads(receipt.read_text()) == {"reviewed_revision": sha, "main_revision": landing})
            if published is not None or (head != sha and not resumed_landing):
                raise ValueError("The published release ref must identify the validated commit.")
        updates = []
        if stage == "greenfield":
            branch = "refs/heads/brownfield"
            old = refs.get(branch)
            if old != sha:
                if old != base:
                    raise ValueError("The brownfield branch has independent work. Review it before promotion.")
                if "branch "+branch in git("worktree","list","--porcelain").splitlines():
                    raise ValueError("brownfield is checked out in a separate worktree.")
                updates.append(f"update {branch} {sha} {old}")
        if tag:
            tagref = "refs/tags/"+tag
            if tagref not in refs:
                updates.append(f"create {tagref} {sha}")
            elif git("rev-parse",tagref+"^{commit}") != sha:
                raise ValueError(f"Existing tag {tag} identifies another revision.")
        if published:
            if "branch "+review in git("worktree","list","--porcelain").splitlines():
                raise ValueError("The temporary review ref has an active worktree.")
            updates.append(f"delete {review} {sha}")

        archived.parent.mkdir(parents=True, exist_ok=True)
        if landing == sha:
            git("merge","--ff-only",sha)
        else:
            # Preserve the identity of the validated code and of its docs-only
            # landing, including on retry after the reviewed ref was removed.
            tmp = receipt.with_suffix(".tmp")
            tmp.write_text(json.dumps({"reviewed_revision": sha, "main_revision": landing}) + "\n")
            tmp.replace(receipt)
        updates.insert(0, f"verify refs/heads/main {landing}")
        git("update-ref","--stdin",data="\n".join(updates)+"\n")
        live.rename(archived)
        print(f"{run_id} reviewed at {sha}, promoted to main at {landing}. Release records: {archived}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=STAGES)
    try:
        promote(parser.parse_args().stage)
    except (ValueError, OSError) as exc:
        sys.exit(str(exc))
