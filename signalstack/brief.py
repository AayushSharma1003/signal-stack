"""Monday Morning Brief: ranked signals -> 10-section executive report with numbered evidence citations.

Design
  - Sections 2-4 (customers / competitors / market) are rendered straight from stored signals: the fact, its
    evidence numbers, then the analysis, clearly labelled. Nothing new is written there by the model.
  - The model writes only the editorial layer (executive summary, opportunities, risks, actions, watch list),
    must cite signal ids, and every figure it writes is checked against the facts of the signals it cites.
    If the model call fails, a deterministic version is built from the signals, so the scheduler still delivers.
  - Empty categories say so. Every citation [n] resolves to the Source Appendix: publisher, link, published
    date, discovered date, evidence snippet and verification status.
"""
from __future__ import annotations

import html
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Optional

from .db import (Brief, BriefAction, Company, Competitor, CrawlRun, Record, Signal, Source, SourceCheck,
                 get_session)
from .llm import complete_json
from .profile import profile_text
from .ranking import unsupported_figures
from .textutil import clip, domain_of

Log = Callable[[str], None]
REPORT_DIR = Path("reports")
MAX_PER_SECTION = 6
VERIFICATION_LABEL = {"verified_primary": "Verified (official / first-party source)",
                      "corroborated": "Corroborated (2+ independent publishers)",
                      "single_source": "Single source — not yet corroborated",
                      "unverified": "Unverified community claim"}

EDITOR_PROMPT = """You are the chief of staff writing the editorial parts of {name}'s Monday Morning Brief ({date}).

COMPANY PROFILE:
{profile}

THIS WEEK'S RANKED SIGNALS (facts are verified against sources; analysis is our interpretation):
{signals}

Write ONLY from these signals. Do not add facts, numbers or dates that are not in the FACT lines. Cite signal ids.

Return JSON:
{{"executive_summary": [{{"signal_ids": [one id, or two only if they are the same development], "text": "one or two
   sentences: what happened and what it means for {name}"}}]  (EXACTLY 5 separate items, one development each,
   most important first; fewer only if fewer signals exist. Never combine several developments into one item.),
 "opportunities": [{{"signal_ids": [ids], "opportunity": "...", "impact": "...", "next_step": "...",
   "priority": "high|medium|low"}}]  (3 or more ONLY if the signals genuinely support them),
 "risks": [{{"signal_ids": [ids], "risk": "...", "possible_impact": "...", "urgency": "high|medium|low"}}],
 "actions": [{{"signal_ids": [ids], "action": "specific action for this week", "reason": "...",
   "owner": "role", "priority": "high|medium|low"}}]  (3-6, most important first),
 "watch": [{{"signal_ids": [ids], "what_to_watch": "early development and what would make it important"}}]}}"""


# ---------------------------------------------------------------------------
# Data
# ---------------------------------------------------------------------------

def _select_signals(s, company_id: int, max_age_days: int) -> list[Signal]:
    """Signals not yet reported in an earlier brief whose evidence is reasonably fresh."""
    reported = set()
    for b in s.query(Brief).filter(Brief.company_id == company_id):
        reported.update((b.content_json or {}).get("signal_ids", []))
    cutoff = datetime.now(timezone.utc) - timedelta(days=max_age_days)
    out = []
    for sig in s.query(Signal).filter(Signal.company_id == company_id).order_by(Signal.score.desc()):
        if sig.id in reported:
            continue
        rec = s.get(Record, sig.record_id)
        when = rec.published_at or rec.discovered_at if rec else None
        if when is not None and (when if when.tzinfo else when.replace(tzinfo=timezone.utc)) < cutoff:
            continue
        out.append(sig)
    return out


class Citations:
    """Numbers each evidence record once, in order of first citation."""

    def __init__(self, s):
        self.s, self.order, self.num = s, [], {}

    def for_signal(self, sig: Signal) -> str:
        nums = []
        for rid in [sig.record_id] + (sig.corroborating_record_ids or []):
            if rid not in self.num:
                self.num[rid] = len(self.order) + 1
                self.order.append((rid, sig))
            nums.append(self.num[rid])
        return "".join(f"[{n}]" for n in nums)

    def for_ids(self, ids: list[int], by_id: dict[int, Signal]) -> str:
        return "".join(self.for_signal(by_id[i]) for i in ids if i in by_id)


# ---------------------------------------------------------------------------
# Editorial layer (LLM, validated) with deterministic fallback
# ---------------------------------------------------------------------------

