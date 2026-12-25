"""Private, structured, rotating logs for one iReboot run."""

from __future__ import annotations

import json
import logging
import math
import os
import re
import stat
from datetime import datetime, timezone
from logging.handlers import RotatingFileHandler
from pathlib import Path


_SAFE_FIELDS = {
    "mode", "status", "login_succeeded",
    "restart_submitted", "recovery_verified", "public_ip_before_available",
    "public_ip_after_available", "discord_sent", "dry_run", "failure_code",
}


class _PrivateRotatingHandler(RotatingFileHandler):
    def _open(self):
        flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND
        flags |= getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
        descriptor = os.open(self.baseFilename, flags, 0o600)
        try:
            os.fchmod(descriptor, 0o600)
            return os.fdopen(
                descriptor, "a", encoding=self.encoding or "utf-8", errors=self.errors
            )
        except Exception:
            os.close(descriptor)
            raise


def _make_private_directories(root: Path, parent: Path) -> None:
    relative = parent.relative_to(root)
    current = root
    for component in relative.parts:
        current = current / component
        try:
            current.mkdir(mode=0o700)
        except FileExistsError:
            details = current.lstat()
            if not stat.S_ISDIR(details.st_mode) or details.st_uid != os.geteuid():
                raise ValueError("Log directory must be an owned, non-symlink directory.") from None
            os.chmod(current, 0o700)


def _prepare_log_file(path: Path) -> None:
    flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND
    flags |= getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(path, flags, 0o600)
    try:
        details = os.fstat(descriptor)
        if not stat.S_ISREG(details.st_mode) or details.st_uid != os.geteuid():
            raise ValueError("Log file must be an owned regular file.")
        os.fchmod(descriptor, 0o600)
    finally:
        os.close(descriptor)


class RunLogger:
    """Write allowlisted JSON events with private file permissions."""

    def __init__(
        self,
        path: Path | str,
        *,
        project_dir: Path | str,
        run_id: str,
        entry_point: str,
        max_bytes: int = 5 * 1024 * 1024,
        backup_count: int = 5,
    ):
        root = Path(project_dir).resolve()
        candidate = Path(path).resolve()
        logs_root = root / "logs"
        if candidate.suffix != ".log" or not candidate.is_relative_to(logs_root):
            raise ValueError("Log file must stay inside the dedicated logs directory.")
        _make_private_directories(root, candidate.parent)
        _prepare_log_file(candidate)

        handler = _PrivateRotatingHandler(
            candidate, maxBytes=max_bytes, backupCount=backup_count, encoding="utf-8"
        )
        logger = logging.Logger(f"ireboot.run.{run_id}", level=logging.INFO)
        logger.propagate = False
        logger.addHandler(handler)
        self._logger = logger
        self._run_id = run_id
        self._entry_point = entry_point

    def log(self, event: str, **fields) -> None:
        if not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", event):
            event = "invalid_event"
        safe_fields = {}
        for key, value in fields.items():
            if key not in _SAFE_FIELDS:
                continue
            if isinstance(value, str):
                safe_fields[key] = value[:160]
            elif isinstance(value, bool) or value is None or isinstance(value, int):
                safe_fields[key] = value
            elif isinstance(value, float) and math.isfinite(value):
                safe_fields[key] = value
        record = {
            "timestamp": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "run_id": self._run_id,
            "entry_point": self._entry_point,
            "event": event,
            **safe_fields,
        }
        self._logger.info(json.dumps(record, separators=(",", ":"), allow_nan=False))

    def close(self) -> None:
        for handler in self._logger.handlers[:]:
            self._logger.removeHandler(handler)
            handler.close()
