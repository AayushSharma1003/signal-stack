"""Run jobs manually or from the scheduler.

  python -m scripts.run --due                                  (scheduler tick: run whatever is due)
  python -m scripts.run --due --dry-run                        (show what is due without running)
  python -m scripts.run --weekly --name "MeetUniversity"       (manual brief: crawl -> analyse -> brief)
  python -m scripts.run --audit --name "MeetUniversity"        (manual monthly source audit)
  python -m scripts.run --context --name "X" --note "..."      (reassess stack after a business change)
  python -m scripts.run --apply-audit 3                        (accept audit #3's removal recommendations)
  python -m scripts.run --jobs                                 (recent job history incl. failures)
"""
import argparse
import sys

from signalstack.db import AuditRun, Company, JobRun, get_session, init_db
from signalstack.pipeline import context_change, run_due, run_monthly_audit, run_weekly


def _cid(name: str) -> int:
    with get_session() as s:
        c = s.query(Company).filter(Company.name == name).first()
        if not c:
            raise SystemExit(f"Company '{name}' not found.")
        return c.id


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--name")
    ap.add_argument("--due", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--weekly", action="store_true")
    ap.add_argument("--audit", action="store_true")
    ap.add_argument("--context", action="store_true")
    ap.add_argument("--note", default="")
    ap.add_argument("--apply-audit", type=int)
    ap.add_argument("--jobs", action="store_true")
    args = ap.parse_args()
    init_db()

    if args.due:
        try:
            run_due(dry_run=args.dry_run)
        except Exception as exc:  # make scheduler crashes visible in the dashboard, then fail the CI run
            with get_session() as s:
                s.add(JobRun(company_id=None, job="scheduler", trigger="scheduled", status="failed",
                             error=f"{type(exc).__name__}: {exc}"[:2000]))
            raise
    elif args.weekly:
        run_weekly(_cid(args.name))
    elif args.audit:
        jid = run_monthly_audit(_cid(args.name))
        with get_session() as s:
            a = s.query(AuditRun).order_by(AuditRun.id.desc()).first()
            print("\n" + (a.report_md or ""))
    elif args.context:
        if not args.note:
            raise SystemExit("--note is required: describe what changed in the business.")
        context_change(_cid(args.name), args.note)
        with get_session() as s:
            a = s.query(AuditRun).order_by(AuditRun.id.desc()).first()
            print("\n" + (a.report_md or ""))
    elif args.apply_audit:
        from signalstack.audit import apply_audit
        print(f"Removed {apply_audit(args.apply_audit)} sources (kept in history as 'removed').")
    elif args.jobs:
        with get_session() as s:
            names = {c.id: c.name for c in s.query(Company)}
            for j in s.query(JobRun).order_by(JobRun.id.desc()).limit(25):
                print(f"#{j.id} {j.started_at:%Y-%m-%d %H:%M} {names.get(j.company_id, '-'):<16} {j.job:<14} "
                      f"{j.trigger:<9} {j.status:<8} {(j.error or '').splitlines()[0][:80] if j.error else ''}")
    else:
        ap.print_help()
        sys.exit(1)


if __name__ == "__main__":
    main()
