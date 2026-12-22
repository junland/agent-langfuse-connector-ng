"""Adapter installers and local install-state tracking."""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

from . import paths
from .fs import backup, copy_tree


def merge_devin_config(hook_path: Path, dry_run: bool) -> bool:
    config_path = paths.HOME / ".config" / "devin" / "config.json"
    if not config_path.is_file():
        print(f"  skipped    Devin config not found: {config_path}")
        return False
    data = json.loads(config_path.read_text(encoding="utf-8"))
    hooks = data.setdefault("hooks", {})
    stop = hooks.setdefault("Stop", [])
    command = f"python3 {hook_path}"
    kept = [entry for entry in stop if "connector/hooks/export_devin.py" not in json.dumps(entry)]
    already = any(command in json.dumps(entry) for entry in kept)
    if already and len(kept) == len(stop):
        print("  unchanged  Devin Stop hook already registered")
        return False
    print(f"  {'would add' if dry_run else 'add':<10} Devin Stop hook")
    if dry_run:
        return True
    backup(config_path, "devin")
    if not already:
        kept.append(
            {
                "matcher": "",
                "hooks": [{"type": "command", "command": command, "timeout": 20}],
            }
        )
    hooks["Stop"] = kept
    config_path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return True


def remove_devin_config_hook(dry_run: bool) -> bool:
    config_path = paths.HOME / ".config" / "devin" / "config.json"
    if not config_path.is_file():
        return False
    data = json.loads(config_path.read_text(encoding="utf-8"))
    stop = data.get("hooks", {}).get("Stop", [])
    kept = [
        entry
        for entry in stop
        if "connector/hooks/export_devin.py" not in json.dumps(entry)
        and "connector/hooks/main.py" not in json.dumps(entry)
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
        plugin = paths.STATE_ROOT / "plugins" / "langfuse-unified"
        copy_tree(paths.DEVIN_SOURCE, plugin, "devin", dry_run)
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
        return [plugin, paths.HOME / ".config" / "devin" / "config.json"]

    target_root = paths.HOME / ".config" / "devin" / "connector" / "hooks"
    hook = target_root / paths.DEVIN_SCRIPT
    copy_tree(paths.DEVIN_SOURCE, target_root, "devin", dry_run)
    merge_devin_config(hook, dry_run)
    return [hook, paths.HOME / ".config" / "devin" / "config.json"]


def install_pi(dry_run: bool) -> list[Path]:
    copy_tree(paths.PI_SOURCE, paths.PI_TARGET, "pi", dry_run)
    return [paths.PI_TARGET]


INSTALLERS = {
    "devin": install_devin,
    "pi": install_pi,
}


def record_state(adapter: str, targets: list[Path]) -> None:
    paths.STATE_ROOT.mkdir(parents=True, exist_ok=True)
    try:
        state = json.loads(paths.STATE_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        state = {}
    state[adapter] = {
        "installed_at": datetime.now(UTC).isoformat(),
        "targets": [str(target) for target in targets],
    }
    paths.STATE_PATH.write_text(json.dumps(state, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def command_plan(_: argparse.Namespace) -> int:
    print(f"repository: {paths.ROOT}")
    print(f"devin:\n  {paths.DEVIN_SOURCE} -> Devin plugin store (or config Stop hook)")
    print(f"pi:\n  {paths.PI_SOURCE} -> {paths.PI_TARGET} (opt-in extension + CLI)")
    return 0


def command_install(args: argparse.Namespace) -> int:
    selected = INSTALLERS if args.all or not args.only else args.only
    print(f"install run: {paths.RUN_ID}{' (dry run)' if args.dry_run else ''}")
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
