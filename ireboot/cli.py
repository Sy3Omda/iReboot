"""Command-line entry points for iReboot."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import TextIO

from ireboot.config import ConfigurationError, Settings, load_settings
from ireboot.run_service import run_once


def _config_report(settings: Settings, output: TextIO) -> None:
    print("Configuration is valid.", file=output)
    print(f"timezone={settings.timezone.key}", file=output)
    print(f"restart_time={settings.restart_time.strftime('%H:%M')}", file=output)
    print(f"browser_mode={settings.browser_mode}", file=output)
    print(f"chrome_path={settings.chrome_path}", file=output)
    print(f"log_file={settings.log_file.relative_to(settings.project_dir)}", file=output)
    print(f"router_password_configured={'yes' if settings.router_password else 'no'}", file=output)
    print(f"discord_webhook_configured={'yes' if settings.discord_webhook_url else 'no'}", file=output)


def main(
    argv: list[str] | None = None,
    *,
    project_dir: Path | str | None = None,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
) -> int:
    stdout = stdout or sys.stdout
    stderr = stderr or sys.stderr
    parser = argparse.ArgumentParser(prog="ireboot")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("config-check", help="validate .env without printing secret values")
    run_parser = commands.add_parser("run", help="run one dry-run or router restart")
    run_mode = run_parser.add_mutually_exclusive_group()
    run_mode.add_argument("--dry-run", action="store_true", help="inspect without restarting (default)")
    run_mode.add_argument("--restart", action="store_true", help="submit one verified router restart")
    run_parser.add_argument(
        "--entry-point", choices=("manual", "systemd"), default="manual",
        help=argparse.SUPPRESS,
    )
    arguments = parser.parse_args(argv)
    try:
        settings = load_settings(project_dir)
    except ConfigurationError as error:
        print(f"Configuration error: {error}", file=stderr)
        return 2
    if arguments.command == "config-check":
        _config_report(settings, stdout)
        return 0

    summary = run_once(
        settings,
        entry_point=arguments.entry_point,
        dry_run=not arguments.restart,
    )
    print(f"status={summary.status}", file=stdout)
    print(f"login_succeeded={'yes' if summary.login_succeeded else 'no'}", file=stdout)
    restart_state = (
        "unknown" if summary.restart_submitted is None
        else "yes" if summary.restart_submitted else "no"
    )
    print(f"restart_submitted={restart_state}", file=stdout)
    print(f"recovery_verified={'yes' if summary.recovery_verified else 'no'}", file=stdout)
    return 0 if summary.status in {"success", "dry-run", "skipped_overlap"} else 1
