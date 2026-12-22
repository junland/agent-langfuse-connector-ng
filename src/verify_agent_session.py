#!/usr/bin/env python3
"""Compare native agent sessions with Langfuse Observations API v2 totals."""
from __future__ import annotations

import argparse
import base64
import json
import os
import pathlib
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, datetime, timedelta

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src" / "devin-adapter"))

from export_devin import credentials
from export_devin import read_session as read_devin
from export_devin import usage_details as devin_usage

HOME = pathlib.Path.home()
OBSERVATION_FIELDS = "core,basic,usage,trace_context,metadata"
EXPECTED_NAMES = {
    "pi": "Pi - Turn {n}",
    "devin": "Devin - Turn {n}",
}


class LangfuseV2:
    def __init__(self, auth: tuple[str, str, str]) -> None:
        public, secret, self.base = auth
        token = base64.b64encode(f"{public}:{secret}".encode()).decode()
        self.auth = "Basic " + token

    def get(self, path: str, **params: str) -> dict:
        url = self.base + path + ("?" + urllib.parse.urlencode(params) if params else "")
        for attempt in range(8):
            request = urllib.request.Request(url, headers={"Authorization": self.auth})
            try:
                with urllib.request.urlopen(request, timeout=60) as response:
                    return json.loads(response.read().decode())
            except urllib.error.HTTPError as exc:
                if exc.code == 429:
                    time.sleep(5 * (attempt + 1))
                    continue
                detail = exc.read().decode(errors="replace")[:1000]
                raise RuntimeError(f"Langfuse HTTP {exc.code}: {detail}") from exc
        raise RuntimeError("Langfuse rate limited")

    def _query(self, **params: str) -> list[dict]:
        rows: list[dict] = []
        query = {
            "fields": OBSERVATION_FIELDS,
            "expandMetadata": "turn_number",
            "limit": "1000",
            **params,
        }
        while True:
            body = self.get("/api/public/v2/observations", **query)
            rows.extend(body.get("data") or [])
            meta = body.get("meta") or {}
            cursor = meta.get("cursor") or meta.get("nextCursor")
            if not cursor:
                return rows
            query = {**query, "cursor": cursor}
            time.sleep(0.5)

    @staticmethod
    def _time_params(from_time: datetime, to_time: datetime) -> dict[str, str]:
        return {
            "fromStartTime": from_time.astimezone(UTC).isoformat().replace("+00:00", "Z"),
            "toStartTime": to_time.astimezone(UTC).isoformat().replace("+00:00", "Z"),
        }

    def observations(
        self,
        *,
        session_id: str,
        from_time: datetime,
        to_time: datetime,
    ) -> list[dict]:
        time_params = self._time_params(from_time, to_time)
        session_rows = self._query(sessionId=session_id, **time_params)
        trace_ids: list[str] = []
        for row in session_rows:
            trace_id = row.get("traceId")
            if trace_id and trace_id not in trace_ids:
                trace_ids.append(trace_id)
        if not trace_ids:
            return session_rows
        rows: list[dict] = []
        for trace_id in trace_ids:
            rows.extend(self._query(traceId=trace_id, **time_params))
        return rows


def group_traces(rows: list[dict]) -> list[dict]:
    grouped: dict[str, dict] = {}
    for row in rows:
        trace_id = row.get("traceId")
        if not trace_id:
            continue
        entry = grouped.setdefault(
            trace_id,
            {
                "id": trace_id,
                "name": None,
                "session_id": row.get("sessionId"),
                "tags": row.get("tags") or [],
                "turn_number": None,
                "start_time": row.get("startTime"),
                "generation_total": 0,
                "all_total": 0,
                "tools": 0,
                "generations": 0,
                "observations": 0,
            },
        )
        entry["observations"] += 1
        entry["name"] = row.get("traceName") or entry["name"]
        if row.get("startTime") and (
            not entry["start_time"] or row["startTime"] < entry["start_time"]
        ):
            entry["start_time"] = row["startTime"]
        if row.get("sessionId"):
            entry["session_id"] = row["sessionId"]
        if row.get("tags"):
            entry["tags"] = row["tags"]
        metadata = row.get("metadata") or {}
        if metadata.get("turn_number") is not None:
            try:
                entry["turn_number"] = int(metadata["turn_number"])
            except (TypeError, ValueError):
                entry["turn_number"] = metadata["turn_number"]
        total = int(row.get("totalUsage") or 0)
        entry["all_total"] += total
        if row.get("type") == "GENERATION":
            entry["generation_total"] += total
            entry["generations"] += 1
        if row.get("type") == "TOOL":
            entry["tools"] += 1
    return sorted(grouped.values(), key=lambda item: item.get("start_time") or "")


def default_window(days: int = 365) -> tuple[datetime, datetime]:
    now = datetime.now(UTC)
    return now - timedelta(days=days), now + timedelta(days=1)


def pi_credentials() -> tuple[str, str, str]:
    path = HOME / ".pi/agent/pi-langfuse/config.json"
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


def read_pi_turns(path: pathlib.Path, expected_session_id: str | None = None) -> list[dict]:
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
    root = HOME / ".pi/agent/sessions"
    matches = sorted(root.rglob(f"*{session_id}*.jsonl"))
    if not matches:
        raise SystemExit(f"native session not found under {root}")
    return read_pi_turns(matches[-1], session_id)


def parse_devin(session_id: str) -> list[dict]:
    db = HOME / ".local/share/devin/cli/sessions.db"
    _, turns = read_devin(db, session_id)
    return [{"turn": n, "total": devin_usage(turn.assistants)["total"], "path": str(db),
             "assistants": len(turn.assistants)} for n, turn in enumerate(turns, 1)]


def parse_time(value: str | None) -> datetime | None:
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
        print(f"turn {item['turn']}: name={trace['name']!r} expected={expected!r} "
              f"name_ok={name_ok} token_ok={token_ok} "
              f"native={item['total']} langfuse={trace['generation_total']} tools={trace['tools']}")
    native_sum = sum(item["total"] for item in native)
    lf_sum = sum(trace["generation_total"] for trace in by_turn.values())
    match = native_sum == lf_sum
    ok = ok and match
    print(f"native sum={native_sum} langfuse sum={lf_sum} MATCH={match}")
    if not ok:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
