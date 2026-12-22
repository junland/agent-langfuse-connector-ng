# agent-langfuse-connector

[![CI](https://github.com/kuatroka/agent-langfuse-connector/actions/workflows/ci.yml/badge.svg)](https://github.com/kuatroka/agent-langfuse-connector/actions/workflows/ci.yml)

Local Langfuse connectors for the Devin and Pi agent harnesses.

The repository keeps the host-specific adapters in one place, with shared
semantics documented in `spec/` and enforced by the v2 verifier and static
checks. `tools/connector.py` installs the sources into each host's active
location, takes a backup, and records the installation state.

## Quick start

```sh
python3 tools/connector.py plan
python3 tools/connector.py install --all
python3 tools/connector.py doctor
python3 packages/python/export_pi.py /path/to/saved-session.jsonl --dry-run
python3 tools/connector.py verify --harness pi --session-id <session-id>
```

`install` is idempotent. Use `--dry-run` to preview it, or
`--only devin` or `--only pi` to update one adapter. Backups and the install
state live under `~/.local/share/agent-langfuse-connector/`.
Previously installed adapters for other harnesses are left untouched.

## Adapters

| Agent | Source | Installer target |
| --- | --- | --- |
| Devin | `packages/python/hooks/devin` | native `langfuse-unified` plugin, or a Stop hook in an existing Devin config if the CLI is unavailable |
| Pi | `packages/python/export_pi.py` | `~/.local/share/agent-langfuse-connector/pi/export_pi.py` |

Pi export is explicit, not a live extension. Run the exporter on a JSONL file
under `~/.pi/agent/sessions/`; omit `--dry-run` to send completed turns from
the latest branch. Re-exporting uses the same trace and span IDs. It sends
metadata, token usage, and tool names, not prompts, responses, or tool I/O.
`--source-metadata` includes the saved working directory's **current** Git
state, not its state at session time. Live-only events and slash commands are
not available. Disable the previous Pi extension before exporting to avoid
duplicate traces; the installer does not remove it.

## Documentation

- `spec/VERIFICATION.md` records the live per-adapter totals.
- `spec/CONTRACT.md` defines the trace and metadata contract.
- `spec/history/` archives the original multi-harness plans, audits, and migration records.

## Layout

```text
spec/                         current contract and verification records
spec/history/                 earlier audit and implementation specifications
packages/python/hooks/devin/  native plugin manifest, Stop hook, and state handling
packages/python/export_pi.py  standalone Pi exporter entry point
packages/python/agent_langfuse_connector/
  devin/                      SQLite main-chain reader, native usage, and trace builder
  pi/                         JSONL branch reader, usage, Git metadata, traces, and CLI
  credentials.py              per-harness credential lookup
  otlp.py                     shared span encoding and v4 transport
  observations.py             v2 read client and trace summaries
tools/                        installer, doctor, and session verifier
tests/                        repository and adapter conformance checks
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
make check
make install
make doctor
```

The active integrations are the source of truth for behavior; the connectors
are only considered installed when `doctor` passes against the repository
sources.
