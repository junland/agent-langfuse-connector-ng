import { createHash } from "node:crypto";
import { readFile } from "node:fs/promises";
import { homedir } from "node:os";
import { join } from "node:path";
import type { ExtensionAPI, SessionEntry } from "@earendil-works/pi-coding-agent";

type MessageEntry = Extract<SessionEntry, { type: "message" }>;
type TurnEntry = { entry: MessageEntry; effort: string };
type Turn = { number: number; entries: TurnEntry[] };
type Attribute = { key: string; value: { stringValue: string } | { arrayValue: { values: { stringValue: string }[] } } };
type Span = {
  traceId: string;
  spanId: string;
  parentSpanId?: string;
  name: string;
  kind: number;
  startTimeUnixNano: string;
  endTimeUnixNano: string;
  attributes: Attribute[];
  status: { code: number };
};

const attr = (key: string, value: string): Attribute => ({ key, value: { stringValue: value } });
const jsonAttr = (key: string, value: unknown): Attribute => attr(key, JSON.stringify(value));
const stableId = (seed: string, length: number) => createHash("sha256").update(seed).digest("hex").slice(0, length);

function isUserInput(entry: MessageEntry): boolean {
  const message = entry.message;
  return message.role === "user" && (typeof message.content === "string" ||
    (Array.isArray(message.content) && message.content.some((block) => block.type === "text") &&
      !message.content.some((block) => String(block.type) === "tool_result")));
}

function finished(turn: TurnEntry[]): boolean {
  const message = turn.at(-1)?.entry.message;
  return message?.role === "assistant" &&
    !["toolUse", "aborted", "error"].includes(message.stopReason) &&
    !message.content.some((block) => block.type === "toolCall");
}

export function completedTurns(branch: SessionEntry[]): Turn[] {
  const turns: Turn[] = [];
  let entries: TurnEntry[] = [];
  let number = 0;
  let effort = "unknown";
  for (const entry of branch) {
    if (entry.type === "thinking_level_change") effort = entry.thinkingLevel;
    if (entry.type !== "message") continue;
    if (isUserInput(entry)) {
      if (entries.length && finished(entries)) turns.push({ number, entries });
      number++;
      entries = [];
    } else if (!number || !["assistant", "toolResult"].includes(entry.message.role)) {
      continue;
    }
    entries.push({ entry, effort });
  }
  if (entries.length && finished(entries)) turns.push({ number, entries });
  return turns;
}

function timestamp(value: string): string {
  const milliseconds = Date.parse(value);
  if (!Number.isFinite(milliseconds)) throw new Error("invalid Pi entry timestamp");
  return BigInt(Math.trunc((milliseconds / 1000) * 1_000_000_000)).toString();
}

export function turnSpans(sessionId: string, turn: Turn): Span[] {
  const first = turn.entries[0].entry;
  const last = turn.entries.at(-1);
  if (!last || last.entry.message.role !== "assistant") throw new Error("incomplete Pi turn");
  const trace = stableId(`pi:${sessionId}:${first.id}`, 32);
  const root = stableId(`${trace}:root`, 16);
  const name = `Pi - Turn ${turn.number}`;
  const model = last.entry.message.model || "unknown";
  const label = last.effort === "unknown" ? model : `${model}(${last.effort})`;
  const metadata = {
    harness: "pi", turn_number: turn.number, model: label, model_base: model,
    model_source: model === "unknown" ? "not-exposed" : "pi-message",
    reasoning_effort: last.effort,
    reasoning_effort_source: last.effort === "unknown" ? "not-exposed" : "pi-session",
    source_type: "disabled", metadata_source: "disabled",
  };
  const context: Attribute[] = [
    attr("langfuse.trace.name", name),
    attr("langfuse.session.id", sessionId),
    { key: "langfuse.trace.tags", value: { arrayValue: { values:
      ["harness:pi", `model:${label}`, `reasoning-effort:${last.effort}`].map((stringValue) => ({ stringValue })) } } },
    ...Object.entries(metadata).map(([key, value]) => jsonAttr(`langfuse.trace.metadata.${key}`, value)),
  ];
  const span = (id: string, title: string, type: string, start: string, end: string,
    attributes: Attribute[], parent?: string, error = false): Span => ({
    traceId: trace, spanId: id, name: title, kind: 1, ...(parent ? { parentSpanId: parent } : {}),
    startTimeUnixNano: timestamp(start), endTimeUnixNano: timestamp(end),
    attributes: [...context, attr("langfuse.observation.type", type), ...attributes],
    status: { code: error ? 2 : 1 },
  });
  const spans = [span(root, name, "agent", first.timestamp, last.entry.timestamp, [])];
  const calls = new Map<string, { when: string; parent: string }>();
  let previous = first.timestamp;
  for (const { entry, effort } of turn.entries.slice(1)) {
    const message = entry.message;
    if (message.role === "assistant") {
      const usage = message.usage;
      if (!usage) throw new Error("missing native assistant token usage");
      const details = {
        input: usage.input, output: usage.output, cache_read_input_tokens: usage.cacheRead,
        cache_creation_input_tokens: usage.cacheWrite, total: usage.totalTokens,
      };
      if (Object.values(details).some((value) => !Number.isSafeInteger(value) || value < 0)) {
        throw new Error("invalid Pi token count");
      }
      const id = stableId(`${trace}:generation:${entry.id}`, 16);
      spans.push(span(id, "Pi Generation", "generation", previous, entry.timestamp, [
        attr("langfuse.observation.model.name", message.model || "unknown"),
        attr("langfuse.observation.metadata.reasoning_effort", effort),
        attr("langfuse.observation.metadata.reasoning_effort_source", effort === "unknown" ? "not-exposed" : "pi-session"),
        jsonAttr("langfuse.observation.usage_details", details),
      ], root));
      for (const block of message.content) {
        if (block.type === "toolCall") calls.set(block.id, { when: entry.timestamp, parent: id });
      }
    } else if (message.role === "toolResult") {
      const call = calls.get(message.toolCallId);
      spans.push(span(stableId(`${trace}:tool:${entry.id}`, 16), message.toolName || "Pi Tool",
        "tool", call?.when || entry.timestamp, entry.timestamp, [], call?.parent || root, message.isError));
    }
    previous = entry.timestamp;
  }
  return spans;
}

