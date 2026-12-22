"""Content hashing, path-preserving backups, and symlink-safe file copies."""

from __future__ import annotations

import hashlib
import os
import shutil
from pathlib import Path

from . import paths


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
    resolved_parent = path.parent.resolve(strict=False)
    full = resolved_parent / path.name
    home = paths.HOME.resolve(strict=False)
    relative = full.relative_to(home) if full.is_relative_to(home) else Path(*full.parts[1:])
    destination = unique_backup_path(paths.BACKUP_ROOT / adapter / paths.RUN_ID / relative)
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


def pi_runtime_files() -> list[Path]:
    return [
        path
        for path in sorted(paths.PI_SOURCE.glob("*.ts"))
        if not path.name.endswith(".test.ts")
    ]


def copy_tree(source: Path, target: Path, adapter: str, dry_run: bool) -> int:
    changed = 0
    for path in sorted(source.rglob("*")):
        if not path.is_file() or any(part in paths.EXCLUDED_PARTS for part in path.parts):
            continue
        if path.name.endswith(".test.ts"):
            continue
        relative = path.relative_to(source)
        changed += int(copy_file(path, target / relative, adapter, dry_run))
    return changed