def _signal_block(sig: Signal, comp: dict[int, str]) -> str:
    who = f" | competitor: {comp[sig.competitor_id]}" if sig.competitor_id in comp else ""
    return (f"[S{sig.id}] score {sig.score:.2f} | {sig.signal_type} | {sig.category}{who} | "
            f"{VERIFICATION_LABEL[sig.verification_status]}\n  TITLE: {sig.title}\n  FACT: {sig.what_happened}\n"
            f"  ANALYSIS: {clip(sig.why_it_matters, 350)}\n  SUGGESTED ACTION: {sig.recommended_action or '-'}")


def _clean_items(items, by_id: dict[int, Signal], text_keys: tuple) -> list[dict]:
    out = []
    for it in items or []:
        if not isinstance(it, dict):
            continue
        ids = []
        for x in it.get("signal_ids", []):
            m = re.search(r"\d+", str(x))
            if m and int(m.group()) in by_id and int(m.group()) not in ids:
                ids.append(int(m.group()))
        if not ids:
            continue  # uncited editorial claims are not allowed
        facts = " ".join(f"{by_id[i].what_happened} {by_id[i].title}" for i in ids)
        text = " ".join(str(it.get(k) or "") for k in text_keys)
        it["signal_ids"] = ids
        it["unsupported_figures"] = unsupported_figures(text, facts)
        out.append(it)
    return out


def _fallback(signals: list[Signal]) -> dict:
    top = signals[:5]
    return {
        "executive_summary": [{"signal_ids": [x.id], "text": f"{x.title}. {x.what_happened}"} for x in top],
        "opportunities": [{"signal_ids": [x.id], "opportunity": x.title, "impact": clip(x.why_it_matters, 200),
                           "next_step": x.recommended_action or "-", "priority": _prio(x.score)}
                          for x in signals if x.signal_type == "opportunity"][:5],
        "risks": [{"signal_ids": [x.id], "risk": x.title, "possible_impact": clip(x.why_it_matters, 200),
                   "urgency": _prio(x.urgency)} for x in signals if x.signal_type == "threat"][:5],
        "actions": [{"signal_ids": [x.id], "action": x.recommended_action, "reason": x.title,
                     "owner": (x.recommended_action or "Leadership").split(":")[0][:60], "priority": _prio(x.score)}
                    for x in top if x.recommended_action],
        "watch": [{"signal_ids": [x.id], "what_to_watch": f"{x.title} — {VERIFICATION_LABEL[x.verification_status]}"}
                  for x in signals[5:] if x.evidence_strength < 0.6][:5],
        "_fallback": True,
    }


def _prio(v: float) -> str:
    return "high" if v >= 0.75 else ("medium" if v >= 0.5 else "low")


def editorial(company_id: int, name: str, signals: list[Signal], comp: dict[int, str], log: Log) -> dict:
    if not signals:
        return {k: [] for k in ("executive_summary", "opportunities", "risks", "actions", "watch")}
    by_id = {x.id: x for x in signals}
    try:
        out = complete_json(EDITOR_PROMPT.format(
            name=name, date=datetime.now(timezone.utc).date().isoformat(),
            profile=clip(profile_text(company_id, include_interview=False), 3500),
            signals="\n\n".join(_signal_block(x, comp) for x in signals[:25])), purpose="brief:editorial",
            max_tokens=4500)
    except Exception as exc:
        log(f"  editorial model call failed ({type(exc).__name__}); using deterministic brief")
        return _fallback(signals)
    keys = {"executive_summary": ("text",), "opportunities": ("opportunity", "impact", "next_step"),
            "risks": ("risk", "possible_impact"), "actions": ("action", "reason"), "watch": ("what_to_watch",)}
    result = {k: _clean_items(out.get(k), by_id, v) for k, v in keys.items()}
    # Executive summary = 5 distinct developments. Drop items that bundle many signals; top up from the ranking.
    summary = [it for it in result["executive_summary"] if len(it["signal_ids"]) <= 2][:5]
    covered = {i for it in summary for i in it["signal_ids"]}
    for sig in signals:
        if len(summary) >= min(5, len(signals)):
            break
        if sig.id not in covered:
            summary.append({"signal_ids": [sig.id], "text": f"{sig.title}. {sig.what_happened}",
                            "unsupported_figures": [], "filled_from_ranking": True})
            covered.add(sig.id)
    if len(summary) < len(result["executive_summary"]) or any(i.get("filled_from_ranking") for i in summary):
        log("  executive summary normalised to one development per item")
    result["executive_summary"] = summary
    if not summary:
        log("  model returned no cited summary; using deterministic brief")
        return _fallback(signals)
    return result


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------

def _flag(it: dict) -> str:
    figs = it.get("unsupported_figures") or []
    return f" _(check: {', '.join(figs)} not found in cited facts)_" if figs else ""


