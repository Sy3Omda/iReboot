"""Value types shared by run orchestration and reporting."""

from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True)
class RunSummary:
    run_id: str
    entry_point: str
    status: str
    started_at: datetime
    ended_at: datetime
    browser_mode: str
    dry_run: bool
    login_succeeded: bool
    restart_submitted: bool | None
    recovery_verified: bool
    public_ip_before: str | None
    public_ip_after: str | None
    ip_changed: bool | None
    failure_reason: str | None
