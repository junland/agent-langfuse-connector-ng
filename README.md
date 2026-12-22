# agent-langfuse-connector

[![CI](https://github.com/kuatroka/agent-langfuse-connector/actions/workflows/ci.yml/badge.svg)](https://github.com/kuatroka/agent-langfuse-connector/actions/workflows/ci.yml)

Local Langfuse connectors for the Devin and Pi agent harnesses.

The repository keeps the host-specific adapters in one place, with shared
semantics documented in `spec/` and enforced by conformance tests and the v2
verifier. `tools/connector.py` installs adapter sources, takes a backup, and
records the installation state.

## Quick start

```sh
python3 tools/connector.py plan
python3 tools/connector.py install --all
python3 tools/connector.py doctor
node src/pi-adapter/index.ts /path/to/saved-session.jsonl --dry-run
python3 tools/connector.py verify --harness pi --session-id <session-id>
```

`install` is idempotent. Use `--dry-run` to preview it, or
`--only devin` or `--only pi` to update one adapter. Backups and the install
state live under `~/.local/share/agent-langfuse-connector/`.
Previously installed adapters for other harnesses are left untouched.

## Adapters

| Agent | Source | Installer target |
| --- | --- | --- |
| Devin | `src/devin-adapter/` | native `langfuse-unified` plugin, or a Stop hook in an existing Devin config if the CLI is unavailable |
| Pi | `src/pi-adapter/` | opt-in extension and saved-session CLI under `~/.local/share/agent-langfuse-connector/pi/index.ts` |

The Pi TypeScript extension is **opt-in** and requires a Pi version supporting
`agent_settled` (tested against the 1.11.0 API). To try it:

```sh
pi -e ~/.local/share/agent-langfuse-connector/pi/index.ts
```

It exports completed turns from the active branch after the agent settles;
existing turns are not automatically backfilled when a session starts or when
switching branches via `/tree`. Transient upload errors are reported and
retried on the next settled event in that session; permanently malformed turns
are skipped without blocking later turns.

Alternatively, run the same installed TypeScript file directly with Node.js 24
on a JSONL file under `~/.pi/agent/sessions/`; omit `--dry-run` to send
completed turns from the latest branch. Do not run both live and manual export
for the same turns concurrently. Both use the same trace and span IDs, and send
metadata, token usage, and tool names, not prompts, responses, or tool I/O.
`--source-metadata` on the CLI includes the saved working directory's
**current** Git state, not its state at session time. Disable any previous Pi
extension to avoid duplicates; the installer does not remove it.

## Documentation

- `spec/VERIFICATION.md` records the live per-adapter totals.
- `spec/CONTRACT.md` defines the trace and metadata contract.
- `spec/history/` archives the original multi-harness plans, audits, and migration records.

## Layout

```text
src/devin-adapter/            native plugin manifest and self-contained Python Stop hook
src/pi-adapter/               TypeScript extension, saved-session CLI, and conformance tests
spec/                         contract, shared conformance fixtures, verification
spec/history/                 earlier audit and implementation specifications
tools/                        installer, doctor, and v2 session verifier
tests/                        repository, installer, Devin, and verifier checks
```

## Langfuse API

- Writes: OTel `POST /api/public/otel/v1/traces`
- Header: `x-langfuse-ingestion-version: 4`
- Reads: `GET /api/public/v2/observations`
- Scores: supported `score-create` events only, if an adapter needs them

Devin uses the macOS Keychain service `amp-langfuse`. Pi uses existing
`~/.pi/agent/pi-langfuse/config.json` credentials, or `LANGFUSE_PUBLIC_KEY`
and `LANGFUSE_SECRET_KEY` with optional `LANGFUSE_BASE_URL`. Dry runs do
not read credentials or contact Langfuse.

## Checks

```sh
uv sync --locked
npm ci
make check
make install
make doctor
```

Development checks use uv with Python 3.11+ and require Node.js 24. The
installed adapters still use the host's Python and Pi runtimes; uv is not
required to run them. `doctor` checks installed files and registration; it
does not enable the Pi extension or prove live Langfuse ingestion.