def _signal_md(sig: Signal, cites: Citations, comp: dict[int, str]) -> str:
    who = f"**{comp[sig.competitor_id]}** — " if sig.competitor_id in comp else ""
    when = f" ({sig.event_date})" if sig.event_date else ""
    return (f"#### {who}{sig.title}\n"
            f"- **What happened{when}:** {sig.what_happened} {cites.for_signal(sig)}\n"
            f"- **Verification:** {VERIFICATION_LABEL[sig.verification_status]} · "
            f"**Type:** {sig.signal_type} · **Area:** {sig.business_area}\n"
            f"- **Why it matters (analysis):** {sig.why_it_matters}\n"
            f"- **Implication / next step:** {sig.recommended_action or '—'}\n"
            f"- **Scores:** relevance {sig.relevance:.2f} · impact {sig.impact:.2f} · urgency {sig.urgency:.2f} · "
            f"source reliability {sig.source_reliability:.2f} · evidence strength {sig.evidence_strength:.2f} · "
            f"recency {sig.recency:.2f} · novelty {sig.novelty:.2f} → **{sig.score:.2f}**\n"
            f"- _Why ranked:_ {clip(_tidy_reason(sig.rank_reason), 400)}\n")


def _tidy_reason(text: str) -> str:
    return re.sub(r"Reviewer \((\w+)\): (?:None|null|none|N/A)\.?", r"Reviewer (\1): no issues.", text or "")


