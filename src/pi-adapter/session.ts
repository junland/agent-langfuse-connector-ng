import { execFileSync } from "node:child_process";
import { statSync } from "node:fs";
import { isAbsolute } from "node:path";
import type { SessionEntry } from "@earendil-works/pi-coding-agent";

export type MessageEntry = Extract<SessionEntry, { type: "message" }>;
export type TurnEntry = { entry: MessageEntry; effort: string };
export type Turn = { number: number; entries: TurnEntry[] };

export const DISABLED_SOURCE: Record<string, string> = {
  source_type: "disabled",
  metadata_source: "disabled",
};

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
  return (
    message.role === "user" &&
    (typeof message.content === "string" ||
      (Array.isArray(message.content) &&
        message.content.some((block) => block.type === "text") &&
        !message.content.some((block) => String(block.type) === "tool_result")))
  );
}

function finished(turn: TurnEntry[]): boolean {
  const message = turn.at(-1)?.entry.message;
  return (
    message?.role === "assistant" &&
    !["toolUse", "aborted", "error"].includes(message.stopReason) &&
    !message.content.some((block) => block.type === "toolCall")
  );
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

export function sourceMetadata(cwd?: string): Record<string, string> {
  if (!cwd || !isAbsolute(cwd)) return { source_type: "unavailable", metadata_source: "unavailable" };
  try {
    if (!statSync(cwd).isDirectory()) return { source_type: "unavailable", metadata_source: "unavailable" };
  } catch {
    return { source_type: "unavailable", metadata_source: "unavailable" };
  }
  const git = (...args: string[]) => {
    try {
      return {
        ok: true,
        status: 0,
        stdout: execFileSync("git", args, {
          cwd,
          encoding: "utf8",
          timeout: 2_000,
          stdio: ["ignore", "pipe", "ignore"],
        }),
      };
    } catch (error) {
      const status =
        error && typeof error === "object" && "status" in error && typeof error.status === "number"
          ? error.status
          : -1;
      return { ok: false, status, stdout: "" };
    }
  };
  const inside = git("rev-parse", "--is-inside-work-tree");
  if (!inside.ok || inside.stdout.trim() !== "true") {
    return { source_type: "non-git", metadata_source: "non-git" };
  }
  const head = git("rev-parse", "--verify", "HEAD");
  const ref = git("symbolic-ref", "--quiet", "--short", "HEAD");
  const changes = git("status", "--porcelain=v1", "--untracked-files=normal");
  const revision = head.stdout.trim();
  if (
    head.ok &&
    changes.ok &&
    (ref.status === 0 || ref.status === 1) &&
    /^(?:[0-9a-f]{40}|[0-9a-f]{64})$/.test(revision)
  ) {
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
