"""The single coding-provider adapter. Every role uses the same read-only CLI."""
from __future__ import annotations

import json
import shutil
import subprocess
from datetime import datetime, timezone
from pathlib import Path


MACOS_BUNDLED_CODEX = Path(
    "/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex"
)


def codex_executable() -> str:
    executable = shutil.which("codex") or shutil.which(str(MACOS_BUNDLED_CODEX))
    if not executable:
        raise FileNotFoundError("Codex CLI is unavailable. Add the installed codex executable to PATH.")
    return executable


def record(path: Path, value: object) -> None:
    path.write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def timestamp() -> str:
    return datetime.now(timezone.utc).isoformat()


class Codex:
    def call(self, checkout: Path, prompt: str, schema: dict, evidence: Path, context: dict) -> dict:
        schema_path = evidence / "schema.json"
        response_path = evidence / "response.json"
        record(schema_path, schema)
        (evidence / "prompt.txt").write_text(prompt, encoding="utf-8")
        argv = [
            "codex", "--ask-for-approval", "never", "exec", "--ephemeral",
            "--ignore-user-config", "--ignore-rules", "--sandbox", "read-only",
            "-c", 'model_provider="openai"', "-c", 'web_search="disabled"',
            "--cd", str(checkout), "--json", "--output-schema", str(schema_path),
            "--output-last-message", str(response_path), "-",
        ]
        call = {**context, "started_at": timestamp(), "provider": "openai", "argv": argv}
        try:
            argv[0] = codex_executable()
            with (evidence / "events.jsonl").open("w") as events, (evidence / "stderr.log").open("w") as errors:
                process = subprocess.run(argv, cwd=checkout, input=prompt, text=True,
                                         stdout=events, stderr=errors, timeout=1200)
            call["exit_code"] = process.returncode
            if process.returncode:
                raise RuntimeError(f"Codex exited {process.returncode}. Inspect {evidence}/stderr.log and events.jsonl")
            if context["task_id"] == "planner":
                events = (evidence / "events.jsonl").read_text(encoding="utf-8").splitlines()
                if not any(successful_shell_command(json.loads(line)) for line in events if line.strip()):
                    raise RuntimeError("planner returned without a recorded shell inspection")
            return json.loads(response_path.read_text(encoding="utf-8"))
        except (OSError, subprocess.TimeoutExpired, ValueError, RuntimeError) as exc:
            call["error"] = str(exc)
            raise RuntimeError(f"Codex call failed ({exc}). Evidence: {evidence}") from exc
        finally:
            record(evidence / "call.json", {**call, "finished_at": timestamp()})


def successful_shell_command(event: dict) -> bool:
    item = event.get("item", {})
    return (event.get("type") == "item.completed" and item.get("type") == "command_execution"
            and item.get("exit_code") == 0 and bool(item.get("aggregated_output", "").strip()))


def obj(**properties: dict) -> dict:
    return {"type": "object", "properties": properties,
            "required": list(properties), "additionalProperties": False}


def array(items: dict) -> dict:
    return {"type": "array", "items": items}


STRING = {"type": "string"}
STRINGS = array(STRING)
PLAN_SCHEMA = obj(
    overview=STRING, api=STRING, schema=STRING, inspected_files=STRINGS, question=STRING,
    tasks=array(obj(id=STRING, role={"type": "string", "enum": ["implementation", "acceptance", "documentation"]},
                    description=STRING, depends_on=STRINGS, files=STRINGS, acceptance=STRINGS,
                    contracts=array({"type": "string", "enum": ["api", "schema"]}))),
)
CHANGES_SCHEMA = obj(
    status={"type": "string", "enum": ["completed", "already_satisfied", "blocked"]},
    summary=STRING,
    files=array(obj(path=STRING, content={"type": ["string", "null"]})),
)
