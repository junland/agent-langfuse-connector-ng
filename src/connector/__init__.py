"""Local Langfuse connector installer, doctor, and v2 session verifier."""

from .cli import build_parser, main
from .doctor import command_doctor
from .fs import backup, copy_file, copy_tree, digest, pi_runtime_files
from .install import INSTALLERS, command_install, command_plan, install_devin, install_pi
from .observations import LangfuseV2, default_window, group_traces
from .paths import BACKUP_ROOT, DEVIN_SCRIPT, DEVIN_SOURCE, HOME, PI_SOURCE, PI_TARGET, ROOT
from .verify import command_verify, read_pi_turns

__all__ = [
    "BACKUP_ROOT",
    "DEVIN_SCRIPT",
    "DEVIN_SOURCE",
    "HOME",
    "INSTALLERS",
    "PI_SOURCE",
    "PI_TARGET",
    "ROOT",
    "LangfuseV2",
    "backup",
    "build_parser",
    "command_doctor",
    "command_install",
    "command_plan",
    "command_verify",
    "copy_file",
    "copy_tree",
    "default_window",
    "digest",
    "group_traces",
    "install_devin",
    "install_pi",
    "main",
    "pi_runtime_files",
    "read_pi_turns",
]
