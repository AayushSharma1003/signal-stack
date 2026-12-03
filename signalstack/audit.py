"""Monthly Signal Stack audit (also used after a business-context change).

Checks every approved source and recommends additions / removals. Nothing is removed automatically:
the founder applies recommendations from the Source Manager (or `scripts/run.py --apply-audit`).

  dead        404/410 or 3+ consecutive failures
  blocked     robots.txt disallows it, or the site refuses bots (403)
  needs_js    page renders with JavaScript, no readable text
  inactive    feed / news watch with no new items in 30+ days
  duplicate   most of its items are duplicates of items from another source
  declining   it produces items, but few are relevant to the company any more
  off-profile the source's reason no longer fits the (possibly changed) business profile  [LLM reassessment]
  new         newly discovered candidate sources (re-runs discovery; results are 'proposed')
"""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from typing import Callable, Optional

from .db import AuditRun, Company, Record, Source, SourceCheck, get_session
from .llm import complete_json
from .profile import profile_text
from .textutil import clip

Log = Callable[[str], None]
WINDOW_DAYS = 30

REASSESS_PROMPT = """You maintain the intelligence-source list for {name}. The business profile may have changed.

CURRENT PROFILE:
{profile}
{change}
APPROVED SOURCES:
{sources}

For each source, decide whether it is still worth monitoring for THIS profile. "remove" only if it no longer
matches the company's customers, competitors, markets or regulators (e.g. a destination, product line or segment the
company has dropped). If kept, you may give an updated reason when the old one no longer describes why it matters.
Also list up to 6 gaps: topics/geographies/regulators/competitors in the profile that no source covers.

Return JSON: {{"sources": [{{"id": n, "verdict": "keep|remove", "reason": "max 25 words"}}],
"gaps": ["..."]}}"""


def _aware(dt: Optional[datetime]) -> Optional[datetime]:
    return None if dt is None else (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc))


def health_checks(company_id: int) -> list[dict]:
    """Deterministic health findings from crawl history."""
    now = datetime.now(timezone.utc)
    since = now - timedelta(days=WINDOW_DAYS)
    findings = []
    with get_session() as s:
        sources = s.query(Source).filter(Source.company_id == company_id, Source.status == "approved").all()
        checks = defaultdict(list)
        for c in s.query(SourceCheck).join(Source, Source.id == SourceCheck.source_id).filter(
                Source.company_id == company_id):
            checks[c.source_id].append(c)
        recs = defaultdict(list)
        for r in s.query(Record).filter(Record.company_id == company_id, Record.kind == "item"):
            recs[r.source_id].append(r)
        rec_source = {r.id: r.source_id for lst in recs.values() for r in lst}

        for src in sources:
            if src.source_type == "upload":
                if src.health == "awaiting_upload":
                    findings.append(dict(source_id=src.id, issue="awaiting_upload", action="upload",
                                         detail="Internal source proposed but no file uploaded yet."))
                continue
            hist = sorted(checks[src.id], key=lambda c: _aware(c.checked_at))
            last = hist[-1] if hist else None
            if not hist:
                findings.append(dict(source_id=src.id, issue="never_checked", action="crawl",
                                     detail="Approved but not crawled yet."))
                continue
            if last.status == "blocked_robots":
                findings.append(dict(source_id=src.id, issue="blocked", action="remove",
                                     detail="robots.txt disallows crawling; we do not bypass it."))
            elif last.http_status in (404, 410):
                findings.append(dict(source_id=src.id, issue="dead", action="remove",
                                     detail=f"HTTP {last.http_status} on last check."))
            elif last.http_status == 403:
                findings.append(dict(source_id=src.id, issue="blocked", action="replace",
                                     detail="Site refuses automated access (HTTP 403); find an alternative source."))
            elif last.status == "needs_js":
                findings.append(dict(source_id=src.id, issue="needs_js", action="replace",
                                     detail=clip(last.error or "", 160)))
            elif (src.consecutive_failures or 0) >= 3:
                findings.append(dict(source_id=src.id, issue="dead", action="remove",
                                     detail=f"{src.consecutive_failures} consecutive failed checks."))
            elif last.status == "error":
                findings.append(dict(source_id=src.id, issue="failing", action="watch",
                                     detail=clip(last.error or "", 160)))

            if src.source_type in ("rss", "news_query", "search_query") and last.status == "ok":
                newest = _aware(src.last_new_item_at)
                first = _aware(hist[0].checked_at)
                if (newest is None and first < since) or (newest is not None and newest < since):
                    findings.append(dict(source_id=src.id, issue="inactive", action="review",
                                         detail=f"No new items in {WINDOW_DAYS}+ days."))
                elif not recs[src.id] and len(hist) >= 1:
                    findings.append(dict(source_id=src.id, issue="empty", action="review",
                                         detail="Checked successfully but returned no items."))

            items = recs[src.id]
            if len(items) >= 5:
                dup_of = Counter(rec_source.get(r.duplicate_of_id) for r in items if r.duplicate_of_id)
                dup_of.pop(None, None)
                dup_of.pop(src.id, None)
                if dup_of:
                    other, n = dup_of.most_common(1)[0]
                    if n / len(items) >= 0.5:
                        findings.append(dict(source_id=src.id, issue="duplicate", action="merge",
                                             detail=f"{n}/{len(items)} items duplicate source #{other}."))
                judged = [r for r in items if r.passed_filter is not None]
                if len(judged) >= 5:
                    share = sum(1 for r in judged if r.passed_filter) / len(judged)
                    if share < 0.15:
                        runs = {r.crawl_run_id for r in judged}
                        issue = "declining_relevance" if len(runs) >= 2 else "low_relevance"
                        detail = f"Only {share:.0%} of its {len(judged)} items were relevant."
                        if "official" in (src.credibility_tier or ""):
                            action = "review"   # regulators publish on everything; a low hit-rate is normal
                            detail += " Official/regulator source: a low share of relevant items is normal; keep unless it stops publishing."
                        elif src.source_type in ("news_query", "search_query"):
                            action = "refine"   # the topic may matter; the query is too broad
                            detail += " Narrow the query (brand, category or geography terms) instead of dropping the topic."
                        elif len(runs) < 2:
                            action = "review"   # one crawl is not a trend
                            detail += " Only one crawl so far; re-check next cycle before removing."
                        else:
                            action = "remove"
                        findings.append(dict(source_id=src.id, issue=issue, action=action, detail=detail))
    return findings


