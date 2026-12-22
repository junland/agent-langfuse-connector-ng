"""Export the completed Devin CLI turn selected by its Stop hook."""

from __future__ import annotations

import base64
import fcntl
import hashlib
import json
import re
import sqlite3
import subprocess
import sys
import traceback
import urllib.error
import urllib.request
from contextlib import closing
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

DATA_DIR = Path.home() / ".local" / "share" / "agent-langfuse"
STATE_PATH = DATA_DIR / "devin-state.json"
LOCK_PATH = DATA_DIR / "devin-state.lock"
LOG_PATH = DATA_DIR / "devin.log"
DB_PATH = Path.home() / ".local" / "share" / "devin" / "cli" / "sessions.db"
KEYCHAIN_SERVICE = "amp-langfuse"
MAX_CHARS = 20_000
EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


@dataclass
class Turn:
    start_index: int
    user: dict[str, Any]
    assistants: list[dict[str, Any]] = field(default_factory=list)


def attr(key: str, value: str) -> dict[str, Any]:
    return {"key": key, "value": {"stringValue": value}}


def json_attr(key: str, value: Any) -> dict[str, Any]:
    return attr(key, json.dumps(value, ensure_ascii=False, separators=(",", ":")))


def array_attr(key: str, values: list[str]) -> dict[str, Any]:
    return {
        "key": key,
        "value": {"arrayValue": {"values": [{"stringValue": value} for value in values]}},
    }


def stable_hex(seed: str, length: int) -> str:
    return hashlib.sha256(seed.encode("utf-8")).hexdigest()[:length]


def ns(value: datetime | None = None) -> str:
    moment = value or datetime.now(UTC)
    moment = moment.replace(tzinfo=UTC) if moment.tzinfo is None else moment.astimezone(UTC)
    delta = moment - EPOCH
    return str(((delta.days * 86_400 + delta.seconds) * 1_000_000 + delta.microseconds) * 1_000)


def parse_time(value: Any) -> datetime | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return datetime.fromtimestamp(float(value), UTC)
    if not isinstance(value, str) or not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def clip(value: Any) -> Any:
    if isinstance(value, str) and len(value) > MAX_CHARS:
        return value[:MAX_CHARS] + f"… [truncated; original length {len(value)}]"
    return value