async function credentials(): Promise<{ publicKey: string; secretKey: string; host: string }> {
  let config: { publicKey?: string; secretKey?: string; host?: string } = {};
  try {
    config = JSON.parse(await readFile(join(homedir(), ".pi/agent/pi-langfuse/config.json"), "utf8"));
  } catch (error) {
    if (!(error instanceof Error && "code" in error && error.code === "ENOENT")) throw error;
  }
  const configured = config.publicKey && config.secretKey;
  const publicKey = configured ? config.publicKey : process.env.LANGFUSE_PUBLIC_KEY;
  const secretKey = configured ? config.secretKey : process.env.LANGFUSE_SECRET_KEY;
  const host = configured ? config.host : (process.env.LANGFUSE_BASE_URL || process.env.LANGFUSE_HOST);
  if (!publicKey || !secretKey) throw new Error("Pi Langfuse credentials are missing");
  return { publicKey, secretKey, host: (host || "https://cloud.langfuse.com").replace(/\/+$/, "") };
}

async function postSpans(spans: Span[]): Promise<void> {
  const { publicKey, secretKey, host } = await credentials();
  const response = await fetch(`${host}/api/public/otel/v1/traces`, {
    method: "POST",
    headers: {
      Authorization: `Basic ${Buffer.from(`${publicKey}:${secretKey}`).toString("base64")}`,
      "Content-Type": "application/json",
      "x-langfuse-ingestion-version": "4",
    },
    body: JSON.stringify({ resourceSpans: [{
      resource: { attributes: [attr("service.name", "pi-langfuse-hook")] },
      scopeSpans: [{ scope: { name: "agent-langfuse-hooks", version: "1.0.0" }, spans }],
    }] }),
    signal: AbortSignal.timeout(20_000),
  });
  if (!response.ok) throw new Error(`Langfuse returned HTTP ${response.status}`);
}

export default function langfuseExtension(pi: ExtensionAPI): void {
  let exported = new Set<string>();
  pi.on("session_start", async (_event, ctx) => {
    exported = new Set(completedTurns(ctx.sessionManager.getBranch()).map((turn) => turn.entries[0].entry.id));
  });
  pi.on("agent_settled", async (_event, ctx) => {
    try {
      for (const turn of completedTurns(ctx.sessionManager.getBranch())) {
        const id = turn.entries[0].entry.id;
        if (exported.has(id)) continue;
        await postSpans(turnSpans(ctx.sessionManager.getSessionId(), turn));
        exported.add(id);
      }
    } catch (error) {
      const detail = error instanceof Error ? error.message : "";
      const message = /^(Pi Langfuse credentials are missing|invalid Pi entry timestamp|missing native assistant token usage|invalid Pi token count|incomplete Pi turn|Langfuse returned HTTP \d{3})$/.test(detail)
        ? detail : "could not read configuration or submit trace";
      ctx.ui.notify(`Langfuse export failed: ${message}`, "error");
      console.error(`Langfuse export failed: ${message}`);
    }
  });
}
