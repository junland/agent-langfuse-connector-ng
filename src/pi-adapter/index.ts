import { realpathSync } from "node:fs";
import { fileURLToPath } from "node:url";
import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";
import { runCli } from "./cli.ts";
import { completedTurns, readSession, sourceMetadata, turnKey } from "./session.ts";
import { postSpans, type Span, turnSpans } from "./traces.ts";

export { completedTurns, readSession, sourceMetadata, turnKey, turnSpans };

const SAFE_ERRORS =
  /^(Pi Langfuse credentials are missing|invalid Pi entry timestamp|missing native assistant token usage|invalid Pi token count|incomplete Pi turn|Langfuse returned HTTP \d{3})$/;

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
      const message = SAFE_ERRORS.test(detail)
        ? detail
        : "could not read configuration or submit trace";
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

function isMainModule(): boolean {
  try {
    return (
      Boolean(process.argv[1]) &&
      realpathSync(process.argv[1]) === realpathSync(fileURLToPath(import.meta.url))
    );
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
