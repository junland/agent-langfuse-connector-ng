#!/usr/bin/env python3
"""Compare native agent sessions with Langfuse Observations API v2 totals."""
from __future__ import annotations

import argparse
import pathlib
import sys
from datetime import datetime

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "packages/python"))

from agent_langfuse_connector.credentials import credentials, pi_credentials
from agent_langfuse_connector.devin.session import read_session as read_devin
from agent_langfuse_connector.devin.session import usage_details as devin_usage
from agent_langfuse_connector.observations import LangfuseV2, default_window, group_traces
from agent_langfuse_connector.pi.session import completed_turns, read_session, usage_details

HOME = pathlib.Path.home()
EXPECTED_NAMES = {
    "pi": "Pi - Turn {n}",
    "devin": "Devin - Turn {n}",
}


def parse_pi(session_id: str) -> list[dict]:
    root = HOME / ".pi/agent/sessions"
    matches = sorted(root.rglob(f"*{session_id}*.jsonl"))
    if not matches:
        raise SystemExit(f"native session not found under {root}")
    path = matches[-1]
    header, entries = read_session(path)
    if header["id"] != session_id:
        raise SystemExit("Pi session ID does not match the saved session header")
    turns = []
    for number, turn in completed_turns(entries):
        totals = [usage_details(msg)["total"] for _, _, msg, _ in turn if msg["role"] == "assistant"]
        turns.append({"turn": number, "total": sum(totals), "path": str(path), "assistants": len(totals)})
    return turns


def parse_devin(session_id: str) -> list[dict]:
    db = HOME / ".local/share/devin/cli/sessions.db"
    _, turns = read_devin(db, session_id)
    return [{"turn": n, "total": devin_usage(turn.assistants)["total"], "path": str(db),
             "assistants": len(turn.assistants)} for n, turn in enumerate(turns, 1)]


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
    client = LangfuseV2(pi_credentials() if args.harness == "pi" else credentials())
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
