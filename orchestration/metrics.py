"""Compute run-level measurements from local live runs; unfinished runs are censored."""

import json
from datetime import datetime
from pathlib import Path


def read(path):
    return json.loads(path.read_text())


def at(timestamp):
    return datetime.fromisoformat(timestamp)


def fraction(numerator, denominator):
    return {"count": numerator, "samples": denominator, "rate": numerator / denominator if denominator else None}


def average(samples):
    return {"samples": len(samples), "mean_seconds": round(sum(samples) / len(samples), 3) if samples else None}


def metrics(root: Path):
    runs = terminal = released = retried = rolled_back = validated = 0
    recoveries, latencies = [], []
    for path in sorted(root.glob("*/run.json")):
        runs += 1
        state_file = path.with_name("state.json")
        state = read(state_file) if state_file.exists() else {}
        events = state.get("events", [])
        if state.get("status") in {"released", "rejected", "failed"}:
            terminal += 1
            released += int(state["status"] == "released")
            rolled_back += int(any(e["event"] == "rollback" and e.get("ok") for e in events))
            if events:
                latencies.append((at(events[-1]["at"]) - at(read(path)["started_at"])).total_seconds())
        if any(e["event"] == "validated" for e in events):
            validated += 1
            retried += int(any(e["event"] == "repair_started" for e in events))
        start = None
        for e in events:
            if e["event"] == "repair_started":
                start = at(e["at"])
            elif start and e["event"] == "validated" and e.get("ok"):
                recoveries.append((at(e["at"]) - start).total_seconds())
                start = None
            elif e["event"] == "rollback":
                start = None
    return {"runs": runs, "unfinished": runs - terminal, "release_success_per_terminal_run": fraction(released, terminal),
            "retry_per_validated_run": fraction(retried, validated),
            "verified_rollback_per_terminal_run": fraction(rolled_back, terminal),
            "repair_to_green": average(recoveries), "end_to_end_including_review": average(latencies)}
