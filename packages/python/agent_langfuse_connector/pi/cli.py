"""Export completed turns from the latest branch of a saved Pi JSONL session."""

import argparse
from pathlib import Path

from ..credentials import pi_credentials
from ..otlp import post_spans
from .session import completed_turns, read_session
from .source import source_metadata
from .traces import turn_spans


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("session", type=Path, help="Pi session JSONL file")
    parser.add_argument("--dry-run", action="store_true", help="validate without uploading")
    parser.add_argument(
        "--source-metadata", action="store_true", help="include current Git state of the saved cwd"
    )
    args = parser.parse_args()
    try:
        header, entries = read_session(args.session)
        source = (
            source_metadata(header.get("cwd"))
            if args.source_metadata
            else {
                "source_type": "disabled",
                "metadata_source": "disabled",
            }
        )
        batches = [
            turn_spans(header["id"], n, turn, source) for n, turn in completed_turns(entries)
        ]
        if batches and not args.dry_run:
            auth = pi_credentials()
            for spans in batches:
                post_spans("pi", spans, auth)
        action = "Validated" if args.dry_run else "Exported"
        print(f"{action} {len(batches)} completed Pi turn(s)")
    except (OSError, KeyError, TypeError, ValueError, RuntimeError) as exc:
        parser.exit(1, f"Pi export failed: {exc}\n")
