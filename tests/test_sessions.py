import json
import sqlite3
import sys
import unittest
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src" / "devin-adapter"))
sys.path.insert(0, str(ROOT / "src"))

import main as devin_hook
import otlp as devin_otlp
import session as devin_session

from connector import cli as connector_cli
from connector import verify as verifier


class SavedSessionTests(unittest.TestCase):
    def test_verifier_reads_pi_latest_branch_and_incomplete_tail(self) -> None:
        def record(key: str, parent: str | None, role: str, **message: object) -> dict:
            return {
                "type": "message",
                "id": key,
                "parentId": parent,
                "timestamp": "2026-01-01T00:00:00Z",
                "message": {"role": role, **message},
            }

        records = [
            {"type": "session", "id": "example"},
            record("prompt", None, "user", content="private text"),
            record("discarded", "prompt", "assistant", usage={"totalTokens": 150}),
            record(
                "call",
                "prompt",
                "assistant",
                content=[{"type": "toolCall", "id": "a"}],
                usage={"input": 3, "cacheRead": 7},
                stopReason="toolUse",
            ),
            record("tool", "call", "toolResult", toolCallId="a", toolName="read"),
            record("answer", "tool", "assistant", usage={"totalTokens": 21}),
            record("pending", "answer", "user", content="next"),
        ]
        with TemporaryDirectory() as directory:
            path = Path(directory) / "example.jsonl"
            path.write_text("\n".join(map(json.dumps, records)), encoding="utf-8")
            turns = verifier.read_pi_turns(path, "example")
        self.assertEqual(len(turns), 1)
        self.assertEqual(turns[0]["turn"], 1)
        self.assertEqual(turns[0]["total"], 31)
        self.assertEqual(turns[0]["assistants"], 2)

    def test_devin_uses_main_chain_and_deduplicates_without_prompt_id(self) -> None:
        with TemporaryDirectory() as directory:
            base = Path(directory)
            db = base / "sessions.db"
            connection = sqlite3.connect(db)
            connection.executescript("""
                CREATE TABLE sessions (id TEXT, main_chain_id TEXT, model TEXT, agent_mode TEXT);
                CREATE TABLE message_nodes (session_id TEXT, node_id TEXT, parent_node_id TEXT, chat_message TEXT);
                INSERT INTO sessions VALUES ('s', 'answer', 'claude-opus-4-6-high', 'default');
            """)
            for key, parent, message in [
                (
                    "user",
                    None,
                    {"role": "user", "message_id": "msg-1", "content": "hi", "metadata": {"is_user_input": True}},
                ),
                (
                    "discarded",
                    "user",
                    {"role": "assistant", "metadata": {"metrics": {"input_tokens": 50}}},
                ),
                (
                    "answer",
                    "user",
                    {
                        "role": "assistant",
                        "content": "ok",
                        "metadata": {
                            "metrics": {
                                "input_tokens": 2,
                                "output_tokens": 3,
                                "cache_read_tokens": 5,
                                "cache_creation_tokens": 7,
                            }
                        },
                    },
                ),
            ]:
                connection.execute(
                    "INSERT INTO message_nodes VALUES ('s', ?, ?, ?)",
                    (key, parent, json.dumps(message)),
                )
            connection.commit()
            connection.close()

            _, [turn] = devin_session.read_session(db, "s")
            self.assertEqual(len(turn.assistants), 1)
            self.assertEqual(devin_session.usage_details(turn.assistants)["total"], 17)
            self.assertEqual(
                devin_otlp.ns(datetime.fromisoformat("2026-01-01T00:00:02.123+00:00")),
                "1767225602123000000",
            )

            emitted: list[str] = []
            with patch.object(devin_hook, "DB_PATH", db), \
                    patch.object(devin_hook, "DATA_DIR", base), \
                    patch.object(devin_hook, "STATE_PATH", base / "state.json"), \
                    patch.object(devin_hook, "LOG_PATH", base / "devin.log"), \
                    patch.object(devin_hook, "emit_turn", side_effect=lambda **kw: emitted.append(kw["turn_id"]) or "trace-1"):
                devin_hook.main({"session_id": "s"})
                devin_hook.main({"session_id": "s"})
            self.assertEqual(emitted, ["msg-1"])

    def test_verifier_returns_nonzero_on_mismatch(self) -> None:
        fake_rows = [
            {
                "traceId": "t1",
                "traceName": "Devin - Turn 1",
                "sessionId": "s",
                "type": "GENERATION",
                "totalUsage": 99,
                "metadata": {"turn_number": 1},
            }
        ]
        with patch.object(verifier, "parse_devin", return_value=[{"turn": 1, "total": 17, "path": "db", "assistants": 1}]), \
                patch.object(verifier, "devin_credentials", return_value=("pk", "sk", "https://example.com")), \
                patch.object(verifier.LangfuseV2, "observations", return_value=fake_rows):
            rc = connector_cli.main(["verify", "--harness", "devin", "--session-id", "s"])
            self.assertEqual(rc, 1)


if __name__ == "__main__":
    unittest.main()
