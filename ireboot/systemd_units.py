"""Render portable user-level systemd unit files."""

from __future__ import annotations

from datetime import time
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


def quote_systemd(value: str) -> str:
    if "\n" in value or "\r" in value or "\0" in value:
        raise ValueError("Systemd unit values cannot contain control line breaks.")
    escaped = value.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%")
    return f'"{escaped}"'


def render_service_unit(project_dir: Path, python_path: Path) -> str:
    project_dir = Path(project_dir)
    python_path = Path(python_path)
    if not project_dir.is_absolute() or not python_path.is_absolute():
        raise ValueError("Systemd project and Python paths must be absolute.")
    directory = str(project_dir)
    if any(char in directory for char in "\n\r\0") or directory.endswith("\\") or directory != directory.rstrip():
        raise ValueError("The project path cannot be represented in WorkingDirectory=.")
    return "\n".join(
        [
            "[Unit]",
            "Description=iReboot daily router restart",
            "",
            "[Service]",
            "Type=oneshot",
            f"WorkingDirectory={directory.replace('%', '%%')}",
            f"ExecStart={quote_systemd(str(python_path))} -m ireboot run --restart --entry-point systemd",
            "Environment=PYTHONUNBUFFERED=1",
            "UMask=0077",
            "TimeoutStartSec=3600",
            "",
        ]
    )


def render_timer_unit(timezone_name: str, restart_time: time) -> str:
    try:
        zone = ZoneInfo(timezone_name)
    except (ZoneInfoNotFoundError, ValueError):
        raise ValueError("Timer timezone must be an installed IANA timezone.") from None
    calendar = f"*-*-* {restart_time.strftime('%H:%M:%S')} {zone.key}"
    return "\n".join(
        [
            "[Unit]",
            "Description=iReboot daily router restart timer",
            "",
            "[Timer]",
            f"OnCalendar={calendar}",
            "AccuracySec=1s",
            "Persistent=false",
            "Unit=ireboot.service",
            "",
            "[Install]",
            "WantedBy=timers.target",
            "",
        ]
    )
