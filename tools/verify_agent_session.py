#!/usr/bin/env python3
"""Compare native agent sessions with Langfuse Observations API v2 totals."""
from __future__ import annotations

import argparse
import json
import pathlib
import sqlite3
from datetime import datetime

from langfuse_v2 import LangfuseV2, default_window, group_traces

HOME = pathlib.Path.home()
EXPECTED_NAMES = {
    "pi": "Pi - Turn {n}",
    "devin": "Devin - Turn {n}",
}


def usage_total(usage: dict) -> int:
    if not isinstance(usage, dict):
        return 0
    for key in ("totalTokens", "total_tokens", "total"):
        if isinstance(usage.get(key), (int, float)):
            return int(usage[key])
    return sum(int(usage.get(key) or 0) for key in (
        "input", "output", "cacheRead", "cacheWrite",
        "input_tokens", "output_tokens",
        "cache_read_tokens", "cache_creation_tokens",
        "cache_read_input_tokens", "cache_creation_input_tokens",
        "inputTokens", "outputTokens", "cacheReadInputTokens", "cacheCreationInputTokens",
    ))


def parse_pi(session_id: str) -> list[dict]:
    root = HOME / ".pi/agent/sessions"
    matches = sorted(root.rglob(f"*{session_id}*.jsonl"))
    if not matches:
        raise SystemExit(f"native session not found under {root}")
    path = matches[-1]
    turns: list[dict] = []
    current = None
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            continue
        if entry.get("type") != "message":
            continue
        message = entry.get("message") or {}
        role = message.get("role")
        content = message.get("content")
        is_user = role == "user"
        if is_user and isinstance(content, list):
            is_user = any(block.get("type") == "text" for block in content if isinstance(block, dict))
            is_user = is_user and not any(block.get("type") == "tool_result" for block in content if isinstance(block, dict))
        if is_user:
            current = {"turn": len(turns) + 1, "total": 0, "assistants": 0}
            turns.append(current)
        elif role == "assistant" and current is not None:
            current["total"] += usage_total(message.get("usage") or {})
            current["assistants"] += 1
    return [{"turn": t["turn"], "total": t["total"], "path": str(path), "assistants": t["assistants"]} for t in turns]


def parse_devin(session_id: str) -> list[dict]:
    db = HOME / ".local/share/devin/cli/sessions.db"
    connection = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    session = connection.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone()
    if session is None:
        raise SystemExit(f"Devin session not found: {session_id}")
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
        SELECT node_id, chat_message FROM chain ORDER BY depth DESC
        """,
        (session_id, session["main_chain_id"], session_id),
    ).fetchall()
    messages = []
    for row in rows:
        try:
            messages.append(json.loads(row["chat_message"]))
        except (TypeError, json.JSONDecodeError):
            continue
    turns = []
    current = None
    for message in messages:
        role = message.get("role")
        if role == "user" and (message.get("metadata") or {}).get("is_user_input") is True:
            current = {"turn": len(turns) + 1, "total": 0, "assistants": 0}
            turns.append(current)
        elif role == "assistant" and current is not None:
            metrics = (message.get("metadata") or {}).get("metrics") or {}
            current["total"] += sum(int(metrics.get(k) or 0) for k in (
                "input_tokens", "output_tokens", "cache_read_tokens", "cache_creation_tokens",
            ))
            current["assistants"] += 1
    return [{"turn": t["turn"], "total": t["total"], "path": str(db), "assistants": t["assistants"]} for t in turns]


def parse_time(value: str | None):
    if not value:
        return None
    return datetime.fromisoformat(value)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--harness", required=True, choices=sorted(EXPECTED_NAMES))
    parser.add_argument("--session-id", required=True)
    parser.add_argument("--from", dest="from_time", default=None)
    parser.add_argument("--to", dest="to_time", default=None)
    parser.add_argument("--skip-native", action="store_true")
    args = parser.parse_args()

    from_time, to_time = default_window()
    if args.from_time:
        from_time = parse_time(args.from_time)
    if args.to_time:
        to_time = parse_time(args.to_time)
    if from_time is None or to_time is None:
        raise SystemExit("invalid time window")

    parsers = {"devin": parse_devin, "pi": parse_pi}
    native = [] if args.skip_native else parsers[args.harness](args.session_id)
    client = LangfuseV2()
    rows = client.observations(session_id=args.session_id, from_time=from_time, to_time=to_time)
    traces = group_traces(rows)
    print(f"native turns: {[(t['turn'], t['total']) for t in native]}")
    print(f"Langfuse v2 traces: {len(traces)}")
    by_turn = {}
    for trace in traces:
        turn = trace["turn_number"]
        by_turn[turn] = trace
        print(f"  {trace['name']!r} turn_number={turn!r} "
              f"generation_total={trace['generation_total']} all_total={trace['all_total']} "
              f"tools={trace['tools']} tags={trace['tags']}")
    if args.skip_native:
        print(f"Langfuse trace total={sum(trace['generation_total'] for trace in traces)}")
        print("native comparison skipped")
        return
    if len(traces) != len(native):
        print(f"TRACE COUNT MISMATCH: native {len(native)} vs Langfuse {len(traces)}")
    for item in native:
        expected = EXPECTED_NAMES[args.harness].format(n=item["turn"])
        trace = by_turn.get(item["turn"])
        if not trace:
            print(f"turn {item['turn']}: MISSING in Langfuse (native {item['total']})")
            continue
        print(f"turn {item['turn']}: name={trace['name']!r} expected={expected!r} "
              f"name_ok={trace['name'] == expected} token_ok={trace['generation_total'] == item['total']} "
              f"native={item['total']} langfuse={trace['generation_total']} tools={trace['tools']}")
    native_sum = sum(item["total"] for item in native)
    lf_sum = sum(trace["generation_total"] for trace in by_turn.values())
    print(f"native sum={native_sum} langfuse sum={lf_sum} MATCH={native_sum == lf_sum}")


if __name__ == "__main__":
    main()
