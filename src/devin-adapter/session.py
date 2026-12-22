"""Read user turns and native token usage from a Devin SQLite session."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass
class Turn:
    start_index: int
    user: dict[str, Any]
    assistants: list[dict[str, Any]] = field(default_factory=list)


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
