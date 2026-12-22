"""Verify installed adapter files and repository Langfuse v4 invariants."""

from __future__ import annotations

import argparse
import shutil
import subprocess

from . import paths
from .fs import digest, pi_runtime_files


def command_doctor(_: argparse.Namespace) -> int:
    failures = 0
    checks: list[tuple[str, bool, str]] = []

    devin_manifest = paths.DEVIN_SOURCE / ".devin-plugin" / "plugin.json"
    devin_config = paths.HOME / ".config" / "devin" / "config.json"
    devin_ok = False
    devin_detail = "devin CLI unavailable and no fallback hook"
    if shutil.which("devin"):
        result = subprocess.run(
            ["devin", "plugins", "list"],
            check=False,
            text=True,
            capture_output=True,
            timeout=30,
        )
        devin_ok = result.returncode == 0 and "langfuse-unified" in result.stdout
        devin_detail = "plugin registered" if devin_ok else (result.stderr or result.stdout)[-300:]
    elif devin_config.is_file():
        try:
            text = devin_config.read_text(encoding="utf-8")
            devin_ok = "connector/hooks/main.py" in text
            devin_detail = (
                "fallback Stop hook registered" if devin_ok else "fallback Stop hook missing"
            )
        except OSError:
            devin_detail = "config unreadable"
    checks.append(("devin plugin", devin_ok, devin_detail))
    checks.append(
        ("devin manifest", devin_manifest.is_file(), "ok" if devin_manifest.is_file() else "missing")
    )

    for source in pi_runtime_files():
        target = paths.PI_TARGET / source.name
        ok = (
            source.is_file()
            and target.is_file()
            and not target.is_symlink()
            and digest(source) == digest(target)
        )
        checks.append((f"pi {source.name}", ok, "ok" if ok else "missing or different"))

    for label, ok, detail in checks:
        print(f"{'PASS' if ok else 'FAIL':4} {label}: {detail}")
        failures += int(not ok)

    legacy_hits: list[str] = []
    src_dir = paths.ROOT / "src"
    if src_dir.is_dir():
        for path in src_dir.rglob("*"):
            if not path.is_file() or path.suffix not in {".py", ".ts"} or path.name == "doctor.py":
                continue
            if any(part in paths.EXCLUDED_PARTS for part in path.parts):
                continue
            text = path.read_text(encoding="utf-8", errors="replace")
            for marker in ("/api/public/traces", "/api/public/sessions", "/api/public/observations"):
                if marker in text:
                    legacy_hits.append(f"{path.relative_to(paths.ROOT)}: {marker}")
    for hit in legacy_hits:
        print(f"FAIL legacy endpoint: {hit}")
        failures += 1
    if not legacy_hits:
        print("PASS no legacy trace, session, or v1 observation endpoints in src")

    otlp_sources = (paths.DEVIN_SOURCE / "otlp.py", paths.PI_SOURCE / "traces.ts")
    if any(
        not source.is_file()
        or "x-langfuse-ingestion-version" not in source.read_text(encoding="utf-8")
        for source in otlp_sources
    ):
        print("FAIL missing v4 header in OTLP transport")
        failures += 1
    else:
        print("PASS v4 ingestion headers present")
    print(f"\n{failures} failure(s)")
    return 1 if failures else 0
