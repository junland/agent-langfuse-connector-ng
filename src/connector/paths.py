"""Shared repository and host target paths for the connector CLI."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

HOME = Path.home()
ROOT = Path(__file__).resolve().parents[2]
STATE_ROOT = HOME / ".local" / "share" / "agent-langfuse-connector"
BACKUP_ROOT = STATE_ROOT / "backups"
STATE_PATH = STATE_ROOT / "install-state.json"
RUN_ID = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")

DEVIN_SCRIPT = "main.py"
DEVIN_SOURCE = ROOT / "src" / "devin-adapter"
PI_SOURCE = ROOT / "src" / "pi-adapter"
PI_TARGET = STATE_ROOT / "pi"

EXCLUDED_PARTS = {".git", "node_modules", "__pycache__", ".DS_Store", ".venv"}