def reassess(company_id: int, change_note: str = "", log: Log = print) -> dict:
    """LLM check of every approved source against the current profile (catches context changes)."""
    with get_session() as s:
        name = s.get(Company, company_id).name
        rows = [(x.id, x.category, x.name, x.reason) for x in
                s.query(Source).filter(Source.company_id == company_id, Source.status == "approved")]
    out = {"sources": [], "gaps": [], "batches": 0, "failed_batches": 0}
    change = f"\nWHAT CHANGED: {change_note}\n" if change_note else ""
    for i in range(0, len(rows), 25):
        out["batches"] += 1
        block = "\n".join(f"[{sid}] ({cat}) {clip(n, 80)} — reason: {clip(r, 160)}" for sid, cat, n, r in rows[i:i + 25])
        try:
            res = complete_json(REASSESS_PROMPT.format(name=name, profile=clip(profile_text(company_id), 6000),
                                                       change=change, sources=block),
                                purpose="audit:reassess", max_tokens=3000)
        except Exception as exc:
            log(f"  reassessment batch failed ({type(exc).__name__}: {str(exc)[:120]})")
            out["failed_batches"] += 1
            out.setdefault("errors", []).append(f"{type(exc).__name__}: {str(exc)[:200]}")
            continue
        valid = {r[0] for r in rows[i:i + 25]}
        for v in res.get("sources", []):
            try:
                sid = int(str(v.get("id")).strip("[]S#"))
            except ValueError:
                continue
            if sid in valid:
                out["sources"].append({"id": sid, "verdict": v.get("verdict", "keep"), "reason": v.get("reason", "")})
        out["gaps"] += [g for g in res.get("gaps", []) if isinstance(g, str)]
    return out


