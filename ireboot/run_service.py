"""Orchestrate one bounded iReboot run with overlap protection."""

from __future__ import annotations

import fcntl
import os
import stat
import time
import uuid
from dataclasses import replace
from datetime import datetime

from ireboot.discord_report import format_report, send_discord
from ireboot.models import RunSummary
from ireboot.public_ip import PublicIPResult, check_public_ip
from ireboot.router import RouterResult, run_router
from ireboot.run_logging import RunLogger


def _acquire_lock(project_dir) -> int | None:
    path = project_dir / ".ireboot.lock"
    flags = os.O_RDWR | os.O_CREAT
    flags |= getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(path, flags, 0o600)
    details = os.fstat(descriptor)
    if not stat.S_ISREG(details.st_mode) or details.st_uid != os.geteuid():
        os.close(descriptor)
        raise ValueError("Run lock must be an owned regular file.")
    os.fchmod(descriptor, 0o600)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(descriptor)
        return None
    return descriptor


def _ip_value(check: PublicIPResult | None) -> str | None:
    return check.address if check is not None else None


def _make_summary(
    *, run_id, entry_point, status, started_at, ended_at, settings, dry_run,
    router_result=None, ip_before=None, ip_after=None, failure_reason=None,
):
    before = _ip_value(ip_before)
    after = _ip_value(ip_after)
    changed = before != after if before is not None and after is not None else None
    return RunSummary(
        run_id=run_id,
        entry_point=entry_point,
        status=status,
        started_at=started_at,
        ended_at=ended_at,
        browser_mode=settings.browser_mode,
        dry_run=dry_run,
        login_succeeded=bool(router_result and router_result.login_succeeded),
        restart_submitted=(router_result.restart_submitted if router_result else False),
        recovery_verified=bool(router_result and router_result.recovery_verified),
        public_ip_before=before,
        public_ip_after=after,
        ip_changed=changed,
        failure_reason=failure_reason or (router_result.failure_reason if router_result else None),
    )


def _deliver(summary, settings, discord_sender) -> bool:
    message = format_report(summary, settings.timezone)
    try:
        delivery = discord_sender(settings.discord_webhook_url, message)
    except Exception:
        return False
    return bool(delivery.sent)


def _wait_for_internet(settings, ip_checker) -> PublicIPResult:
    deadline = time.monotonic() + settings.router_recovery_timeout_seconds
    probe_settings = replace(settings, public_ip_retries=1)
    attempts = 0
    while attempts < settings.router_recovery_retries and time.monotonic() < deadline:
        attempts += 1
        try:
            result = ip_checker(probe_settings)
            if result.address:
                return PublicIPResult(result.address, attempts)
        except Exception:
            pass
        remaining = deadline - time.monotonic()
        if attempts < settings.router_recovery_retries and remaining > 0:
            time.sleep(min(10.0, remaining))
    return PublicIPResult(None, attempts, "public_ip_unavailable")


def _safe_log(logger, event, **fields) -> bool:
    try:
        logger.log(event, **fields)
        return True
    except Exception:
        return False


