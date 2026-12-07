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
