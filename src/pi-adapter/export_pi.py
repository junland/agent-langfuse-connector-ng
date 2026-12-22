"""Run the saved-session Pi exporter."""

import sys
from pathlib import Path

if not (Path(__file__).resolve().parent / "agent_langfuse_connector").is_dir():
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "packages" / "python"))

from agent_langfuse_connector.pi.cli import main

if __name__ == "__main__":
    main()
