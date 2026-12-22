import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import type { ExtensionAPI, SessionEntry } from "@earendil-works/pi-coding-agent";
import langfuseExtension, { completedTurns, readSession, turnSpans } from "./index.ts";

const fixtureText = readFileSync("spec/fixtures/pi-session.jsonl", "utf8");
const { id: sessionId, branch } = readSession(fixtureText);

function attrMap(attributes: { key: string; value: unknown }[]): Record<string, unknown> {
  return Object.fromEntries(attributes.map((item) => [item.key, item.value]));
}

test("builds contract-compliant spans with exact timestamps and no private content", () => {
  const turns = completedTurns(branch);
  assert.equal(turns.length, 1);
  const spans = turnSpans(sessionId, turns[0]);
  assert.equal(spans.length, 4);

  const [root, gen1, tool, gen2] = spans;
  assert.equal(root.name, "Pi - Turn 1");
  assert.equal(tool.parentSpanId, gen1.spanId);
  assert.equal(gen2.parentSpanId, root.spanId);
  assert.equal(gen1.endTimeUnixNano, "1767225602123000000");

  const rootAttrs = attrMap(root.attributes) as Record<string, { stringValue?: string; arrayValue?: { values: { stringValue: string }[] } }>;
  assert.deepEqual(
    rootAttrs["langfuse.trace.tags"].arrayValue?.values.map((v) => v.stringValue),
    ["harness:pi", "model:example-model(high)", "reasoning-effort:high"],
  );
  assert.equal(JSON.parse(rootAttrs["langfuse.trace.metadata.turn_number"].stringValue!), 1);
  assert.equal(JSON.parse(rootAttrs["langfuse.trace.metadata.model_base"].stringValue!), "example-model");

  const totals = spans
    .flatMap((span) => span.attributes)
    .filter((attr) => attr.key === "langfuse.observation.usage_details")
    .map((attr) => JSON.parse((attr.value as { stringValue: string }).stringValue).total);
  assert.deepEqual(totals, [13, 17]);
  assert.ok(!JSON.stringify(spans).includes("private"));
  assert.deepEqual(spans, turnSpans(sessionId, turns[0]));
});

test("readSession walks latest branch and ignores discarded branches", () => {
  const lines = [
    JSON.stringify({ type: "session", id: "branched" }),
    JSON.stringify({ type: "message", id: "u1", parentId: null, timestamp: "2026-01-01T00:00:00Z", message: { role: "user", content: "prompt" } }),
    JSON.stringify({ type: "message", id: "discarded", parentId: "u1", timestamp: "2026-01-01T00:00:01Z", message: { role: "assistant", content: [], usage: { input: 99, output: 1, cacheRead: 0, cacheWrite: 0, totalTokens: 100 }, stopReason: "stop" } }),
    JSON.stringify({ type: "message", id: "kept", parentId: "u1", timestamp: "2026-01-01T00:00:02Z", message: { role: "assistant", content: [], usage: { input: 5, output: 7, cacheRead: 0, cacheWrite: 0, totalTokens: 12 }, stopReason: "stop" } }),
  ].join("\n");
  const parsed = readSession(lines);
  const turns = completedTurns(parsed.branch);
  assert.equal(turns.length, 1);
  assert.equal(turns[0].entries.at(-1)?.entry.id, "kept");
});

test("rejects incomplete native token usage", () => {
  const entries = JSON.parse(JSON.stringify(branch));
  delete entries[2].message.usage;
  const turns = completedTurns(entries);
  assert.throws(() => turnSpans(sessionId, turns[0]), /missing native assistant token usage/);
});

test("does not export aborted turns and keeps later turn IDs distinct", () => {
  const entries = JSON.parse(JSON.stringify(branch));
  entries.push({
    ...entries[2], id: "aborted", parentId: "user-2",
    message: { ...entries[2].message, content: [], stopReason: "aborted" },
  });
  assert.equal(completedTurns(entries).length, 1);
  entries.push(
    { ...entries[0], id: "user-3", parentId: "aborted" },
    { ...entries[4], id: "assistant-3", parentId: "user-3" },
  );
  const turns = completedTurns(entries);
  assert.deepEqual(turns.map((turn) => turn.number), [1, 3]);
  assert.notEqual(turnSpans(sessionId, turns[0])[0].traceId, turnSpans(sessionId, turns[1])[0].traceId);
});

