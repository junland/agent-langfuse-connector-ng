# End-to-End Verification

Date: 2026-10-21
Repository: `/Users/yo_macbook/Documents/dev/agent-langfuse-connector`

These historical results predate Pi's migration from a live extension to a
Python saved-session exporter. All Langfuse totals below were read through
`tools/verify_agent_session.py` and the v2 observations API.

| Adapter | Session | Native turn totals | Langfuse v2 total | Traces | Tools |
| --- | --- | ---: | ---: | ---: | --- |
| Devin | `glory-taurus` | 31,609 / 31,993 | 63,602 | 2 | 0 (hook has no tool export) |
| Pi | `01a15b51-0000-7000-8000-000000000001` | 10,688 / 10,826 | 21,514 | 2 | 1 per turn |

## Connector checks

```text
python3 tools/connector.py doctor
PASS devin plugin registered
PASS devin manifest
PASS pi package
PASS no legacy trace, session, or v1 observation endpoints in packages
PASS v4 ingestion headers present
0 failure(s)
```

Today `make check` compiles Python sources and runs the offline test suite.

## Notes

- Devin was previously installed as a broken plugin symlink pointing at the
  old repository path. The connector now installs the native Devin plugin from
  the new repository and removes the fallback Stop hook from
  `~/.config/devin/config.json`.
