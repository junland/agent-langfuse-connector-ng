"""Executable package entry point (`python3 src/connector <command>`)."""

from __future__ import annotations

import sys
from pathlib import Path

SRC_ROOT = Path(__file__).resolve().parents[1]
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from connector.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
