#!/usr/bin/env python3
"""Install, inspect, and verify the local Langfuse connectors.

The repository is the source of truth. This tool copies or links the built
adapter files into each host's active location, leaving a backup of anything
it replaces. It does not contain credentials and does not modify Langfuse.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

HOME = Path.home()
ROOT = Path(__file__).resolve().parents[1]
STATE_ROOT = HOME / ".local" / "share" / "agent-langfuse-connector"
BACKUP_ROOT = STATE_ROOT / "backups"
STATE_PATH = STATE_ROOT / "install-state.json"
RUN_ID = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")

PYTHON_SCRIPT = "export_devin.py"
DEVIN_SOURCE = ROOT / "src" / "devin-adapter"
PI_SOURCE = ROOT / "src" / "pi-adapter" / "index.ts"
PI_TARGET = STATE_ROOT / "pi"

EXCLUDED_PARTS = {".git", "node_modules", "__pycache__", ".DS_Store", ".venv"}


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def unique_backup_path(base: Path) -> Path:
    if not base.exists() and not base.is_symlink():
        return base
    counter = 1
    while True:
        candidate = base.with_name(f"{base.name}.{counter}")
        if not candidate.exists() and not candidate.is_symlink():
            return candidate
        counter += 1


def backup(path: Path, adapter: str) -> Path | None:
    if not path.exists() and not path.is_symlink():
        return None
    resolvedParent = path.parent.resolve(strict=False)
    full = resolvedParent / path.name
    home = HOME.resolve(strict=False)
    relative = full.relative_to(home) if full.is_relative_to(home) else Path(*full.parts[1:])
    destination = unique_backup_path(BACKUP_ROOT / adapter / RUN_ID / relative)
    destination.parent.mkdir(parents=True, exist_ok=True)
    if path.is_symlink():
        destination = unique_backup_path(destination.with_name(destination.name + ".symlink.txt"))
        destination.write_text(os.readlink(path) + "\n", encoding="utf-8")
        return destination
    if path.is_dir():
        shutil.copytree(path, destination)
    else:
        shutil.copy2(path, destination)
    return destination


def copy_file(source: Path, target: Path, adapter: str, dry_run: bool) -> bool:
    if not source.is_file():
        raise FileNotFoundError(f"missing source file: {source}")
    if not target.is_symlink() and target.is_file() and digest(source) == digest(target):
        print(f"  unchanged  {target}")
        return False
    print(f"  {'would copy' if dry_run else 'copy':<10} {target}")
    if dry_run:
        return True
    if target.exists() or target.is_symlink():
        backup(target, adapter)
        if target.is_symlink():
            target.unlink()
        elif target.is_dir():
            shutil.rmtree(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, target)
    return True


def copy_tree(source: Path, target: Path, adapter: str, dry_run: bool) -> int:
    changed = 0
    for path in sorted(source.rglob("*")):
        if not path.is_file() or any(part in EXCLUDED_PARTS for part in path.parts):
            continue
        if path.name.endswith(".test.ts"):
            continue
        relative = path.relative_to(source)
        changed += int(copy_file(path, target / relative, adapter, dry_run))
    return changed


def merge_devin_config(hook_path: Path, dry_run: bool) -> bool:
    config_path = HOME / ".config" / "devin" / "config.json"
    if not config_path.is_file():
        print(f"  skipped    Devin config not found: {config_path}")
        return False
    data = json.loads(config_path.read_text(encoding="utf-8"))
    hooks = data.setdefault("hooks", {})
    stop = hooks.setdefault("Stop", [])
    command = f"python3 {hook_path}"
    if any(command in json.dumps(entry) for entry in stop):
        print("  unchanged  Devin Stop hook already registered")
        return False
    print(f"  {'would add' if dry_run else 'add':<10} Devin Stop hook")
    if dry_run:
        return True
    backup(config_path, "devin")
    stop.append({
        "matcher": "",
        "hooks": [{"type": "command", "command": command, "timeout": 20}],
    })
    config_path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return True


def remove_devin_config_hook(dry_run: bool) -> bool:
    config_path = HOME / ".config" / "devin" / "config.json"
    if not config_path.is_file():
        return False
    data = json.loads(config_path.read_text(encoding="utf-8"))
    stop = data.get("hooks", {}).get("Stop", [])
    kept = [
        entry for entry in stop
        if "connector/hooks/export_devin.py" not in json.dumps(entry)
    ]
    if len(kept) == len(stop):
        return False
    print(f"  {'would remove' if dry_run else 'remove':<11} legacy Devin connector Stop hook")
    if dry_run:
        return True
    backup(config_path, "devin")
    if kept:
        data["hooks"]["Stop"] = kept
    else:
        data.get("hooks", {}).pop("Stop", None)
    config_path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return True


def install_devin(dry_run: bool) -> list[Path]:
    if shutil.which("devin"):
        plugin = STATE_ROOT / "plugins" / "langfuse-unified"
        copy_tree(DEVIN_SOURCE, plugin, "devin", dry_run)
        print(f"  {'would install' if dry_run else 'install':<11} Devin plugin {plugin}")
        if not dry_run:
            result = subprocess.run(
                ["devin", "plugins", "install", "--local", "-y", str(plugin)],
                check=False,
                text=True,
                capture_output=True,
                timeout=120,
            )
            if result.returncode != 0:
                raise RuntimeError((result.stderr or result.stdout)[-1000:])
        remove_devin_config_hook(dry_run)
        return [plugin, HOME / ".config" / "devin" / "config.json"]

    # Fallback for hosts without the Devin plugin CLI: install the hook and
    # register the same Stop hook directly in config.json.
    target_root = HOME / ".config" / "devin" / "connector" / "hooks"
    hook = target_root / PYTHON_SCRIPT
    copy_file(DEVIN_SOURCE / PYTHON_SCRIPT, hook, "devin", dry_run)
    merge_devin_config(hook, dry_run)
    return [hook, HOME / ".config" / "devin" / "config.json"]


def install_pi(dry_run: bool) -> list[Path]:
    copy_file(PI_SOURCE, PI_TARGET / PI_SOURCE.name, "pi", dry_run)
    return [PI_TARGET / PI_SOURCE.name]


INSTALLERS = {
    "devin": install_devin,
    "pi": install_pi,
}


def record_state(adapter: str, targets: list[Path]) -> None:
    STATE_ROOT.mkdir(parents=True, exist_ok=True)
    try:
        state = json.loads(STATE_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        state = {}
    state[adapter] = {
        "installed_at": datetime.now(UTC).isoformat(),
        "targets": [str(target) for target in targets],
    }
    STATE_PATH.write_text(json.dumps(state, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def command_plan(_: argparse.Namespace) -> int:
    print(f"repository: {ROOT}")
    print(f"devin:\n  {DEVIN_SOURCE} -> Devin plugin store (or config Stop hook)")
    print(f"pi:\n  {PI_SOURCE} -> {PI_TARGET / PI_SOURCE.name} (opt-in extension + CLI)")
    return 0


def command_install(args: argparse.Namespace) -> int:
    selected = INSTALLERS if args.all or not args.only else args.only
    print(f"install run: {RUN_ID}{' (dry run)' if args.dry_run else ''}")
    failures = 0
    for name in selected:
        print(f"\n[{name}]")
        try:
            targets = INSTALLERS[name](args.dry_run)
            if not args.dry_run:
                record_state(name, targets)
        except Exception as error:  # noqa: BLE001
            failures += 1
            print(f"  FAILED     {type(error).__name__}: {error}", file=sys.stderr)
    if failures:
        print(f"\n{failures} adapter(s) failed", file=sys.stderr)
        return 1
    print("\ninstall complete")
    return 0


def command_doctor(_: argparse.Namespace) -> int:
    failures = 0
    checks: list[tuple[str, bool, str]] = []

    devin_manifest = DEVIN_SOURCE / ".devin-plugin" / "plugin.json"
    devin_config = HOME / ".config/devin/config.json"
    devin_ok = False
    devin_detail = "devin CLI unavailable and no fallback hook"
    if shutil.which("devin"):
        result = subprocess.run(
            ["devin", "plugins", "list"],
            check=False, text=True, capture_output=True, timeout=30,
        )
        devin_ok = result.returncode == 0 and "langfuse-unified" in result.stdout
        devin_detail = "plugin registered" if devin_ok else (result.stderr or result.stdout)[-300:]
    elif devin_config.is_file():
        try:
            devin_ok = "connector/hooks/export_devin.py" in devin_config.read_text(encoding="utf-8")
            devin_detail = "fallback Stop hook registered" if devin_ok else "fallback Stop hook missing"
        except OSError:
            devin_detail = "config unreadable"
    checks.append(("devin plugin", devin_ok, devin_detail))
    checks.append(("devin manifest", devin_manifest.is_file(), "ok" if devin_manifest.is_file() else "missing"))

    pi_target = PI_TARGET / PI_SOURCE.name
    pi_ok = (
        PI_SOURCE.is_file()
        and pi_target.is_file()
        and not pi_target.is_symlink()
        and digest(PI_SOURCE) == digest(pi_target)
    )
    checks.append((f"pi {PI_SOURCE.name}", pi_ok, "ok" if pi_ok else "missing or different"))

    for label, ok, detail in checks:
        print(f"{'PASS' if ok else 'FAIL':4} {label}: {detail}")
        failures += int(not ok)

    legacy_hits = []
    for directory in ("src", "tools"):
        root_dir = ROOT / directory
        if not root_dir.is_dir():
            continue
        for path in root_dir.rglob("*"):
            if not path.is_file() or path.suffix not in {".py", ".ts"} or path.name == "connector.py":
                continue
            if any(part in EXCLUDED_PARTS for part in path.parts):
                continue
            text = path.read_text(encoding="utf-8", errors="replace")
            for marker in ("/api/public/traces", "/api/public/sessions", "/api/public/observations"):
                if marker in text:
                    legacy_hits.append(f"{path.relative_to(ROOT)}: {marker}")
    for hit in legacy_hits:
        print(f"FAIL legacy endpoint: {hit}")
        failures += 1
    if not legacy_hits:
        print("PASS no legacy trace, session, or v1 observation endpoints in src/tools")

    otlp_sources = (DEVIN_SOURCE / PYTHON_SCRIPT, PI_SOURCE)
    if any(
        not source.is_file() or "x-langfuse-ingestion-version" not in source.read_text(encoding="utf-8")
        for source in otlp_sources
    ):
        print("FAIL missing v4 header in OTLP transport")
        failures += 1
    else:
        print("PASS v4 ingestion headers present")
    print(f"\n{failures} failure(s)")
    return 1 if failures else 0


def command_verify(args: argparse.Namespace) -> int:
    command = [sys.executable, str(ROOT / "tools" / "verify_agent_session.py")]
    if args.harness:
        command += ["--harness", args.harness]
    if args.session_id:
        command += ["--session-id", args.session_id]
    if args.skip_native:
        command.append("--skip-native")
    if args.from_time:
        command += ["--from", args.from_time]
    if args.to_time:
        command += ["--to", args.to_time]
    return subprocess.call(command)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)

    plan = subparsers.add_parser("plan", help="show source-to-target mappings")
    plan.set_defaults(func=command_plan)

    install = subparsers.add_parser("install", help="install one or more adapters")
    install.add_argument("--all", action="store_true", help="install every adapter")
    install.add_argument("--only", nargs="+", choices=INSTALLERS, help="install selected adapters")
    install.add_argument("--dry-run", action="store_true", help="show changes without writing")
    install.set_defaults(func=command_install)

    doctor = subparsers.add_parser("doctor", help="verify installed files and source invariants")
    doctor.set_defaults(func=command_doctor)

    verify = subparsers.add_parser("verify", help="run the Langfuse v2 session verifier")
    verify.add_argument("--harness", choices=INSTALLERS)
    verify.add_argument("--session-id")
    verify.add_argument("--from", dest="from_time")
    verify.add_argument("--to", dest="to_time")
    verify.add_argument("--skip-native", action="store_true")
    verify.set_defaults(func=command_verify)

    return parser


def main() -> int:
    args = build_parser().parse_args()
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
