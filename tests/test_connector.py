from __future__ import annotations

import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import connector


class ConnectorSourceTests(unittest.TestCase):
    def test_required_sources_exist(self) -> None:
        required = [
            connector.DEVIN_SOURCE / "main.py",
            connector.DEVIN_SOURCE / "otlp.py",
            connector.DEVIN_SOURCE / "session.py",
            connector.DEVIN_SOURCE / "traces.py",
            connector.DEVIN_SOURCE / ".devin-plugin" / "plugin.json",
            connector.PI_SOURCE / "index.ts",
            connector.PI_SOURCE / "session.ts",
            connector.PI_SOURCE / "traces.ts",
            connector.PI_SOURCE / "cli.ts",
            ROOT / "src" / "connector" / "verify.py",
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
        for path in (ROOT / "src").rglob("*"):
            if not path.is_file() or path.suffix not in {".py", ".ts"} or path.name == "doctor.py":
                continue
            if any(part in {".git", "node_modules", "__pycache__", ".venv"} for part in path.parts):
                continue
            text = path.read_text(encoding="utf-8", errors="replace")
            hits.extend(f"{path.relative_to(ROOT)}: {marker}" for marker in markers if marker in text)
        self.assertEqual(hits, [])

    def test_v4_ingestion_header_is_present(self) -> None:
        for path in (connector.DEVIN_SOURCE / "otlp.py", connector.PI_SOURCE / "traces.ts"):
            self.assertIn("x-langfuse-ingestion-version", path.read_text(encoding="utf-8"))

    def test_turn_numbering_is_present(self) -> None:
        groups = {
            "devin": [connector.DEVIN_SOURCE / "main.py", connector.DEVIN_SOURCE / "traces.py"],
            "pi": [connector.PI_SOURCE / "traces.ts"],
        }
        for name, paths in groups.items():
            text = "\n".join(path.read_text(encoding="utf-8") for path in paths)
            self.assertIn("turn_number", text, f"missing turn_number for {name}")
            self.assertTrue("Turn" in text or "emit_turn" in text, f"missing turn label for {name}")

    def test_plan_is_read_only_and_lists_all_adapters(self) -> None:
        result = subprocess.run(
            [sys.executable, str(ROOT / "src" / "connector"), "plan"],
            text=True,
            capture_output=True,
            check=True,
        )
        self.assertEqual([line for line in result.stdout.splitlines() if line.endswith(":")],
                         ["devin:", "pi:"])
        self.assertIn("repository:", result.stdout)

    def test_installed_adapters_import_without_checkout_on_path(self) -> None:
        with TemporaryDirectory() as directory, \
                patch.object(connector.paths, "HOME", Path(directory)), \
                patch.object(connector.paths, "BACKUP_ROOT", Path(directory) / "backups"), \
                patch.object(connector.paths, "PI_TARGET", Path(directory) / "pi"), \
                patch("connector.install.shutil.which", return_value=None):
            hook, *_ = connector.install_devin(False)
            connector.install_pi(False)
            subprocess.run([sys.executable, "-E", "-c", "import main"],
                           cwd=hook.parent, check=True)
            subprocess.run(["node", "index.ts", "--help"],
                           cwd=connector.paths.PI_TARGET, capture_output=True, check=True)

    def test_copy_file_replaces_symlink_without_modifying_link_target(self) -> None:
        with TemporaryDirectory() as directory:
            base = Path(directory)
            source = base / "source.py"
            source.write_text("new content\n", encoding="utf-8")
            victim = base / "victim.py"
            victim.write_text("original user content\n", encoding="utf-8")
            target = base / "installed.py"
            target.symlink_to(victim)
            with patch.object(connector.paths, "HOME", base), \
                    patch.object(connector.paths, "BACKUP_ROOT", base / "backups"):
                connector.copy_file(source, target, "devin", False)
            self.assertFalse(target.is_symlink())
            self.assertEqual(target.read_text(encoding="utf-8"), "new content\n")
            self.assertEqual(victim.read_text(encoding="utf-8"), "original user content\n")

    def test_backups_preserve_distinct_paths_for_same_basename(self) -> None:
        with TemporaryDirectory() as directory:
            base = Path(directory)
            first = base / "a" / "index.py"
            second = base / "b" / "index.py"
            first.parent.mkdir(parents=True)
            second.parent.mkdir(parents=True)
            first.write_text("first\n", encoding="utf-8")
            second.write_text("second\n", encoding="utf-8")
            with patch.object(connector.paths, "HOME", base), \
                    patch.object(connector.paths, "BACKUP_ROOT", base / "backups"):
                b1 = connector.backup(first, "devin")
                b2 = connector.backup(second, "devin")
            assert b1 is not None and b2 is not None
            self.assertNotEqual(b1, b2)
            self.assertEqual(b1.read_text(encoding="utf-8"), "first\n")
            self.assertEqual(b2.read_text(encoding="utf-8"), "second\n")

    def test_install_all_only_visits_supported_harnesses(self) -> None:
        result = subprocess.run(
            [sys.executable, str(ROOT / "src" / "connector"), "install", "--all", "--dry-run"],
            text=True, capture_output=True, check=True,
        )
        self.assertEqual([line for line in result.stdout.splitlines() if line.startswith("[")],
                         ["[devin]", "[pi]"])


if __name__ == "__main__":
    unittest.main()
