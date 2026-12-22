"""Normalize Devin model metadata and emit single-turn Langfuse OTLP traces."""

from __future__ import annotations

import json
import re
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

from otlp import array_attr, attr, credentials, json_attr, ns, post_spans, stable_hex

MAX_CHARS = 20_000


def clip(value: Any) -> Any:
    if isinstance(value, str) and len(value) > MAX_CHARS:
        return value[:MAX_CHARS] + f"… [truncated; original length {len(value)}]"
    return value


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
