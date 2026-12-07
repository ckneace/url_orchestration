import json

from orchestration.metrics import metrics


def test_incomplete_runs_and_recovery_denominators(tmp_path):
    live = tmp_path / "waiting"
    live.mkdir()
    (live / "run.json").write_text('{"started_at":"2026-01-01T00:00:00+00:00"}')
    (live / "state.json").write_text(json.dumps({"status": "working", "events": [
        {"event": "rollback", "ok": True, "at": "2026-01-01T00:00:05+00:00"}]}))
    report = metrics(tmp_path)
    assert report["unfinished"] == 1
    assert report["release_success_per_terminal_run"]["rate"] is None
    assert report["retry_per_validated_run"]["rate"] is None
    assert report["verified_rollback_per_terminal_run"]["count"] == 0
    assert report["repair_to_green"]["mean_seconds"] is None

    done = tmp_path / "done"
    done.mkdir()
    (done / "run.json").write_text((live / "run.json").read_text())
    (done / "state.json").write_text(json.dumps({"status": "released", "events": [
        {"event": "validated", "ok": False, "at": "2026-01-01T00:00:10+00:00"},
        {"event": "repair_started", "at": "2026-01-01T00:00:11+00:00"},
        {"event": "validated", "ok": True, "at": "2026-01-01T00:00:40+00:00"},
        {"event": "released", "at": "2026-01-01T00:00:59+00:00"}]}))
    report = metrics(tmp_path)
    assert (report["runs"], report["unfinished"]) == (2, 1)
    assert report["release_success_per_terminal_run"] == {"count": 1, "samples": 1, "rate": 1}
    assert report["retry_per_validated_run"] == {"count": 1, "samples": 1, "rate": 1}
    assert report["verified_rollback_per_terminal_run"]["rate"] == 0
    assert report["repair_to_green"] == {"samples": 1, "mean_seconds": 29}
    assert report["end_to_end_including_review"] == {"samples": 1, "mean_seconds": 59}


def test_archived_runs_count_distinct_attempts_without_counting_a_copy_twice(tmp_path):
    def save(folder, start, status, events):
        folder.mkdir(parents=True)
        (folder / "run.json").write_text(json.dumps({"run_id": "live-brownfield", "started_at": start}))
        (folder / "state.json").write_text(json.dumps({"status": status, "events": events}))

    first = "2026-01-01T00:00:00+00:00"
    second = "2026-01-01T01:00:00+00:00"
    save(tmp_path / "archive/failed-attempts/older", first, "failed", [
        {"event": "validated", "ok": False, "at": first},
        {"event": "repair_started", "at": first},
        {"event": "rollback", "ok": True, "at": first},
    ])
    save(tmp_path / "live-brownfield", second, "release_review", [])
    save(tmp_path / "archive/live-releases/live-brownfield", second, "released", [
        {"event": "validated", "ok": True, "at": second},
        {"event": "released", "at": second},
    ])
    report = metrics(tmp_path)
    assert (report["runs"], report["unfinished"]) == (2, 0)
    for metric in ("release_success_per_terminal_run", "retry_per_validated_run", "verified_rollback_per_terminal_run"):
        assert report[metric] == {"count": 1, "samples": 2, "rate": 0.5}
