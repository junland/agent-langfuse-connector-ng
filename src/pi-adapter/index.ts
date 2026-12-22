import { execFileSync } from "node:child_process";
import { createHash } from "node:crypto";
import { realpathSync, statSync } from "node:fs";
import { readFile } from "node:fs/promises";
import { homedir } from "node:os";
import { isAbsolute, join } from "node:path";
import { fileURLToPath } from "node:url";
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

const DISABLED_SOURCE = { source_type: "disabled", metadata_source: "disabled" };
const SAFE_ERRORS = /^(Pi Langfuse credentials are missing|invalid Pi entry timestamp|missing native assistant token usage|invalid Pi token count|incomplete Pi turn|Langfuse returned HTTP \d{3})$/;

const attr = (key: string, value: string): Attribute => ({ key, value: { stringValue: value } });
const jsonAttr = (key: string, value: unknown): Attribute => attr(key, JSON.stringify(value));
const stableId = (seed: string, length: number) => createHash("sha256").update(seed).digest("hex").slice(0, length);

export function turnKey(turn: Turn): string {
  const first = turn.entries[0]?.entry;
  const last = turn.entries.at(-1)?.entry;
  if (!first || !last) throw new Error("incomplete Pi turn");
  return `${first.id}:${last.id}`;
}

export function readSession(text: string): { id: string; cwd?: string; branch: SessionEntry[] } {
  const records = text.split("\n").flatMap((line, idx) => {
    if (!line.trim()) return [];
    let parsed: unknown;
    try {
      parsed = JSON.parse(line);
    } catch {
      throw new Error(`invalid JSON at line ${idx + 1}`);
    }
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
      throw new TypeError(`expected a Pi record at line ${idx + 1}`);
    }
    return [parsed as Record<string, unknown>];
  });
  const [header, ...rawEntries] = records;
  if (!header || header.type !== "session" || typeof header.id !== "string" || !header.id) {
    throw new Error("missing Pi session header or session ID");
  }
  let entries = rawEntries as unknown as SessionEntry[];
  if (entries.some((entry) => "parentId" in entry)) {
    const nodes = new Map(entries.map((entry) => [entry.id, entry]));
    if (nodes.size !== entries.length) throw new Error("duplicate Pi entry ID");
    const branch: SessionEntry[] = [];
    let current: SessionEntry | undefined = entries.at(-1);
    while (current) {
      branch.push(current);
      nodes.delete(current.id);
      const parentId: string | null = current.parentId;
      if (parentId !== null && !nodes.has(parentId)) throw new Error("broken Pi session parent chain");
      current = parentId === null ? undefined : nodes.get(parentId);
    }
    entries = branch.reverse();
  }
  return { id: header.id, cwd: typeof header.cwd === "string" ? header.cwd : undefined, branch: entries };
}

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
  return (BigInt(milliseconds) * 1_000_000n).toString();
}

export function sourceMetadata(cwd?: string): Record<string, string> {
  if (!cwd || !isAbsolute(cwd)) return { source_type: "unavailable", metadata_source: "unavailable" };
  try {
    if (!statSync(cwd).isDirectory()) return { source_type: "unavailable", metadata_source: "unavailable" };
  } catch {
    return { source_type: "unavailable", metadata_source: "unavailable" };
  }
  const git = (...args: string[]) => {
    try {
      return { ok: true, status: 0, stdout: execFileSync("git", args, { cwd, encoding: "utf8", timeout: 2_000, stdio: ["ignore", "pipe", "ignore"] }) };
    } catch (error) {
      const status = error && typeof error === "object" && "status" in error && typeof error.status === "number" ? error.status : -1;
      return { ok: false, status, stdout: "" };
    }
  };
  const inside = git("rev-parse", "--is-inside-work-tree");
  if (!inside.ok || inside.stdout.trim() !== "true") return { source_type: "non-git", metadata_source: "non-git" };
  const head = git("rev-parse", "--verify", "HEAD");
  const ref = git("symbolic-ref", "--quiet", "--short", "HEAD");
  const changes = git("status", "--porcelain=v1", "--untracked-files=normal");
  const revision = head.stdout.trim();
  if (head.ok && changes.ok && (ref.status === 0 || ref.status === 1) && /^(?:[0-9a-f]{40}|[0-9a-f]{64})$/.test(revision)) {
    return {
      source_type: "git-repo",
      metadata_source: "git-detection",
      "vcs.ref.head.revision": revision,
      git_detached: String(!ref.ok),
      git_dirty: String(Boolean(changes.stdout)),
    };
  }
  return { source_type: "unavailable", metadata_source: "unavailable" };
}