test("extension lifecycle skips startup/tree history, exports regenerations, and isolates turn errors", async () => {
  let activeBranch: SessionEntry[] = JSON.parse(JSON.stringify(branch.slice(0, 5)));
  const handlers: Record<string, (event: unknown, ctx: unknown) => Promise<void>> = {};
  const notices: string[] = [];
  const uploadedTraceIds: string[] = [];
  const uploadedHeaders: Record<string, string>[] = [];

  const originalFetch = globalThis.fetch;
  const prevPub = process.env.LANGFUSE_PUBLIC_KEY;
  const prevSec = process.env.LANGFUSE_SECRET_KEY;
  process.env.LANGFUSE_PUBLIC_KEY = "pk-test";
  process.env.LANGFUSE_SECRET_KEY = "sk-test";
  globalThis.fetch = (async (_input: unknown, init?: RequestInit) => {
    const body = JSON.parse(String(init?.body));
    uploadedTraceIds.push(body.resourceSpans[0].scopeSpans[0].spans[0].traceId);
    uploadedHeaders.push(init?.headers as Record<string, string>);
    return new Response("{}", { status: 200 });
  }) as typeof fetch;

  try {
    langfuseExtension({
      on(event: string, handler: (ev: unknown, cx: unknown) => Promise<void>) {
        handlers[event] = handler;
      },
    } as unknown as ExtensionAPI);

    const ctx = {
      sessionManager: {
        getBranch: () => activeBranch,
        getSessionId: () => "live-session",
      },
      ui: {
        notify: (msg: string) => notices.push(msg),
      },
    };

    await handlers.session_start({}, ctx);
    await handlers.agent_settled({}, ctx);
    assert.equal(uploadedTraceIds.length, 0);

    // Regenerate answer under the same user-1 prompt: must upload with a new trace ID.
    activeBranch = [
      activeBranch[0],
      activeBranch[1],
      { ...activeBranch[4], id: "assistant-regen", parentId: "thinking" } as SessionEntry,
    ];
    await handlers.agent_settled({}, ctx);
    assert.equal(uploadedTraceIds.length, 1);
    assert.equal(uploadedHeaders[0]["x-langfuse-ingestion-version"], "4");

    // Switching via /tree to another branch with pre-existing completed turn must not backfill it.
    const otherTreeBranch: SessionEntry[] = [
      activeBranch[0],
      { ...activeBranch[2], id: "assistant-old-branch", parentId: "user-1" } as SessionEntry,
    ];
    activeBranch = otherTreeBranch;
    await handlers.session_tree({}, ctx);
    await handlers.agent_settled({}, ctx);
    assert.equal(uploadedTraceIds.length, 1);

    // Malformed turn followed by valid turn: notifies once and still uploads the valid turn.
    const badAssistant = JSON.parse(JSON.stringify(activeBranch[1]));
    badAssistant.id = "assistant-bad";
    badAssistant.parentId = "u-bad";
    delete badAssistant.message.usage;
    activeBranch = [
      ...otherTreeBranch,
      { ...activeBranch[0], id: "u-bad", parentId: "assistant-old-branch" } as SessionEntry,
      badAssistant,
      { ...activeBranch[0], id: "u-good", parentId: "assistant-bad" } as SessionEntry,
      { ...otherTreeBranch[1], id: "assistant-good", parentId: "u-good" } as SessionEntry,
    ];
    await handlers.agent_settled({}, ctx);
    assert.equal(uploadedTraceIds.length, 2);
    assert.deepEqual(notices, ["Langfuse export failed: missing native assistant token usage"]);

    // Subsequent settle does not re-notify on the already-skipped bad turn.
    await handlers.agent_settled({}, ctx);
    assert.equal(notices.length, 1);
  } finally {
    globalThis.fetch = originalFetch;
    if (prevPub === undefined) delete process.env.LANGFUSE_PUBLIC_KEY;
    else process.env.LANGFUSE_PUBLIC_KEY = prevPub;
    if (prevSec === undefined) delete process.env.LANGFUSE_SECRET_KEY;
    else process.env.LANGFUSE_SECRET_KEY = prevSec;
  }
});
