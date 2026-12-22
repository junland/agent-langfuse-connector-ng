import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { spawnSync } from "node:child_process";
import test from "node:test";
import type { SessionEntry } from "@earendil-works/pi-coding-agent";
import { completedTurns, turnSpans } from "./index.ts";

const fixture = "spec/fixtures/pi-session.jsonl";
const records = readFileSync(fixture, "utf8").trim().split("\n").map((line) => JSON.parse(line));
const branch: SessionEntry[] = records.slice(1);

test("native extension and saved exporter produce the same trace and usage", () => {
  const turns = completedTurns(branch);
  assert.equal(turns.length, 1);
  const spans = turnSpans("fixture-session", turns[0]);
  const script = [
    "import json, sys",
    "sys.path.insert(0, 'packages/python')",
    "from pathlib import Path",
    "from agent_langfuse_connector.pi.session import read_session, completed_turns",
    "from agent_langfuse_connector.pi.traces import turn_spans",
    "header, entries = read_session(Path(sys.argv[1]))",
    "number, turn = next(completed_turns(entries))",
    "print(json.dumps(turn_spans(header['id'], number, turn, {'source_type': 'disabled', 'metadata_source': 'disabled'})))",
  ].join("\n");
  const result = spawnSync(process.env.PYTHON || "python3", ["-c", script, fixture], { encoding: "utf8" });
  assert.equal(result.status, 0, result.stderr);
  assert.deepEqual(spans, JSON.parse(result.stdout));
  assert.equal(spans.length, 4);
  assert.ok(!JSON.stringify(spans).includes("private"));
});

test("rejects incomplete native token usage", () => {
  const records = JSON.parse(JSON.stringify(branch));
  delete records[2].message.usage;
  const turns = completedTurns(records);
  assert.throws(() => turnSpans("fixture-session", turns[0]), /missing native assistant token usage/);
});

test("does not export aborted turns and keeps later turn IDs distinct", () => {
  const entries = JSON.parse(JSON.stringify(branch));
  entries.push({
    ...entries[2], id: "aborted", parentId: "user-2",
    message: { ...entries[2].message, content: [], stopReason: "aborted" },
  });
  assert.equal(completedTurns(entries).length, 1);
  entries.push({
    ...entries[0], id: "user-3", parentId: "aborted",
  }, {
    ...entries[4], id: "assistant-3", parentId: "user-3",
  });
  const turns = completedTurns(entries);
  assert.deepEqual(turns.map((turn) => turn.number), [1, 3]);
  assert.notEqual(turnSpans("fixture-session", turns[0])[0].traceId,
    turnSpans("fixture-session", turns[1])[0].traceId);
});
