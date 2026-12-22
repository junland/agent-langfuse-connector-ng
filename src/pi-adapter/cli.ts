import { readFile } from "node:fs/promises";
import { completedTurns, DISABLED_SOURCE, readSession, sourceMetadata } from "./session.ts";
import { postSpans, turnSpans } from "./traces.ts";

export async function runCli(argv: string[]): Promise<void> {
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