export function turnSpans(sessionId: string, turn: Turn, source: Record<string, string> = DISABLED_SOURCE): Span[] {
  const first = turn.entries[0]?.entry;
  const last = turn.entries.at(-1);
  if (!first || !last || last.entry.message.role !== "assistant") throw new Error("incomplete Pi turn");
  const trace = stableId(`pi:${sessionId}:${turnKey(turn)}`, 32);
  const root = stableId(`${trace}:root`, 16);
  const name = `Pi - Turn ${turn.number}`;
  const model = last.entry.message.model || "unknown";
  const label = last.effort === "unknown" ? model : `${model}(${last.effort})`;
  const metadata = {
    harness: "pi", turn_number: turn.number, model: label, model_base: model,
    model_source: model === "unknown" ? "not-exposed" : "pi-message",
    reasoning_effort: last.effort,
    reasoning_effort_source: last.effort === "unknown" ? "not-exposed" : "pi-session",
    ...source,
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
        input: usage.input ?? 0, output: usage.output ?? 0, cache_read_input_tokens: usage.cacheRead ?? 0,
        cache_creation_input_tokens: usage.cacheWrite ?? 0,
        total: usage.totalTokens ?? ((usage.input ?? 0) + (usage.output ?? 0) + (usage.cacheRead ?? 0) + (usage.cacheWrite ?? 0)),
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
    exported = new Set(completedTurns(ctx.sessionManager.getBranch()).map(turnKey));
  });
  pi.on("session_tree", async (_event, ctx) => {
    for (const turn of completedTurns(ctx.sessionManager.getBranch())) {
      exported.add(turnKey(turn));
    }
  });
  pi.on("agent_settled", async (_event, ctx) => {
    const sessionId = ctx.sessionManager.getSessionId();
    let reported = false;
    const report = (error: unknown) => {
      const detail = error instanceof Error ? error.message : "";
      const message = SAFE_ERRORS.test(detail) ? detail : "could not read configuration or submit trace";
      console.error(`Langfuse export failed: ${message}`);
      if (!reported) {
        ctx.ui.notify(`Langfuse export failed: ${message}`, "error");
        reported = true;
      }
    };
    for (const turn of completedTurns(ctx.sessionManager.getBranch())) {
      const key = turnKey(turn);
      if (exported.has(key)) continue;
      let spans: Span[];
      try {
        spans = turnSpans(sessionId, turn);
      } catch (error) {
        exported.add(key);
        report(error);
        continue;
      }
      try {
        await postSpans(spans);
        exported.add(key);
      } catch (error) {
        report(error);
      }
    }
  });
}

async function runCli(argv: string[]): Promise<void> {
  if (argv.includes("-h") || argv.includes("--help") || argv.length === 0) {
    console.log("usage: node index.ts <session.jsonl> [--dry-run] [--source-metadata]");
    process.exit(argv.length === 0 ? 1 : 0);
  }
  const dryRun = argv.includes("--dry-run");
  const includeSource = argv.includes("--source-metadata");
  const files = argv.filter((arg) => !arg.startsWith("-"));
  if (files.length !== 1) throw new Error("expected exactly one Pi session JSONL file");
  const session = readSession(await readFile(files[0], "utf8"));
  const source = includeSource ? sourceMetadata(session.cwd) : DISABLED_SOURCE;
  const batches = completedTurns(session.branch).map((turn) => turnSpans(session.id, turn, source));
  if (batches.length && !dryRun) {
    for (const spans of batches) await postSpans(spans);
  }
  console.log(`${dryRun ? "Validated" : "Exported"} ${batches.length} completed Pi turn(s)`);
}

function isMainModule(): boolean {
  try {
    return Boolean(process.argv[1]) && realpathSync(process.argv[1]) === realpathSync(fileURLToPath(import.meta.url));
  } catch {
    return false;
  }
}

if (isMainModule()) {
  runCli(process.argv.slice(2)).catch((error) => {
    const message = error instanceof Error ? error.message : String(error);
    console.error(`Pi export failed: ${message}`);
    process.exit(1);
  });
}