def run_once(
    settings,
    *,
    entry_point: str,
    dry_run: bool,
    router_runner=None,
    ip_checker=None,
    discord_sender=None,
    logger_factory=None,
) -> RunSummary:
    """Run once; `dry_run=True` never submits the restart confirmation."""
    router_runner = router_runner or run_router
    ip_checker = ip_checker or check_public_ip
    discord_sender = discord_sender or send_discord
    logger_factory = logger_factory or RunLogger
    run_id = str(uuid.uuid4())
    started_at = datetime.now(settings.timezone)
    lock_descriptor = None
    logger = None
    summary = None
    try:
        try:
            lock_descriptor = _acquire_lock(settings.project_dir)
        except (OSError, ValueError):
            summary = _make_summary(
                run_id=run_id, entry_point=entry_point, status="failure",
                started_at=started_at, ended_at=datetime.now(settings.timezone),
                settings=settings, dry_run=dry_run,
                failure_reason="Could not create the private overlap lock; no router action was attempted.",
            )
            if dry_run:
                _deliver(summary, settings, discord_sender)
            return summary
        if lock_descriptor is None:
            summary = _make_summary(
                run_id=run_id, entry_point=entry_point, status="skipped_overlap",
                started_at=started_at, ended_at=datetime.now(settings.timezone),
                settings=settings, dry_run=dry_run,
                failure_reason="Another iReboot run is active; no router action was attempted.",
            )
            if dry_run:
                _deliver(summary, settings, discord_sender)
            return summary

        try:
            logger = logger_factory(
                settings.log_file,
                project_dir=settings.project_dir,
                run_id=run_id,
                entry_point=entry_point,
            )
            logger.log("run_started", mode=settings.browser_mode, dry_run=dry_run)
        except Exception:
            summary = _make_summary(
                run_id=run_id, entry_point=entry_point, status="failure",
                started_at=started_at, ended_at=datetime.now(settings.timezone),
                settings=settings, dry_run=dry_run,
                failure_reason="Private structured logging could not start; no router action was attempted.",
            )
            if dry_run:
                _deliver(summary, settings, discord_sender)
            return summary

        try:
            ip_before = ip_checker(settings)
        except Exception:
            ip_before = PublicIPResult(None, 0, "public_ip_unavailable")
        if not _safe_log(
            logger, "public_ip_before", public_ip_before_available=bool(ip_before.address)
        ):
            summary = _make_summary(
                run_id=run_id, entry_point=entry_point, status="failure",
                started_at=started_at, ended_at=datetime.now(settings.timezone),
                settings=settings, dry_run=dry_run,
                failure_reason="Private logging failed before router automation; no router action was attempted.",
                ip_before=ip_before,
            )
            if dry_run:
                _deliver(summary, settings, discord_sender)
            return summary

        try:
            router_result = router_runner(settings, dry_run=dry_run)
        except Exception as error:
            router_result = RouterResult(
                failure_reason="Router automation ended unexpectedly; it was not retried."
            )
            if not dry_run:
                router_result = RouterResult(
                    restart_submitted=None,
                    failure_reason="Restart submission may have occurred; the operation was not retried.",
                )
            _safe_log(logger, "router_error", failure_code=type(error).__name__)

        _safe_log(
            logger,
            "router_result",
            login_succeeded=router_result.login_succeeded,
            restart_submitted=router_result.restart_submitted,
            recovery_verified=router_result.recovery_verified,
        )
        ip_after = None
        if not dry_run and router_result.restart_submitted is True and router_result.recovery_verified:
            ip_after = _wait_for_internet(settings, ip_checker)
            _safe_log(logger, "public_ip_after", public_ip_after_available=bool(ip_after.address))

        if dry_run:
            status = "dry-run" if (
                router_result.login_succeeded and router_result.restart_action_identified
            ) else "failure"
        elif router_result.restart_submitted is None:
            status = "uncertain"
        elif router_result.restart_submitted and router_result.recovery_verified:
            status = "success" if ip_after and ip_after.address else "internet_unavailable"
        elif router_result.restart_submitted:
            status = "recovery_unverified"
        else:
            status = "failure"

        summary = _make_summary(
            run_id=run_id,
            entry_point=entry_point,
            status=status,
            started_at=started_at,
            ended_at=datetime.now(settings.timezone),
            settings=settings,
            dry_run=dry_run,
            router_result=router_result,
            ip_before=ip_before,
            ip_after=ip_after,
        )
        if dry_run or status == "success":
            delivery_sent = _deliver(summary, settings, discord_sender)
            _safe_log(
                logger,
                "discord_delivery",
                discord_sent=delivery_sent,
                failure_code=None if delivery_sent else "discord_delivery_failed",
            )
        _safe_log(logger, "run_finished", status=status)
        return summary
    finally:
        if logger is not None:
            try:
                logger.close()
            except Exception:
                pass
        if lock_descriptor is not None:
            os.close(lock_descriptor)
