"""Opt-in Git metadata for saved sessions."""

import re
import subprocess
from pathlib import Path


def source_metadata(cwd: str | None) -> dict:
    """Report current Git state only when requested; never include paths or remotes."""

    def git(*args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["git", *args], cwd=cwd, timeout=2, check=False, capture_output=True, text=True
        )

    status = "unavailable"
    if cwd and Path(cwd).is_absolute() and Path(cwd).is_dir():
        try:
            inside = git("rev-parse", "--is-inside-work-tree")
            if inside.returncode or inside.stdout.strip() != "true":
                status = "non-git"
            else:
                head = git("rev-parse", "--verify", "HEAD")
                ref = git("symbolic-ref", "--quiet", "--short", "HEAD")
                changes = git("status", "--porcelain=v1", "--untracked-files=normal")
                revision = head.stdout.strip()
                if (
                    not head.returncode
                    and not changes.returncode
                    and ref.returncode in (0, 1)
                    and re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", revision)
                ):
                    return {
                        "source_type": "git-repo",
                        "metadata_source": "git-detection",
                        "vcs.ref.head.revision": revision,
                        "git_detached": str(bool(ref.returncode)).lower(),
                        "git_dirty": str(bool(changes.stdout)).lower(),
                    }
        except (OSError, subprocess.TimeoutExpired):
            status = "unavailable"
    return {"source_type": status, "metadata_source": status}