def generate_brief(company_id: int, crawl_run_id: Optional[int] = None, max_age_days: int = 45,
                   log: Log = print) -> int:
    now = datetime.now(timezone.utc)
    with get_session() as s:
        company = s.get(Company, company_id)
        name = company.name
        comp = {c.id: c.name for c in s.query(Competitor).filter(Competitor.company_id == company_id)}
        signals = _select_signals(s, company_id, max_age_days)
        run = (s.get(CrawlRun, crawl_run_id) if crawl_run_id else
               s.query(CrawlRun).filter(CrawlRun.company_id == company_id).order_by(CrawlRun.id.desc()).first())
        prev = s.query(Brief).filter(Brief.company_id == company_id).order_by(Brief.id.desc()).first()
        period_start = prev.created_at if prev else (run.started_at - timedelta(days=30) if run else now - timedelta(days=30))
        n_sources = s.query(Source).filter(Source.company_id == company_id, Source.status == "approved").count()
        n_records = s.query(Record).filter(Record.company_id == company_id).count()
        n_relevant = s.query(Record).filter(Record.company_id == company_id, Record.passed_filter.is_(True)).count()
        failed = []
        if run:
            for chk, src in (s.query(SourceCheck, Source).join(Source, Source.id == SourceCheck.source_id)
                             .filter(SourceCheck.crawl_run_id == run.id)):
                if chk.status not in ("ok", "not_modified"):
                    failed.append(f"{src.name} ({chk.status}{': ' + clip(chk.error, 60) if chk.error else ''})")
        page_sources = s.query(Source).filter(Source.company_id == company_id, Source.status == "approved",
                                              Source.source_type == "page", Source.category == "competitors").all()
        changes = s.query(Record).filter(Record.company_id == company_id, Record.kind == "change",
                                         Record.discovered_at >= period_start).count()
        internal = s.query(Record).filter(Record.company_id == company_id, Record.category == "internal").count()

    log(f"Brief for {name}: {len(signals)} unreported signals")
    ed = editorial(company_id, name, signals, comp, log)

    with get_session() as s:
        by_id = {x.id: s.get(Signal, x.id) for x in signals}
        signals = [by_id[x.id] for x in signals]
        cites = Citations(s)
        md = [f"# Monday Morning Brief — {name}",
              f"_Week of {now.date().isoformat()} · generated {now.strftime('%Y-%m-%d %H:%M UTC')} · "
              f"period since {period_start.date().isoformat()}_\n",
              f"**Coverage:** {n_sources} approved sources monitored · {n_records} records collected to date · "
              f"{n_relevant} judged relevant · {len(signals)} new ranked signals in this brief."
              + (f" Latest crawl: run #{run.id} ({run.status})." if run else " No crawl has run yet."),
              "\n> **How to read this brief.** \"What happened\" lines are facts taken from the cited sources "
              "(numbers in brackets link to the Source Appendix). \"Why it matters\" lines are our analysis. "
              "Source reliability, evidence strength and strategic relevance are scored separately; an AI judgement "
              "is never treated as proof.\n"]
        if ed.get("_fallback"):
            md.append("> _Note: the editorial model was unavailable for this run; sections 1 and 6-9 were "
                      "assembled directly from the ranked signals._\n")

        # 1. Executive summary
        md.append("## 1. Executive Summary")
        if ed["executive_summary"]:
            for i, it in enumerate(ed["executive_summary"], 1):
                md.append(f"{i}. {it['text']} {cites.for_ids(it['signal_ids'], by_id)}{_flag(it)}")
        else:
            md.append("No significant developments were detected in this period. Nothing has been added to fill space.")

        # 2-4. Category sections, straight from signals
        sections = [("2. Customer Signals", "customers",
                     "No meaningful customer developments this week (no new complaints, needs or sentiment shifts "
                     "found in monitored communities and reviews)."),
                    ("3. Competitor Intelligence", "competitors", None),
                    ("4. Market Intelligence", "market",
                     "No meaningful regulatory, industry, economic or technology developments this week.")]
        for title, cat, empty in sections:
            md.append(f"\n## {title}")
            rows = [x for x in signals if x.category == cat]
            if cat == "competitors":
                moved = {x.competitor_id for x in rows if x.competitor_id}
                quiet = [n for cid, n in comp.items() if cid not in moved]
                if rows:
                    md += [_signal_md(x, cites, comp) for x in rows[:MAX_PER_SECTION]]
                else:
                    md.append("No meaningful competitor moves were detected this week.")
                md.append(f"\n_Monitoring status:_ {len(page_sources)} competitor pages are snapshotted for change "
                          f"detection (pricing, offers, news); {changes} page change(s) detected this period."
                          + (f" No notable moves found for: {', '.join(quiet)}." if quiet else ""))
            elif rows:
                md += [_signal_md(x, cites, comp) for x in rows[:MAX_PER_SECTION]]
                if len(rows) > MAX_PER_SECTION:
                    md.append(f"_{len(rows) - MAX_PER_SECTION} lower-ranked {cat} signals are in the Intelligence Feed._")
            else:
                md.append(empty)

        # 5. Internal
        md.append("\n## 5. Internal Business Intelligence")
        int_rows = [x for x in signals if x.category == "internal"]
        if int_rows:
            md += [_signal_md(x, cites, comp) for x in int_rows[:MAX_PER_SECTION]]
        elif internal:
            md.append("Internal records were ingested but produced no significant new patterns this week.")
        else:
            md.append("No internal data has been uploaded yet, so objections, lost-deal reasons, product requests "
                      "and sales patterns cannot be reported. Upload CRM exports, call notes or feedback (CSV, Excel, "
                      "PDF or text) in the Signal Stack → Internal tab.")

        # 6. Opportunities
        md.append("\n## 6. Opportunities Identified")
        if ed["opportunities"]:
            for it in ed["opportunities"]:
                md.append(f"- **{it.get('opportunity')}** ({it.get('priority', 'medium')} priority) "
                          f"{cites.for_ids(it['signal_ids'], by_id)}\n  - Impact: {it.get('impact')}\n"
                          f"  - Next step: {it.get('next_step')}{_flag(it)}")
            if len(ed["opportunities"]) < 3:
                md.append(f"\n_Only {len(ed['opportunities'])} opportunity(ies) are supported by this week's "
                          "evidence; none have been invented to reach three._")
        else:
            md.append("No evidence-backed opportunities this week.")

        # 7. Risks
        md.append("\n## 7. Risks & Threats")
        if ed["risks"]:
            for it in ed["risks"]:
                md.append(f"- **{it.get('risk')}** — urgency {it.get('urgency', 'medium')} "
                          f"{cites.for_ids(it['signal_ids'], by_id)}\n  - Possible impact: {it.get('possible_impact')}"
                          f"{_flag(it)}")
        else:
            md.append("No significant new risks detected this week.")

        # 8. Actions
        md.append("\n## 8. Recommended Actions for This Week")
        actions = ed["actions"]
        if actions:
            md.append("| # | Priority | Action | Owner | Reason | Evidence |\n|---|---|---|---|---|---|")
            for i, it in enumerate(actions, 1):
                md.append(f"| {i} | {it.get('priority', 'medium')} | {_cell(it.get('action'))} | "
                          f"{_cell(it.get('owner'))} | {_cell(it.get('reason'))} | "
                          f"{cites.for_ids(it['signal_ids'], by_id)} |")
        else:
            md.append("No actions recommended this week.")

        # 9. Watch
        md.append("\n## 9. What We Should Watch")
        if ed["watch"]:
            for it in ed["watch"]:
                md.append(f"- {it.get('what_to_watch')} {cites.for_ids(it['signal_ids'], by_id)}")
        else:
            md.append("Nothing flagged for watching beyond the signals above.")
        if failed:
            md.append(f"\n_Source health:_ {len(failed)} source(s) failed in the latest crawl and will be reviewed "
                      f"in the monthly audit: " + "; ".join(failed[:8]) + ".")

        # 10. Appendix
        md.append("\n## 10. Source Appendix")
        md.append("| # | Source | Title / link | Published | Discovered | Evidence snippet | Verification |\n"
                  "|---|---|---|---|---|---|---|")
        appendix = []
        for n, (rid, sig) in enumerate(cites.order, 1):
            rec = s.get(Record, rid)
            src = s.get(Source, rec.source_id)
            pub = rec.published_at.date().isoformat() if rec.published_at else "not stated"
            disc = rec.discovered_at.date().isoformat() if rec.discovered_at else "—"
            label = f"{VERIFICATION_LABEL[sig.verification_status]}; source tier: {src.credibility_tier or '—'}"
            md.append(f"| {n} | {_cell(rec.publisher or domain_of(rec.url))} | [{_cell(clip(rec.title, 90))}]({rec.url}) "
                      f"| {pub} | {disc} | {_cell(clip(rec.snippet, 220))} | {_cell(label)} |")
            appendix.append(dict(n=n, record_id=rid, signal_id=sig.id, url=rec.url, publisher=rec.publisher,
                                 title=rec.title, published=pub, discovered=disc, via=src.name,
                                 verification=sig.verification_status))
        if not appendix:
            md.append("| — | — | No developments cited | — | — | — | — |")
        md.append(f"\n_Generated by Signal Stack. Every development above links to its original source; "
                  f"interpretation is labelled as analysis._")
        content = "\n".join(md)

        brief = Brief(company_id=company_id, crawl_run_id=run.id if run else None, period_start=period_start,
                      period_end=now, content_md=content,
                      content_json={"signal_ids": [x.id for x in signals], "editorial": ed, "appendix": appendix,
                                    "failed_sources": failed, "fallback": bool(ed.get("_fallback"))})
        s.add(brief)
        s.flush()
        for it in actions:
            s.add(BriefAction(brief_id=brief.id, action=str(it.get("action") or "")[:2000],
                              reason=str(it.get("reason") or "")[:2000], owner=str(it.get("owner") or "Leadership")[:100],
                              priority=(it.get("priority") or "medium")[:10], signal_ids=it["signal_ids"]))
        brief_id = brief.id
    path = export(brief_id)
    log(f"Brief #{brief_id} saved: {path} (+ .html)")
    return brief_id


