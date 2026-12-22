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
| Pi | `packages/typescript/pi` | `~/.pi/agent/npm/node_modules/pi-langfuse` |

## Documentation

- `spec/VERIFICATION.md` records the live per-adapter totals.
- `spec/CONTRACT.md` defines the trace and metadata contract.
- `spec/history/` archives the original multi-harness plans, audits, and migration records.

## Layout

```text
spec/                         current contract and verification records
spec/history/                 earlier audit and implementation specifications
packages/python/              Devin hook and shared Python primitives
packages/typescript/pi/       Pi extension
tools/                        installer, v2 read client, session verifier
tests/                        repository and adapter conformance checks
```

## Langfuse API

- Writes: OTel `POST /api/public/otel/v1/traces`
- Header: `x-langfuse-ingestion-version: 4`
- Reads: `GET /api/public/v2/observations`
- Scores: supported `score-create` events only, if an adapter needs them

Credentials remain in the macOS Keychain service `amp-langfuse` or the host's
environment. They are not stored in this repository.

## Checks

```sh
make check
make install
make doctor
```

The active integrations are the source of truth for behavior; the connectors
are only considered installed when `doctor` passes against the repository
sources.
