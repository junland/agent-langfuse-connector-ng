"""Translate saved Pi turns to deterministic OTLP spans."""

from ..otlp import array_attr, attr, json_attr, ns, parse_time, stable_hex
from .session import Entry, usage_details


def timestamp(value: str) -> str:
    moment = parse_time(value)
    if moment is None or moment.tzinfo is None:
        raise ValueError("invalid Pi entry timestamp")
    return ns(moment)


def turn_spans(session_id: str, number: int, turn: list[Entry], source: dict) -> list[dict]:
    turn_id, start, _, _ = turn[0]
    _, end, last, effort = turn[-1]
    trace = stable_hex(f"pi:{session_id}:{turn_id}", 32)
    root = stable_hex(f"{trace}:root", 16)
    name = f"Pi - Turn {number}"
    model = last.get("model") or "unknown"
    label = model if effort == "unknown" else f"{model}({effort})"
    metadata = {
        "harness": "pi",
        "turn_number": number,
        "model": label,
        "model_base": model,
        "model_source": "pi-message" if model != "unknown" else "not-exposed",
        "reasoning_effort": effort,
        "reasoning_effort_source": "pi-session" if effort != "unknown" else "not-exposed",
        **source,
    }
    context = [
        attr("langfuse.trace.name", name),
        attr("langfuse.session.id", session_id),
        array_attr(
            "langfuse.trace.tags", ["harness:pi", f"model:{label}", f"reasoning-effort:{effort}"]
        ),
        *[json_attr(f"langfuse.trace.metadata.{k}", v) for k, v in metadata.items()],
    ]

    def span(sid, title, kind, begin, finish, attrs, parent=None, error=False):
        return {
            "traceId": trace,
            "spanId": sid,
            "name": title,
            "kind": 1,
            **({"parentSpanId": parent} if parent else {}),
            "startTimeUnixNano": timestamp(begin),
            "endTimeUnixNano": timestamp(finish),
            "attributes": [*context, attr("langfuse.observation.type", kind), *attrs],
            "status": {"code": 2 if error else 1},
        }

    spans = [span(root, name, "agent", start, end, [])]
    calls = {}
    previous = start
    for entry_id, when, msg, thinking in turn[1:]:
        if msg["role"] == "assistant":
            sid = stable_hex(f"{trace}:generation:{entry_id}", 16)
            attrs = [
                attr("langfuse.observation.model.name", msg.get("model") or "unknown"),
                attr("langfuse.observation.metadata.reasoning_effort", thinking),
                attr(
                    "langfuse.observation.metadata.reasoning_effort_source",
                    "pi-session" if thinking != "unknown" else "not-exposed",
                ),
                json_attr("langfuse.observation.usage_details", usage_details(msg)),
            ]
            spans.append(span(sid, "Pi Generation", "generation", previous, when, attrs, root))
            for block in msg.get("content", []):
                if isinstance(block, dict) and block.get("type") == "toolCall":
                    calls[block["id"]] = (when, sid)
        else:
            begin, parent = calls.get(msg.get("toolCallId"), (when, root))
            spans.append(
                span(
                    stable_hex(f"{trace}:tool:{entry_id}", 16),
                    msg.get("toolName") or "Pi Tool",
                    "tool",
                    begin,
                    when,
                    [],
                    parent,
                    bool(msg.get("isError")),
                )
            )
        previous = when
    return spans