def keychain_value(account: str) -> str | None:
    result = subprocess.run(
        ["security", "find-generic-password", "-s", KEYCHAIN_SERVICE, "-a", account, "-w"],
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    value = result.stdout.strip()
    return value if result.returncode == 0 and value else None


def credentials() -> tuple[str, str, str]:
    public_key = keychain_value("public-key")
    secret_key = keychain_value("secret-key")
    base_url = keychain_value("base-url") or "https://cloud.langfuse.com"
    if not public_key or not secret_key:
        raise RuntimeError("Langfuse credentials are missing from the macOS Keychain")
    return public_key, secret_key, base_url.rstrip("/")


def post_spans(harness: str, spans: list[dict[str, Any]], auth: tuple[str, str, str]) -> None:
    body = {
        "resourceSpans": [
            {
                "resource": {"attributes": [attr("service.name", f"{harness}-langfuse-hook")]},
                "scopeSpans": [
                    {"scope": {"name": "agent-langfuse-hooks", "version": "1.0.0"}, "spans": spans}
                ],
            }
        ]
    }
    public_key, secret_key, base_url = auth
    authorization = base64.b64encode(f"{public_key}:{secret_key}".encode()).decode("ascii")
    request = urllib.request.Request(
        f"{base_url}/api/public/otel/v1/traces",
        data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers={
            "Authorization": f"Basic {authorization}",
            "Content-Type": "application/json",
            "x-langfuse-ingestion-version": "4",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            if response.status < 200 or response.status >= 300:
                raise RuntimeError(f"Langfuse returned HTTP {response.status}")
    except urllib.error.HTTPError as error:
        raise RuntimeError(f"Langfuse returned HTTP {error.code}") from error


def read_session(db: Path, session_id: str) -> tuple[sqlite3.Row, list[Turn]]:
    with closing(sqlite3.connect(f"{db.as_uri()}?mode=ro", uri=True)) as connection:
        connection.row_factory = sqlite3.Row
        session = connection.execute(
            "SELECT * FROM sessions WHERE id = ?", (session_id,)
        ).fetchone()
        if session is None:
            raise ValueError(f"Devin session not found: {session_id}")
        rows = connection.execute(
            """
            WITH RECURSIVE chain(node_id, parent_node_id, chat_message, depth) AS (
              SELECT node_id, parent_node_id, chat_message, 0
              FROM message_nodes WHERE session_id = ? AND node_id = ?
              UNION ALL
              SELECT parent.node_id, parent.parent_node_id, parent.chat_message, chain.depth + 1
              FROM message_nodes parent JOIN chain ON parent.node_id = chain.parent_node_id
              WHERE parent.session_id = ?
            )
            SELECT chat_message FROM chain ORDER BY depth DESC
            """,
            (session_id, session["main_chain_id"], session_id),
        )
        turns: list[Turn] = []
        for index, row in enumerate(rows):
            try:
                message = json.loads(row["chat_message"])
            except (TypeError, json.JSONDecodeError):
                continue
            role = message.get("role")
            if role == "user" and (message.get("metadata") or {}).get("is_user_input") is True:
                turns.append(Turn(index, message))
            elif role == "assistant" and turns:
                turns[-1].assistants.append(message)
    return session, turns


def usage_details(assistants: list[dict[str, Any]]) -> dict[str, int]:
    def metric(message: dict[str, Any], key: str) -> int:
        metadata = message.get("metadata", {})
        metrics = metadata.get("metrics", {}) if isinstance(metadata, dict) else {}
        value = metrics.get(key) if isinstance(metrics, dict) else None
        try:
            return int(value) if value is not None else 0
        except (TypeError, ValueError):
            return 0

    input_tokens = sum(metric(message, "input_tokens") for message in assistants)
    output_tokens = sum(metric(message, "output_tokens") for message in assistants)
    cache_read = sum(metric(message, "cache_read_tokens") for message in assistants)
    cache_creation = sum(metric(message, "cache_creation_tokens") for message in assistants)
    return {
        "input": input_tokens,
        "output": output_tokens,
        "total": input_tokens + output_tokens + cache_read + cache_creation,
        **({"cache_read_input_tokens": cache_read} if cache_read else {}),
        **({"cache_creation_input_tokens": cache_creation} if cache_creation else {}),
    }


def model_fields(
    raw_model: str | None, display_model: str | None = None
) -> tuple[str, str, str, str]:
    raw = (raw_model or "unknown").strip()
    effort = "unknown"
    effort_source = "not-exposed"
    suffix = re.match(
        r"^(.*?)[(-](none|minimal|low|medium|high|xhigh|max|ultra)\)?(?:-priority)?$",
        raw,
        re.IGNORECASE,
    )
    if suffix:
        base = suffix.group(1).rstrip("-(")
        effort = suffix.group(2).lower()
        effort_source = "model-id"
    else:
        base = raw
        display = (display_model or "").lower()
        found = re.search(
            r"\b(none|minimal|low|medium|high|xhigh|max|ultra)(?:\s+thinking)?\b", display
        )
        if found:
            effort = found.group(1).lower()
            effort_source = "display-metadata"
    if " " in base and base.lower().startswith(("gemini ", "gpt ", "claude ")):
        base = re.sub(r"[^a-z0-9.]+", "-", base.lower()).strip("-")
        if base.startswith("claude-"):
            base = re.sub(r"(?<=\d)\.(?=\d)", "-", base)
    base = re.sub(r"^gpt-(\d+)-(\d+)(?=-|$)", r"gpt-\1.\2", base, flags=re.IGNORECASE)
    model = f"{base}({effort})" if effort != "unknown" else base
    return model, base, effort, effort_source


def emit_turn(
    *,
    harness: str,
    session_id: str,
    turn_id: str,
    prompt: str,
    output: str,
    model: str,
    model_base: str,
    model_source: str,
    reasoning_effort: str,
    reasoning_effort_source: str,
    usage: dict[str, int] | None = None,
    start_time: datetime | None = None,
    end_time: datetime | None = None,
    extra_metadata: dict[str, Any] | None = None,
    turn_number: int | None = None,
) -> str:
    trace_id = stable_hex(f"{harness}:{session_id}:{turn_id}", 32)
    root_id = stable_hex(f"{trace_id}:root", 16)
    generation_id = stable_hex(f"{trace_id}:generation", 16)
    display_name = harness[:1].upper() + harness[1:]
    trace_name = (
        f"{display_name} - Turn {turn_number}" if turn_number is not None else f"{harness} Turn"
    )
    tags = [f"harness:{harness}", f"model:{model}", f"reasoning-effort:{reasoning_effort}"]
    metadata = {
        "harness": harness,
        "model": model,
        "model_base": model_base,
        "model_source": model_source,
        "reasoning_effort": reasoning_effort,
        "reasoning_effort_source": reasoning_effort_source,
        **(extra_metadata or {}),
    }
    if turn_number is not None:
        metadata["turn_number"] = turn_number
    start = ns(start_time)
    end = ns(end_time)
    trace_context = [
        attr("langfuse.trace.name", trace_name),
        attr("langfuse.session.id", session_id),
        array_attr("langfuse.trace.tags", tags),
        *[json_attr(f"langfuse.trace.metadata.{key}", value) for key, value in metadata.items()],
    ]
    root = {
        "traceId": trace_id,
        "spanId": root_id,
        "name": trace_name,
        "kind": 1,
        "startTimeUnixNano": start,
        "endTimeUnixNano": end,
        "attributes": [
            *trace_context,
            attr("langfuse.observation.type", "agent"),
            json_attr("langfuse.observation.input", {"role": "user", "content": clip(prompt)}),
            json_attr(
                "langfuse.observation.output", {"role": "assistant", "content": clip(output)}
            ),
        ],
        "status": {"code": 1},
    }
    generation_attrs = [
        *trace_context,
        attr("langfuse.observation.type", "generation"),
        attr("langfuse.observation.model.name", model_base),
        json_attr("langfuse.observation.input", {"role": "user", "content": clip(prompt)}),
        json_attr("langfuse.observation.output", {"role": "assistant", "content": clip(output)}),
        attr("langfuse.observation.metadata.reasoning_effort", reasoning_effort),
        attr("langfuse.observation.metadata.reasoning_effort_source", reasoning_effort_source),
    ]
    if usage:
        generation_attrs.append(json_attr("langfuse.observation.usage_details", usage))
    generation = {
        "traceId": trace_id,
        "spanId": generation_id,
        "parentSpanId": root_id,
        "name": f"{harness} Generation",
        "kind": 1,
        "startTimeUnixNano": start,
        "endTimeUnixNano": end,
        "attributes": generation_attrs,
        "status": {"code": 1},
    }
    try:
        subprocess.run(
            [str(Path.home() / ".local/bin/agent-eval"), "ingest"],
            input=json.dumps(
                {
                    "id": trace_id,
                    "session_id": session_id,
                    "metadata": metadata,
                    "prompt": prompt,
                    "response": output,
                    "occurred_at": start_time.isoformat() if start_time else None,
                }
            ),
            text=True,
            capture_output=True,
            timeout=3,
            check=True,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        print(f"AgentEval local capture failed: {type(exc).__name__}", file=sys.stderr)
    post_spans(harness, [root, generation], credentials())
    return trace_id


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
