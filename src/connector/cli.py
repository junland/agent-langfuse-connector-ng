"""CLI parser and subcommand entry point for the local Langfuse connectors."""

from __future__ import annotations

import argparse

from .doctor import command_doctor
from .install import INSTALLERS, command_install, command_plan
from .verify import command_verify


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Install, inspect, and verify Langfuse connectors.")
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
    verify.add_argument("--harness", required=True, choices=INSTALLERS)
    verify.add_argument("--session-id", required=True)
    verify.add_argument("--from", dest="from_time")
    verify.add_argument("--to", dest="to_time")
    verify.add_argument("--skip-native", action="store_true")
    verify.set_defaults(func=command_verify)

    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)
