"""Read user turns from the active chain of a Devin SQLite session."""

import json
import sqlite3
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class Turn:
    start_index: int
    user: dict
    assistants: list[dict] = field(default_factory=list)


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
        index = 0
        for row in rows:
            try:
                message = json.loads(row["chat_message"])
            except (TypeError, json.JSONDecodeError):
                continue
            role = message.get("role")
            if role == "user" and (message.get("metadata") or {}).get("is_user_input") is True:
                turns.append(Turn(index, message))
            elif role == "assistant" and turns:
                turns[-1].assistants.append(message)
            index += 1
    return session, turns


def usage_details(assistants: list[dict]) -> dict[str, int]:
    # Sum metrics across every assistant message in this turn (a turn may span
    # several model calls). Missing/None metric values count as 0.
    def _metric(message: dict, key: str) -> int:
        metadata = message.get("metadata", {})
        if not isinstance(metadata, dict):
            return 0
        metrics = metadata.get("metrics", {})
        if not isinstance(metrics, dict):
            return 0
        value = metrics.get(key)
        try:
            return int(value) if value is not None else 0
        except (TypeError, ValueError):
            return 0

    input_tokens = sum(_metric(message, "input_tokens") for message in assistants)
    output_tokens = sum(_metric(message, "output_tokens") for message in assistants)
    cache_read = sum(_metric(message, "cache_read_tokens") for message in assistants)
    cache_creation = sum(_metric(message, "cache_creation_tokens") for message in assistants)
    return {
        "input": input_tokens,
        "output": output_tokens,
        "total": input_tokens + output_tokens + cache_read + cache_creation,
        **({"cache_read_input_tokens": cache_read} if cache_read else {}),
        **({"cache_creation_input_tokens": cache_creation} if cache_creation else {}),
    }
