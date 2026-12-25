"""Privacy-conscious Discord webhook reports for iReboot runs."""

from __future__ import annotations

import http.client
import json
import re
import ssl
from dataclasses import dataclass
from datetime import tzinfo
from urllib.parse import urlsplit

from ireboot.models import RunSummary


@dataclass(frozen=True)
class DeliveryResult:
    sent: bool
    error_code: str | None = None


def format_report(summary: RunSummary, timezone: tzinfo) -> str:
    status_labels = {
        "success": "SUCCESS (router online, internet reachable)",
        "failure": "FAILURE",
        "dry-run": "DRY RUN",
        "uncertain": "UNCERTAIN",
        "skipped_overlap": "SKIPPED (another run is active)",
    }
    restart = (
        "unknown" if summary.restart_submitted is None
        else "submitted" if summary.restart_submitted else "not submitted"
    )
    before = summary.public_ip_before or "unavailable"
    after = summary.public_ip_after or "unavailable"
    ip_change = "unavailable" if summary.ip_changed is None else (
        "changed" if summary.ip_changed else "unchanged"
    )
    started = summary.started_at.astimezone(timezone).strftime("%Y-%m-%d %H:%M:%S %Z")
    finished = summary.ended_at.astimezone(timezone).strftime("%Y-%m-%d %H:%M:%S %Z")
    lines = [
        "**iReboot run report**",
        f"Status: **{status_labels.get(summary.status, 'FAILURE')}**",
        f"Run: `{summary.run_id}` ({summary.entry_point})",
        f"Started: {started}",
        f"Finished: {finished}",
        f"Browser mode: {summary.browser_mode}",
        f"Router login verified: {'yes' if summary.login_succeeded else 'no'}",
        f"Restart submission: {restart}",
        f"Router recovery verified: {'yes' if summary.recovery_verified else 'no'}",
        f"Public IP before: `{before}`",
        f"Public IP after: `{after}`",
        f"IP comparison: {ip_change}",
    ]
    if summary.failure_reason:
        safe_reason = " ".join(summary.failure_reason.split())[:240]
        lines.append(f"Action: {safe_reason}")
    return "\n".join(lines)


def _valid_webhook_parts(webhook_url: str):
    try:
        parts = urlsplit(webhook_url)
        port = parts.port
    except ValueError:
        return None
    if (
        parts.scheme != "https"
        or parts.hostname not in {"discord.com", "discordapp.com"}
        or parts.username
        or parts.password
        or parts.query
        or parts.fragment
        or port not in {None, 443}
        or not re.fullmatch(r"/api(?:/v\d+)?/webhooks/\d+/[^/]+", parts.path)
    ):
        return None
    return parts


def send_discord(webhook_url: str, message: str, *, timeout: int = 8) -> DeliveryResult:
    """Post one report; do not retry an ambiguous delivery or follow redirects."""
    parts = _valid_webhook_parts(webhook_url)
    if not parts:
        return DeliveryResult(False, "webhook_not_configured_or_invalid")
    if len(message) > 1_900:
        return DeliveryResult(False, "report_too_long")

    connection = None
    try:
        connection = http.client.HTTPSConnection(
            parts.hostname,
            port=443,
            timeout=timeout,
            context=ssl.create_default_context(),
        )
        payload = json.dumps(
            {"content": message, "allowed_mentions": {"parse": []}},
            ensure_ascii=False,
            separators=(",", ":"),
        )
        connection.request(
            "POST",
            parts.path,
            body=payload.encode("utf-8"),
            headers={"Content-Type": "application/json", "User-Agent": "iReboot/0.1"},
        )
        response = connection.getresponse()
        if response.status in {200, 204}:
            return DeliveryResult(True)
        return DeliveryResult(False, "discord_rejected_report")
    except (OSError, ValueError, UnicodeError):
        return DeliveryResult(False, "discord_delivery_failed")
    finally:
        if connection is not None:
            try:
                connection.close()
            except OSError:
                pass
