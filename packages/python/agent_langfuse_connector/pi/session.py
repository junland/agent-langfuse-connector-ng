"""Read the latest branch and native usage of completed Pi turns."""

import json
from collections.abc import Iterator
from pathlib import Path
from typing import NamedTuple


class Entry(NamedTuple):
    id: str
    timestamp: str
    message: dict
    effort: str


def read_session(path: Path) -> tuple[dict, list[dict]]:
    records = []
    with path.open(encoding="utf-8") as stream:
        for line_no, line in enumerate(stream, 1):
            if not line.strip():
                continue
            try:
                record = json.loads(line)
            except json.JSONDecodeError as exc:
                raise ValueError(f"invalid JSON at line {line_no}") from exc
            if not isinstance(record, dict):
                raise TypeError(f"expected a Pi record at line {line_no}")
            records.append(record)
    if not records or records[0].get("type") != "session" or not records[0].get("id"):
        raise ValueError("missing Pi session header or session ID")
    header, entries = records[0], records[1:]
    if entries and any("parentId" in entry for entry in entries):
        nodes = {entry["id"]: entry for entry in entries}
        if len(nodes) != len(entries):
            raise ValueError("duplicate Pi entry ID")
        branch = []
        node = entries[-1]
        while node is not None:
            branch.append(node)
            del nodes[node["id"]]
            parent = node["parentId"]
            if parent is not None and parent not in nodes:
                raise ValueError("broken Pi session parent chain")
            node = nodes.get(parent)
        entries = branch[::-1]
    return header, entries


def completed_turns(entries: list[dict]) -> Iterator[tuple[int, list[Entry]]]:
    turn = []
    effort = "unknown"
    number = 0
    for index, entry in enumerate(entries):
        if entry.get("type") == "thinking_level_change":
            effort = entry["thinkingLevel"]
        if entry.get("type") != "message":
            continue
        message = entry["message"]
        role = message["role"]
        content = message.get("content")
        if role == "user" and (
            isinstance(content, str)
            or (
                isinstance(content, list)
                and any(block.get("type") == "text" for block in content)
                and not any(block.get("type") == "tool_result" for block in content)
            )
        ):
            if turn and finished(turn):
                yield number, turn
            number += 1
            turn = []
        elif not number or role not in ("assistant", "toolResult"):
            continue
        turn.append(Entry(entry.get("id", str(index)), entry["timestamp"], message, effort))
    if turn and finished(turn):
        yield number, turn


def finished(turn: list[Entry]) -> bool:
    msg = turn[-1].message
    return (
        msg["role"] == "assistant"
        and msg.get("stopReason")
        not in (
            "toolUse",
            "aborted",
            "error",
        )
        and not any(
            block.get("type") == "toolCall"
            for block in msg.get("content", [])
            if isinstance(block, dict)
        )
    )


def usage_details(message: dict) -> dict:
    usage = message.get("usage")
    if not isinstance(usage, dict) or not usage:
        raise ValueError("missing native assistant token usage")
    values = {
        key: usage.get(native, 0)
        for key, native in (
            ("input", "input"),
            ("output", "output"),
            ("cache_read_input_tokens", "cacheRead"),
            ("cache_creation_input_tokens", "cacheWrite"),
        )
    }
    values["total"] = usage.get("totalTokens", sum(values.values()))
    if not all(type(n) is int and n >= 0 for n in values.values()):
        raise ValueError("invalid Pi token count")
    return values
