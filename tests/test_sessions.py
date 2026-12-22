import json
import sqlite3
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "packages/python"))

from agent_langfuse_connector.devin import session as devin
from agent_langfuse_connector.pi import session as pi
from agent_langfuse_connector.pi.traces import turn_spans


class SavedSessionTests(unittest.TestCase):
    def test_pi_latest_branch_tool_turn_and_incomplete_tail(self):
        def record(key, parent, role, **message):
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
            ),
            record("tool", "call", "toolResult", toolCallId="a", toolName="read"),
            record("answer", "tool", "assistant", usage={"totalTokens": 21}),
            record("pending", "answer", "user", content="next"),
        ]
        with TemporaryDirectory() as directory:
            path = Path(directory) / "example.jsonl"
            path.write_text("\n".join(map(json.dumps, records)))
            header, entries = pi.read_session(path)
        [(number, turn)] = pi.completed_turns(entries)
        spans = turn_spans(header["id"], number, turn, {})
        root, first, tool, last = spans
        self.assertEqual(root["name"], "Pi - Turn 1")
        self.assertEqual(tool["parentSpanId"], first["spanId"])
        self.assertEqual(last["parentSpanId"], root["spanId"])
        totals = [
            json.loads(attr["value"]["stringValue"])["total"]
            for span in spans
            for attr in span["attributes"]
            if attr["key"] == "langfuse.observation.usage_details"
        ]
        self.assertEqual(totals, [10, 21])
        self.assertNotIn("private text", json.dumps(spans))
        self.assertEqual(spans, turn_spans(header["id"], number, turn, {}))

    def test_devin_uses_main_chain_and_includes_cached_tokens_once(self):
        with TemporaryDirectory() as directory:
            db = Path(directory) / "sessions.db"
            connection = sqlite3.connect(db)
            connection.executescript("""
                CREATE TABLE sessions (id TEXT, main_chain_id TEXT);
                CREATE TABLE message_nodes (session_id TEXT, node_id TEXT, parent_node_id TEXT, chat_message TEXT);
                INSERT INTO sessions VALUES ('s', 'answer');
            """)
            for key, parent, message in [
                ("user", None, {"role": "user", "metadata": {"is_user_input": True}}),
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
            _, [turn] = devin.read_session(db, "s")
        self.assertEqual(len(turn.assistants), 1)
        self.assertEqual(devin.usage_details(turn.assistants)["total"], 17)