def run_audit(company_id: int, trigger: str = "manual", rediscover: bool = True, change_note: str = "",
              log: Log = print) -> int:
    with get_session() as s:
        run = AuditRun(company_id=company_id, trigger=trigger, status="running")
        s.add(run)
        s.flush()
        audit_id = run.id
        name = s.get(Company, company_id).name
    started = datetime.now(timezone.utc) - timedelta(seconds=1)
    errors = []
    log(f"Audit #{audit_id} for {name}: health checks")
    findings = health_checks(company_id)
    log(f"  {len(findings)} health findings")
    log("  reassessing sources against the current profile")
    re = reassess(company_id, change_note, log)
    new_sources = []
    if rediscover:
        log("  discovering new candidate sources")
        try:
            from .discovery import discover
            focus = "\n".join(([f"- Business context change: {change_note}"] if change_note else [])
                              + [f"- Coverage gap: {g}" for g in re["gaps"][:8]])
            discover(company_id, log=lambda m: None, focus=focus)
        except Exception as exc:
            errors.append(f"discovery: {type(exc).__name__}: {exc}"[:300])
            log(f"  discovery failed: {exc}")

    with get_session() as s:
        srcs = {x.id: x for x in s.query(Source).filter(Source.company_id == company_id)}
        for f in findings:
            src = srcs.get(f["source_id"])
            if src and f["issue"] in ("dead", "blocked", "needs_js", "inactive"):
                src.health = f["issue"]
        # by creation time, not id: SQLite reuses the ids of proposals that re-discovery replaced
        new_sources = [x for x in srcs.values() if x.status == "proposed" and x.created_at
                       and _aware(x.created_at) >= started]
        approved = [x for x in srcs.values() if x.status == "approved"]
        removals = [f for f in findings if f["action"] in ("remove", "merge")]
        off_profile = [v for v in re["sources"] if v["verdict"] == "remove"]
        updated_reasons = [v for v in re["sources"] if v["verdict"] == "keep" and v.get("reason")]

        md = [f"# Signal Stack Audit — {name}",
              f"_{datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')} · trigger: {trigger}_\n",
              f"**Approved sources:** {len(approved)} · **health findings:** {len(findings)} · "
              f"**recommended removals:** {len(removals) + len(off_profile)} · **new candidates:** {len(new_sources)}"]
        if change_note:
            md.append(f"\n**Business context change:** {change_note}")
        md.append("\n## 1. Source health")
        if findings:
            md.append("| Source | Issue | Recommended action | Detail |\n|---|---|---|---|")
            for f in sorted(findings, key=lambda f: f["action"]):
                src = srcs.get(f["source_id"])
                md.append(f"| #{f['source_id']} {clip(src.name if src else '', 60)} | {f['issue']} | {f['action']} | "
                          f"{f['detail'].replace('|', '/')} |")
        else:
            md.append("All approved sources were reachable and active.")
        md.append("\n## 2. Relevance to the current business profile")
        if off_profile:
            md.append("Sources that no longer fit the profile (recommend removal):")
            for v in off_profile:
                src = srcs.get(v["id"])
                md.append(f"- #{v['id']} {clip(src.name if src else '', 70)} — {v['reason']}")
        else:
            md.append("Every approved source still matches the profile.")
        if updated_reasons and change_note:
            health_act = {f["source_id"]: f["action"] for f in findings if f["action"] in ("remove", "replace", "merge")}
            md.append("\nKept, with an updated reason:")
            md += [f"- #{v['id']} {clip(srcs[v['id']].name, 70)} — {v['reason']}"
                   + (f" _(topic still fits, but health check says: {health_act[v['id']]} — see table)_"
                      if v["id"] in health_act else "")
                   for v in updated_reasons[:15] if v["id"] in srcs]
        if re["gaps"]:
            md.append("\nCoverage gaps (profile topics no source covers):")
            md += [f"- {g}" for g in re["gaps"][:8]]
        md.append("\n## 3. Newly discovered sources (proposed — approve in the Source Manager)")
        if new_sources:
            for x in new_sources[:25]:
                md.append(f"- #{x.id} [{x.category}] {clip(x.name, 70)} — {clip(x.reason, 160)}")
        else:
            md.append("No new sources discovered this month." if rediscover else "Re-discovery skipped.")
        if errors:
            md.append("\n## Errors\n" + "\n".join(f"- {e}" for e in errors))
        report = "\n".join(md)

        run = s.get(AuditRun, audit_id)
        run.report_md = report
        run.report_json = {"findings": findings, "reassessment": re, "new_source_ids": [x.id for x in new_sources],
                           "recommended_removals": [f["source_id"] for f in removals] + [v["id"] for v in off_profile]}
        if re["failed_batches"]:
            errors.append(f"reassessment: {re['failed_batches']}/{re['batches']} batches failed "
                          f"({'; '.join(re.get('errors', [])[:2])})"[:500])
        nothing_done = (re["batches"] and re["failed_batches"] == re["batches"]
                        and (not rediscover or any(e.startswith("discovery") for e in errors)))
        run.status = "failed" if nothing_done else ("partial" if errors else "success")
        run.error = "\n".join(errors) or None
        run.finished_at = datetime.now(timezone.utc)
    log(f"Audit #{audit_id} done: {len(findings)} findings, {len(off_profile)} off-profile, {len(new_sources)} new")
    return audit_id


def apply_audit(audit_id: int, remove: bool = True) -> int:
    """Founder accepts the audit's removal recommendations (sources marked 'removed', history kept)."""
    with get_session() as s:
        run = s.get(AuditRun, audit_id)
        ids = (run.report_json or {}).get("recommended_removals", []) if remove else []
        n = 0
        for sid in set(ids):
            src = s.get(Source, sid)
            if src and src.status == "approved":
                src.status = "removed"
                n += 1
        return n