def _cell(v) -> str:
    return str(v or "").replace("|", "/").replace("\n", " ")


# ---------------------------------------------------------------------------
# Export
# ---------------------------------------------------------------------------

def to_html(md_text: str, title: str) -> str:
    try:
        import markdown
        body = markdown.markdown(md_text, extensions=["tables"])
    except ImportError:
        body = f"<pre>{html.escape(md_text)}</pre>"
    body = re.sub(r'<a href="', '<a target="_blank" rel="noopener" href="', body)
    return f"""<!DOCTYPE html><html><head><meta charset="utf-8"><title>{html.escape(title)}</title>
<style>body{{font-family:-apple-system,Segoe UI,Roboto,sans-serif;max-width:980px;margin:32px auto;padding:0 20px;
color:#1d1d1f;line-height:1.55}}h1{{border-bottom:3px solid #1d1d1f;padding-bottom:8px}}h2{{margin-top:36px;
border-bottom:1px solid #ddd;padding-bottom:4px}}h4{{margin-bottom:4px}}blockquote{{background:#f5f5f7;margin:0;
padding:10px 16px;border-left:4px solid #888}}table{{border-collapse:collapse;font-size:13px;width:100%}}
td,th{{border:1px solid #ddd;padding:6px;vertical-align:top}}th{{background:#f5f5f7}}code{{background:#f5f5f7}}
</style></head><body>{body}</body></html>"""


def export(brief_id: int) -> Path:
    with get_session() as s:
        b = s.get(Brief, brief_id)
        name = s.get(Company, b.company_id).name
        md_text, stamp = b.content_md, b.created_at.strftime("%Y-%m-%d")
    REPORT_DIR.mkdir(exist_ok=True)
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    path = REPORT_DIR / f"{slug}_brief_{stamp}_{brief_id}.md"
    path.write_text(md_text, encoding="utf-8")
    path.with_suffix(".html").write_text(to_html(md_text, f"Monday Brief — {name} — {stamp}"), encoding="utf-8")
    return path
