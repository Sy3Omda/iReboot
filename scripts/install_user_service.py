#!/usr/bin/env python3
"""Install or refresh iReboot's user units from the project .env."""

from __future__ import annotations

import os
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ireboot.config import ConfigurationError, load_settings
from ireboot.systemd_units import render_service_unit, render_timer_unit

UNIT_HEADER = "# Managed by the iReboot user service installer.\n"


def _ensure_unit_directory(path: Path) -> None:
    home = Path.home().resolve()
    resolved = path.resolve()
    if not resolved.is_relative_to(home):
        raise RuntimeError("User systemd directory resolves outside the home directory.")
    if path.exists():
        details = path.lstat()
        if not stat.S_ISDIR(details.st_mode) or details.st_uid != os.geteuid():
            raise RuntimeError("User systemd directory must be an owned directory.")
    else:
        path.mkdir(mode=0o700, parents=True)


def _check_unit(path: Path) -> None:
    try:
        details = path.lstat()
    except FileNotFoundError:
        return
    if stat.S_ISREG(details.st_mode) and details.st_uid == os.geteuid():
        with path.open(encoding="utf-8") as stream:
            if stream.readline(len(UNIT_HEADER)) == UNIT_HEADER:
                return
    raise ValueError(f"Refusing to replace unmanaged unit: {path.name}")


def _write_unit(path: Path, content: str) -> None:
    with tempfile.TemporaryDirectory(dir=path.parent) as staging:
        temporary = Path(staging) / path.name
        temporary.write_text(UNIT_HEADER + content, encoding="utf-8")
        temporary.chmod(0o600)
        temporary.replace(path)


def _systemctl(*arguments: str) -> None:
    subprocess.run(["systemctl", "--user", *arguments], check=True)


def main() -> int:
    try:
        settings = load_settings()
    except ConfigurationError as error:
        print(f"Configuration error: {error}")
        return 2
    if not settings.router_password:
        print("ROUTER_PASSWORD is not configured; service files were not installed.")
        return 2
    python_path = settings.project_dir / ".venv" / "bin" / "python"
    if not python_path.is_file() or not os.access(python_path, os.X_OK):
        print("The project virtual-environment Python executable is missing or not executable.")
        return 2

    config_home = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    if not config_home.is_absolute():
        print("XDG_CONFIG_HOME must be an absolute path.")
        return 2
    unit_dir = config_home / "systemd" / "user"
    try:
        _ensure_unit_directory(unit_dir)
        service = render_service_unit(settings.project_dir, python_path)
        timer = render_timer_unit(settings.timezone.key, settings.restart_time)
        service_path = unit_dir / "ireboot.service"
        timer_path = unit_dir / "ireboot.timer"
        _check_unit(service_path)
        _check_unit(timer_path)
        _write_unit(service_path, service)
        _write_unit(timer_path, timer)
        _systemctl("daemon-reload")
        display_variables = [
            key for key in ("DISPLAY", "WAYLAND_DISPLAY", "XAUTHORITY", "DBUS_SESSION_BUS_ADDRESS")
            if os.environ.get(key)
        ]
        if settings.browser_mode == "headed" and display_variables:
            _systemctl("import-environment", *display_variables)
        _systemctl("try-restart", "ireboot.timer")
    except (OSError, RuntimeError, ValueError, subprocess.CalledProcessError) as error:
        print(f"Could not apply the user systemd units: {error}")
        return 1

    print(
        f"iReboot timer configured for {settings.restart_time.strftime('%H:%M')} "
        f"{settings.timezone.key} occurrence."
    )
    if settings.browser_mode == "headed" and not any(key in display_variables for key in ("DISPLAY", "WAYLAND_DISPLAY")):
        print("Headed mode needs a logged-in graphical session at run time; no headless fallback is used.")
    print("To enable: systemctl --user enable --now ireboot.timer")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
