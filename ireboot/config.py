"""Validated settings loaded only from the project-root .env file."""

from __future__ import annotations

import ipaddress
import os
import re
from dataclasses import dataclass, field
from datetime import time
from pathlib import Path
import stat
from typing import Literal
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from ireboot.address_policy import is_public_unicast

from dotenv import dotenv_values


class ConfigurationError(ValueError):
    """A safe, non-secret configuration error."""


@dataclass(frozen=True)
class Settings:
    project_dir: Path
    router_url: str
    router_password: str = field(repr=False)
    discord_webhook_url: str = field(repr=False)
    timezone: ZoneInfo
    restart_time: time
    browser_mode: Literal["headed", "headless"]
    chrome_path: Path
    log_file: Path
    public_ip_url: str = field(repr=False)
    public_ip_timeout_seconds: int
    public_ip_retries: int
    router_recovery_timeout_seconds: int
    router_recovery_retries: int


def _value(values: dict[str, str | None], name: str, default: str) -> str:
    value = values.get(name)
    return default if value is None else value.strip()


def _private_router_url(value: str) -> str:
    try:
        parts = urlsplit(value)
        host = parts.hostname
        port = parts.port
        address = ipaddress.ip_address(host or "")
    except ValueError:
        raise ConfigurationError("ROUTER_URL must use a private IP address.") from None
    if (parts.scheme not in {"http", "https"} or not address.is_private
            or address.is_loopback or address.is_link_local or address.is_unspecified
            or address.is_multicast
            or parts.username or parts.password or parts.query or not parts.netloc):
        raise ConfigurationError("ROUTER_URL must use a private IP address and contain no credentials or query.")
    if port is not None and not 1 <= port <= 65535:
        raise ConfigurationError("ROUTER_URL has an invalid port.")
    return value


def _https_public_url(value: str, name: str) -> str:
    try:
        parts = urlsplit(value)
    except ValueError:
        raise ConfigurationError(f"{name} is an invalid URL.") from None
    try:
        parts.port
    except ValueError:
        raise ConfigurationError(f"{name} has an invalid port.") from None
    host = parts.hostname
    try:
        address = ipaddress.ip_address(host or "")
    except ValueError:
        address = None
    if (parts.scheme != "https" or not host or parts.username or parts.password
            or parts.query or parts.fragment
            or (address is not None and not is_public_unicast(address))):
        raise ConfigurationError(f"{name} must be an HTTPS URL without credentials or a private IP address.")
    return value


def _discord_webhook(value: str) -> str:
    if not value:
        return value
    try:
        parts = urlsplit(value)
        port = parts.port
    except ValueError:
        raise ConfigurationError("DISCORD_WEBHOOK_URL is invalid.") from None
    if (parts.scheme != "https" or parts.hostname not in {"discord.com", "discordapp.com"}
            or parts.username or parts.password or parts.query or parts.fragment
            or not re.fullmatch(r"/api(?:/v\d+)?/webhooks/\d+/[^/]+", parts.path)):
        raise ConfigurationError("DISCORD_WEBHOOK_URL must be a Discord webhook URL.")
    if port not in {None, 443}:
        raise ConfigurationError("DISCORD_WEBHOOK_URL has an invalid port.")
    return value


def _log_path(project_dir: Path, value: str) -> Path:
    candidate = Path(value)
    if (not value or candidate.is_absolute() or not candidate.parts
            or candidate.parts[0] != "logs" or candidate.suffix != ".log"):
        raise ConfigurationError("LOG_FILE must be a .log file inside the dedicated logs directory.")
    logs_dir = project_dir / "logs"
    try:
        details = logs_dir.lstat()
        if not stat.S_ISDIR(details.st_mode):
            raise ConfigurationError("LOG_FILE must use a real logs directory, not a symlink or file.")
    except FileNotFoundError:
        pass
    try:
        resolved = (project_dir / candidate).resolve()
        resolved_logs_dir = logs_dir.resolve()
    except (OSError, RuntimeError):
        raise ConfigurationError("LOG_FILE cannot resolve safely inside the project directory.") from None
    if (not resolved_logs_dir.is_relative_to(project_dir)
            or resolved == resolved_logs_dir or not resolved.is_relative_to(resolved_logs_dir)):
        raise ConfigurationError("LOG_FILE must stay inside the dedicated logs directory.")
    return resolved


