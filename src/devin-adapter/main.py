"""Export the completed Devin CLI turn selected by its Stop hook."""

from __future__ import annotations

import fcntl
import json
import sys
import traceback
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from otlp import parse_time
from session import read_session, usage_details
from traces import emit_turn, model_fields

DATA_DIR = Path.home() / ".local" / "share" / "agent-langfuse"
STATE_PATH = DATA_DIR / "devin-state.json"
LOCK_PATH = DATA_DIR / "devin-state.lock"
LOG_PATH = DATA_DIR / "devin.log"
DB_PATH = Path.home() / ".local" / "share" / "devin" / "cli" / "sessions.db"


def log(message: str) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    with LOG_PATH.open("a", encoding="utf-8") as handle:
        handle.write(message.rstrip() + "\n")


def read_state() -> dict[str, str]:
    try:
        value = json.loads(STATE_PATH.read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def write_state(value: dict[str, str]) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp_path = STATE_PATH.with_suffix(".tmp")
    tmp_path.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    tmp_path.replace(STATE_PATH)


def main(payload: dict[str, Any]) -> None:
    session_id = str(payload.get("session_id") or "")
    prompt_id = str(payload.get("prompt_id") or "")
    if not session_id:
        raise RuntimeError("Devin hook input omitted session_id")

    session, turns = read_session(DB_PATH, session_id)
    if not turns:
        raise RuntimeError("No user-authored turn found on Devin's main chain")
    turn = turns[-1]
    user, assistants = turn.user, turn.assistants
    if not assistants:
        raise RuntimeError("No assistant response found after Devin's latest user prompt")

    turn_id = prompt_id or str(user.get("message_id") or user.get("uuid") or turn.start_index)
    state_key = f"{session_id}:{turn_id}"
    state = read_state()
    if state_key in state:
        return

    assistant = assistants[-1]
    assistant_metadata = (
        assistant.get("metadata", {}) if isinstance(assistant.get("metadata"), dict) else {}
    )
    response_dimensions = assistant_metadata.get("response_dimensions", [])
    display_model = None
    for dimension in response_dimensions if isinstance(response_dimensions, list) else []:
        try:
            if dimension.get("uid") == "model":
                display_model = dimension["kind"]["Metric"]["value"]
                break
        except (KeyError, TypeError):
            continue
    raw_model = assistant_metadata.get("generation_model") or session["model"]
    model, model_base, effort, effort_source = model_fields(
        str(raw_model), str(display_model or "")
    )
    turn_number = len(turns)
    trace_id = emit_turn(
        harness="devin",
        session_id=session_id,
        turn_id=turn_id,
        prompt=str(user.get("content") or ""),
        output=str(assistant.get("content") or ""),
        model=model,
        model_base=model_base,
        model_source="devin-message",
        reasoning_effort=effort,
        reasoning_effort_source=f"devin-{effort_source}",
        usage=usage_details(assistants),
        start_time=parse_time(assistant_metadata.get("started_generation_at")),
        end_time=parse_time(assistant_metadata.get("created_at")),
        extra_metadata={
            "native_model": str(raw_model),
            "display_model": str(display_model or ""),
            "agent_mode": str(session["agent_mode"]),
            "prompt_id": turn_id,
        },
        turn_number=turn_number,
    )
    state[state_key] = trace_id
    write_state(state)
    log(f"exported {state_key} trace={trace_id}")


if __name__ == "__main__":
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        with LOCK_PATH.open("a+", encoding="utf-8") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            incoming = sys.stdin.read()
            if not incoming.strip():
                raise RuntimeError("empty Devin hook input")
            payload = json.loads(incoming)
            if not isinstance(payload, dict):
                raise TypeError("expected JSON object from Devin hook")
            main(payload)
    except Exception as error:  # noqa: BLE001 - hook errors must not interrupt the host
        log(f"ERROR {type(error).__name__}: {error}\n{traceback.format_exc()}")
    print("{}")
