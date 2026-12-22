"""Compare native Devin and Pi sessions with Langfuse Observations API v2 totals."""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime
from pathlib import Path

from . import paths
from .observations import LangfuseV2, default_window, group_traces

if str(paths.DEVIN_SOURCE) not in sys.path:
    sys.path.insert(0, str(paths.DEVIN_SOURCE))

from otlp import credentials as devin_credentials
from session import read_session as read_devin
from session import usage_details as devin_usage

EXPECTED_NAMES = {
    "pi": "Pi - Turn {n}",
    "devin": "Devin - Turn {n}",
}


def pi_credentials() -> tuple[str, str, str]:
    path = paths.HOME / ".pi" / "agent" / "pi-langfuse" / "config.json"
    config = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    if config.get("publicKey") and config.get("secretKey"):
        public, secret, host = config["publicKey"], config["secretKey"], config.get("host")
    else:
        public, secret = os.getenv("LANGFUSE_PUBLIC_KEY"), os.getenv("LANGFUSE_SECRET_KEY")
        host = os.getenv("LANGFUSE_BASE_URL") or os.getenv("LANGFUSE_HOST")
    if not public or not secret:
        raise ValueError(
            "set LANGFUSE_PUBLIC_KEY and LANGFUSE_SECRET_KEY or configure Pi credentials"
        )
    return public, secret, (host or "https://cloud.langfuse.com").rstrip("/")


def _pi_turn_finished(turn: list[dict]) -> bool:
    msg = turn[-1]
    return (
        msg.get("role") == "assistant"
        and msg.get("stopReason") not in ("toolUse", "aborted", "error")
        and not any(
            isinstance(block, dict) and block.get("type") == "toolCall"
            for block in msg.get("content", [])
        )
    )


def _pi_message_total(message: dict) -> int:
    usage = message.get("usage")
    if not isinstance(usage, dict) or not usage:
        raise ValueError("missing native assistant token usage")
    parts = [usage.get(k, 0) for k in ("input", "output", "cacheRead", "cacheWrite")]
    total = usage.get("totalTokens", sum(parts))
    if not all(type(n) is int and n >= 0 for n in [*parts, total]):
        raise ValueError("invalid Pi token count")
    return total


def read_pi_turns(path: Path, expected_session_id: str | None = None) -> list[dict]:
    records = [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    if not records or records[0].get("type") != "session" or not records[0].get("id"):
        raise ValueError("missing Pi session header or session ID")
    header, entries = records[0], records[1:]
    if expected_session_id and header["id"] != expected_session_id:
        raise SystemExit("Pi session ID does not match the saved session header")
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

    completed: list[tuple[int, list[dict]]] = []
    current: list[dict] = []
    number = 0
    for entry in entries:
        if entry.get("type") != "message":
            continue
        message = entry["message"]
        role = message.get("role")
        content = message.get("content")
        is_user = role == "user" and (
            isinstance(content, str)
            or (
                isinstance(content, list)
                and any(isinstance(b, dict) and b.get("type") == "text" for b in content)
                and not any(isinstance(b, dict) and b.get("type") == "tool_result" for b in content)
            )
        )
        if is_user:
            if current and _pi_turn_finished(current):
                completed.append((number, current))
            number += 1
            current = [message]
        elif number and role in ("assistant", "toolResult"):
            current.append(message)
    if current and _pi_turn_finished(current):
        completed.append((number, current))

    return [
        {
            "turn": turn_no,
            "total": sum(_pi_message_total(m) for m in msgs if m.get("role") == "assistant"),
            "path": str(path),
            "assistants": sum(1 for m in msgs if m.get("role") == "assistant"),
        }
        for turn_no, msgs in completed
    ]


def parse_pi(session_id: str) -> list[dict]:
    root = paths.HOME / ".pi" / "agent" / "sessions"
    matches = sorted(root.rglob(f"*{session_id}*.jsonl"))
    if not matches:
        raise SystemExit(f"native session not found under {root}")
    return read_pi_turns(matches[-1], session_id)


def parse_devin(session_id: str) -> list[dict]:
    db = paths.HOME / ".local" / "share" / "devin" / "cli" / "sessions.db"
    _, turns = read_devin(db, session_id)
    return [
        {
            "turn": n,
            "total": devin_usage(turn.assistants)["total"],
            "path": str(db),
            "assistants": len(turn.assistants),
        }
        for n, turn in enumerate(turns, 1)
    ]


def _parse_iso(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value else None


def command_verify(args: argparse.Namespace) -> int:
    if not args.harness or not args.session_id:
        raise SystemExit("--harness and --session-id are required")
    from_time, to_time = default_window()
    if args.from_time:
        from_time = _parse_iso(args.from_time)
    if args.to_time:
        to_time = _parse_iso(args.to_time)
    if from_time is None or to_time is None:
        raise SystemExit("invalid time window")

    parsers = {"devin": parse_devin, "pi": parse_pi}
    native = [] if args.skip_native else parsers[args.harness](args.session_id)
    auth = pi_credentials() if args.harness == "pi" else devin_credentials()
    rows = LangfuseV2(auth).observations(
        session_id=args.session_id,
        from_time=from_time,
        to_time=to_time,
    )
    traces = group_traces(rows)
    print(f"native turns: {[(t['turn'], t['total']) for t in native]}")
    print(f"Langfuse v2 traces: {len(traces)}")
    by_turn = {}
    for trace in traces:
        turn = trace["turn_number"]
        by_turn[turn] = trace
        print(
            f"  {trace['name']!r} turn_number={turn!r} "
            f"generation_total={trace['generation_total']} all_total={trace['all_total']} "
            f"tools={trace['tools']} tags={trace['tags']}"
        )
    if args.skip_native:
        print(f"Langfuse trace total={sum(trace['generation_total'] for trace in traces)}")
        print("native comparison skipped")
        return 0

    ok = True
    if len(traces) != len(native):
        ok = False
        print(f"TRACE COUNT MISMATCH: native {len(native)} vs Langfuse {len(traces)}")
    for item in native:
        expected = EXPECTED_NAMES[args.harness].format(n=item["turn"])
        trace = by_turn.get(item["turn"])
        if not trace:
            ok = False
            print(f"turn {item['turn']}: MISSING in Langfuse (native {item['total']})")
            continue
        name_ok = trace["name"] == expected
        token_ok = trace["generation_total"] == item["total"]
        ok = ok and name_ok and token_ok
        print(
            f"turn {item['turn']}: name={trace['name']!r} expected={expected!r} "
            f"name_ok={name_ok} token_ok={token_ok} "
            f"native={item['total']} langfuse={trace['generation_total']} tools={trace['tools']}"
        )
    native_sum = sum(item["total"] for item in native)
    lf_sum = sum(trace["generation_total"] for trace in by_turn.values())
    match = native_sum == lf_sum
    ok = ok and match
    print(f"native sum={native_sum} langfuse sum={lf_sum} MATCH={match}")
    return 0 if ok else 1