def _chrome_path(value: str) -> Path:
    configured = Path(value)
    if not configured.is_absolute():
        raise ConfigurationError("CHROME_PATH must be an absolute executable path.")
    try:
        resolved = configured.resolve(strict=True)
        details = resolved.stat()
    except (OSError, RuntimeError):
        raise ConfigurationError("CHROME_PATH must point to an installed executable.") from None
    unsafe_permissions = stat.S_IWGRP | stat.S_IWOTH
    if not resolved.is_file() or not os.access(resolved, os.X_OK) or details.st_mode & unsafe_permissions:
        raise ConfigurationError("CHROME_PATH must be executable and not group/world-writable.")
    return configured


def _bounded_int(values: dict[str, str | None], name: str, default: int,
                 minimum: int, maximum: int) -> int:
    raw = _value(values, name, str(default))
    try:
        number = int(raw)
    except ValueError:
        raise ConfigurationError(f"{name} must be an integer from {minimum} to {maximum}.") from None
    if not minimum <= number <= maximum:
        raise ConfigurationError(f"{name} must be an integer from {minimum} to {maximum}.")
    return number


def load_settings(project_dir: Path | str | None = None) -> Settings:
    """Load and validate settings from exactly one project .env file."""
    root = Path(project_dir) if project_dir is not None else Path(__file__).resolve().parents[1]
    root = root.resolve()
    env_path = root / ".env"
    if not env_path.is_file():
        raise ConfigurationError("Project .env file not found.")
    try:
        values = dotenv_values(env_path, interpolate=False, encoding="utf-8")
    except (OSError, UnicodeError):
        raise ConfigurationError("Project .env file could not be read.") from None

    router_url = _private_router_url(_value(values, "ROUTER_URL", "http://192.168.1.1/#/login"))
    webhook = _discord_webhook(_value(values, "DISCORD_WEBHOOK_URL", ""))
    ip_url = _https_public_url(_value(values, "PUBLIC_IP_URL", "https://api.ipify.org"), "PUBLIC_IP_URL")
    zone_name = _value(values, "TIMEZONE", "Asia/Riyadh")
    try:
        zone = ZoneInfo(zone_name)
    except (ZoneInfoNotFoundError, ValueError):
        raise ConfigurationError("TIMEZONE must name an installed IANA timezone.") from None

    restart_text = _value(values, "RESTART_TIME", "02:00")
    if not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", restart_text):
        raise ConfigurationError("RESTART_TIME must use 24-hour HH:MM format.")
    restart_at = time.fromisoformat(restart_text)

    browser_mode = _value(values, "BROWSER_MODE", "headless")
    if browser_mode != "headed" and browser_mode != "headless":
        raise ConfigurationError("BROWSER_MODE must be headed or headless.")
    chrome_path = _chrome_path(_value(values, "CHROME_PATH", "/usr/bin/chromium"))

    return Settings(
        project_dir=root,
        router_url=router_url,
        router_password=_value(values, "ROUTER_PASSWORD", ""),
        discord_webhook_url=webhook,
        timezone=zone,
        restart_time=restart_at,
        browser_mode=browser_mode,
        chrome_path=chrome_path,
        log_file=_log_path(root, _value(values, "LOG_FILE", "./logs/router-restart.log")),
        public_ip_url=ip_url,
        public_ip_timeout_seconds=_bounded_int(values, "PUBLIC_IP_TIMEOUT_SECONDS", 5, 1, 30),
        public_ip_retries=_bounded_int(values, "PUBLIC_IP_RETRIES", 3, 1, 10),
        router_recovery_timeout_seconds=_bounded_int(
            values, "ROUTER_RECOVERY_TIMEOUT_SECONDS", 300, 30, 1800
        ),
        router_recovery_retries=_bounded_int(values, "ROUTER_RECOVERY_RETRIES", 30, 1, 120),
    )
