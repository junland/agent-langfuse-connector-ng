from __future__ import annotations

import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import connector


class ConnectorSourceTests(unittest.TestCase):
    def test_required_sources_exist(self) -> None:
        required = [
            connector.DEVIN_SOURCE / "export_devin.py",
            connector.LIBRARY / "otlp.py",
            connector.PI_SOURCE,
        ]
        for path in required:
            self.assertTrue(path.is_file(), f"missing source: {path}")

    def test_no_legacy_trace_or_session_reads(self) -> None:
        markers = (
            "/api/public/traces",
            "/api/public/sessions",
            "/api/public/observations",
        )
        hits: list[str] = []
        for directory in ("packages", "adapters"):
            for path in (ROOT / directory).rglob("*"):
                if not path.is_file() or path.suffix not in {".py", ".ts"}:
                    continue
                if any(part in {".git", "node_modules", "__pycache__"} for part in path.parts):
                    continue
                text = path.read_text(encoding="utf-8", errors="replace")
                hits.extend(f"{path.relative_to(ROOT)}: {marker}" for marker in markers if marker in text)
        self.assertEqual(hits, [])

    def test_v4_ingestion_header_is_present(self) -> None:
        self.assertIn("x-langfuse-ingestion-version", (connector.LIBRARY / "otlp.py").read_text())

    def test_turn_numbering_is_present(self) -> None:
        groups = {
            "devin": [connector.DEVIN_SOURCE / "export_devin.py"],
            "pi": [connector.LIBRARY / "pi/traces.py"],
        }
        for name, paths in groups.items():
            text = "\n".join(path.read_text(encoding="utf-8") for path in paths)
            self.assertIn("turn_number", text, f"missing turn_number for {name}")
            self.assertTrue("Turn" in text or "emit_turn" in text, f"missing turn label for {name}")

    def test_plan_is_read_only_and_lists_all_adapters(self) -> None:
        result = subprocess.run(
            [sys.executable, str(ROOT / "tools" / "connector.py"), "plan"],
            text=True,
            capture_output=True,
            check=True,
        )
        self.assertEqual([line for line in result.stdout.splitlines() if line.endswith(":")],
                         ["devin:", "pi:"])
        self.assertIn("repository:", result.stdout)

    def test_installed_adapters_import_without_checkout_on_path(self) -> None:
        with TemporaryDirectory() as directory, patch.object(connector, "HOME", Path(directory)), \
                patch.object(connector, "PI_TARGET", Path(directory) / "pi"), \
                patch("connector.shutil.which", return_value=None):
            hook, *_ = connector.install_devin(False)
            connector.install_pi(False)
            subprocess.run([sys.executable, "-E", "-c", "import export_devin"],
                           cwd=hook.parent, check=True)
            subprocess.run([sys.executable, "-E", "export_pi.py", "--help"],
                           cwd=connector.PI_TARGET, capture_output=True, check=True)
            self.assertTrue((connector.PI_TARGET / "index.ts").is_file())

    def test_pi_exporter_runs_from_checkout(self) -> None:
        subprocess.run([sys.executable, "-E", str(connector.PI_SOURCE), "--help"],
                       cwd=ROOT, capture_output=True, check=True)

    def test_install_all_only_visits_supported_harnesses(self) -> None:
        result = subprocess.run(
            [sys.executable, str(ROOT / "tools/connector.py"), "install", "--all", "--dry-run"],
            text=True, capture_output=True, check=True,
        )
        self.assertEqual([line for line in result.stdout.splitlines() if line.startswith("[")],
                         ["[devin]", "[pi]"])


if __name__ == "__main__":
    unittest.main()
