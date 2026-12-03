"""Jobs: weekly brief (crawl -> analyse -> brief) and monthly audit, with run logging and schedule checks.

The scheduler (GitHub Actions, hourly) calls run_due(): each company's own Settings decide when its brief
is due (brief day, time, time zone, monitoring frequency) and when its source audit is due.
Every run is logged in JobRun; failures are stored with the error and shown in the dashboard.
"""
from __future__ import annotations

import traceback
from datetime import datetime, timedelta, timezone
from typing import Callable, Optional
from zoneinfo import ZoneInfo

from .db import Company, JobRun, Source, get_session

Log = Callable[[str], None]
DAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]


def _job(company_id: Optional[int], job: str, trigger: str) -> int:
    with get_session() as s:
        r = JobRun(company_id=company_id, job=job, trigger=trigger, status="running")
        s.add(r)
        s.flush()
        return r.id


def _finish(job_id: int, status: str, detail: dict, error: Optional[str] = None) -> None:
    with get_session() as s:
        r = s.get(JobRun, job_id)
        r.status, r.detail, r.error = status, detail, error
        r.finished_at = datetime.now(timezone.utc)


def run_weekly(company_id: int, trigger: str = "manual", log: Log = print) -> int:
    """Check approved sources, collect, detect changes, analyse, rank, write and save the brief."""
    from .analysis import analyse
    from .brief import generate_brief
    from .crawler import crawl

    job_id = _job(company_id, "weekly_brief", trigger)
    detail: dict = {}
    try:
        run_id = crawl(company_id, trigger=trigger, log=log)
        detail["crawl_run_id"] = run_id
        try:
            detail["analysis"] = analyse(company_id, log=log)
        except Exception as exc:  # brief can still be produced from earlier signals
            detail["analysis_error"] = f"{type(exc).__name__}: {exc}"[:500]
            log(f"Analysis failed: {exc}")
        brief_id = generate_brief(company_id, crawl_run_id=run_id, log=log)
        detail["brief_id"] = brief_id
        status = "partial" if "analysis_error" in detail else "success"
        _finish(job_id, status, detail, detail.get("analysis_error"))
    except Exception as exc:
        _finish(job_id, "failed", detail, f"{type(exc).__name__}: {exc}\n{traceback.format_exc()[-1500:]}")
        log(f"Weekly job FAILED: {exc}")
    return job_id


def _audit_status(audit_id: int) -> tuple[str, Optional[str]]:
    """The job inherits the audit's own outcome (success / partial / failed) and error text."""
    from .db import AuditRun

    with get_session() as s:
        a = s.get(AuditRun, audit_id)
        return (a.status if a.status in ("success", "partial", "failed") else "success"), a.error


def run_monthly_audit(company_id: int, trigger: str = "manual", log: Log = print) -> int:
    from .audit import run_audit

    job_id = _job(company_id, "monthly_audit", trigger)
    try:
        audit_id = run_audit(company_id, trigger=trigger, log=log)
        status, err = _audit_status(audit_id)
        _finish(job_id, status, {"audit_id": audit_id}, err)
    except Exception as exc:
        _finish(job_id, "failed", {}, f"{type(exc).__name__}: {exc}\n{traceback.format_exc()[-1500:]}")
        log(f"Audit job FAILED: {exc}")
    return job_id


def context_change(company_id: int, note: str, log: Log = print) -> int:
    """After the founder edits the profile: reassess sources, find new ones, explain what changed."""
    from .audit import run_audit

    job_id = _job(company_id, "context_change", "manual")
    try:
        audit_id = run_audit(company_id, trigger="context_change", change_note=note, log=log)
        status, err = _audit_status(audit_id)
        _finish(job_id, status, {"audit_id": audit_id, "note": note}, err)
    except Exception as exc:
        _finish(job_id, "failed", {"note": note}, f"{type(exc).__name__}: {exc}")
        log(f"Context-change job FAILED: {exc}")
    return job_id


# ---------------------------------------------------------------------------
# Schedule
# ---------------------------------------------------------------------------

def _last(company_id: int, job: str) -> Optional[datetime]:
    with get_session() as s:
        r = (s.query(JobRun).filter(JobRun.company_id == company_id, JobRun.job == job,
                                    JobRun.status.in_(("success", "partial")))
             .order_by(JobRun.started_at.desc()).first())
    if r is None:
        return None
    return r.started_at if r.started_at.tzinfo else r.started_at.replace(tzinfo=timezone.utc)


def weekly_due(settings: dict, last: Optional[datetime], now: datetime) -> bool:
    tz = ZoneInfo(settings.get("timezone") or "Asia/Kolkata")
    local = now.astimezone(tz)
    hh, mm = (int(x) for x in (settings.get("brief_time") or "08:00").split(":"))
    freq = settings.get("monitoring_frequency", "weekly")
    if freq == "daily":
        slot = local.replace(hour=hh, minute=mm, second=0, microsecond=0)
        if slot > local:
            slot -= timedelta(days=1)
    else:
        day = DAYS.index((settings.get("brief_day") or "monday").lower())
        slot = (local - timedelta(days=(local.weekday() - day) % 7)).replace(hour=hh, minute=mm, second=0,
                                                                             microsecond=0)
        if slot > local:
            slot -= timedelta(days=7)
    return last is None or last < slot.astimezone(timezone.utc)


def audit_due(settings: dict, last: Optional[datetime], now: datetime) -> bool:
    days = {"weekly": 7, "monthly": 30, "quarterly": 90}.get(settings.get("source_refresh_frequency", "monthly"), 30)
    if settings.get("monthly_audit_enabled") is False:
        return False
    return last is None or now - last >= timedelta(days=days)


def run_due(log: Log = print, dry_run: bool = False) -> list[str]:
    """Called by the scheduler every hour. Runs whatever is due, for every monitored company."""
    now = datetime.now(timezone.utc)
    ran = []
    with get_session() as s:
        companies = [(c.id, c.name, dict(c.settings or {})) for c in s.query(Company)
                     if s.query(Source).filter(Source.company_id == c.id, Source.status == "approved").count()]
    for cid, name, st in companies:
        if weekly_due(st, _last(cid, "weekly_brief"), now):
            ran.append(f"weekly_brief:{name}")
            if not dry_run:
                run_weekly(cid, trigger="scheduled", log=log)
        if audit_due(st, _last(cid, "monthly_audit"), now):
            ran.append(f"monthly_audit:{name}")
            if not dry_run:
                run_monthly_audit(cid, trigger="scheduled", log=log)
    log(f"Scheduler tick {now.isoformat(timespec='minutes')}: {ran or 'nothing due'}")
    return ran
