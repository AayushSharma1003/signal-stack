"""Analysis: collected records -> relevant records -> ranked signals.

Stage 1  Triage (fast model, batched): every new record is judged relevant / not relevant to THIS company,
         with a 0-1 relevance and a short reason. Irrelevant records stay in the database (counted in the brief).
Stage 2  Synthesis (main model, per category / competitor): relevant records become signals. One signal can
         cite several records (the same development reported by several outlets = corroboration).
         Facts ("what happened") and interpretation ("why it matters", action) are separate fields.
Stage 4  Reviewer: a separate sceptical LLM pass keeps / revises / drops each new signal (reason logged).
Stage 3  Validation + scoring (deterministic, ranking.py): record ids must exist, figures in the fact
         statement must appear in the evidence, verification status / evidence strength / source reliability /
         recency / novelty are computed from the evidence, not from the model.
"""
from __future__ import annotations

import re
import time
from collections import defaultdict
from datetime import datetime, timezone
from typing import Callable, Optional

from .db import Competitor, Record, Signal, Source, get_session
from .llm import complete_json
from .profile import profile_text
from .ranking import (count_publishers, novelty_score, rank_reason, recency_score, tokens, total_score, unsupported_figures,
                      verification_status, evidence_strength, jaccard)
from .textutil import clip, domain_of

Log = Callable[[str], None]

TRIAGE_BATCH = 30
SYNTH_BATCH = 18
RELEVANCE_THRESHOLD = 0.5
BUSINESS_AREAS = ["Product & Services", "Pricing", "Sales & Marketing", "Partnerships", "Regulatory & Compliance",
                  "Operations", "Customer Experience", "Strategy & Expansion", "Talent"]

TRIAGE_PROMPT = """You screen collected items for {name}'s weekly intelligence brief.

COMPANY PROFILE (what matters to them):
{profile}

ITEMS:
{items}

For EVERY item decide if it is relevant to {name}'s business decisions (its customers, competitors, markets,
regulators, partners, pricing or operations). Be strict: generic news about countries, sectors, product
categories or customer types the company does not serve is NOT relevant. Community posts (Reddit, Quora, forums) are relevant if they show real customer pain
points in the company's segment.
Score 0.3 or lower:
- evergreen guides, listicles, "top X", "how to", "everything about", cost explainers and SEO articles that do not
  report a new, dated development (they are not news);
- rules, schemes or programmes for customer types, products or geographies the company does not serve, unless the
  item says they affect the company's own customers or categories;
- community posts or pages that are site chrome (help centres, language pages, ad pixels, login or home pages);
- routine content posts by competitors (unless they announce a product, price, partnership, office, funding or
  hiring change).

Return JSON: {{"items": [{{"id": <item id>, "relevance": 0.0-1.0, "reason": "max 12 words"}}]}}"""

SYNTH_PROMPT = """You are the analyst writing signals for {name}'s Monday Morning Brief. Today is {today}.

COMPANY PROFILE:
{profile}

{focus}
EVIDENCE RECORDS (only these may be used):
{records}

Turn the records into signals: developments that should change what {name} does. Merge records ONLY when they
report the SAME specific development (same actor AND same rule, announcement or event, e.g. two outlets on one
earnings report). Never bundle different countries, companies or events into a broad theme: a regulator's new rule
and a competitor's price cut are two signals. Skip records that add nothing decision-relevant.

Rules:
- "what_happened": facts ONLY, as stated in the records (who, what, when). No interpretation, no numbers or dates
  that are not written in the cited records. Attribute every fact: "<Publisher> reports ..." for articles;
  "A user on <site> reports ..." ONLY for community posts (Reddit, Quora, forums).
- Do not stretch a record to fit the company: if it concerns a different customer type, product category or
  geography than the ones in the profile, it is NOT a signal for {name}.
- Check who a rule, scheme, offer or permit actually covers (the type, purpose and eligible group named in the
  record). If it covers a different group than {name}'s customers (e.g. a tourist or short-stay visa when the
  customers are students, or a rule for business borrowers when the customers are consumers), it is NOT a signal. A general consumer preference voiced in
  community posts is not a company-specific incident unless the posts name {name} or its products. Never turn an evergreen guide or listicle into
  a "trend"; a trend needs dated evidence of change.
- Records titled "[SAMPLE DATA]" are synthetic demo uploads: start what_happened with "Sample internal data
  shows ..." and say in why_it_matters that the finding must be confirmed on real data.
- A competitor's routine blog or news-content posting is not a signal. Competitor signals are product, pricing,
  partnership, office, funding, leadership, hiring or legal moves.
- If a record mentions an end date or deadline, put it in what_happened and reason about it (e.g. an expiring
  programme is a risk, not an opportunity).
- "why_it_matters": your interpretation for {name} specifically (link it to their segments, destinations,
  revenue lines, competitors or risks from the profile). This is analysis, so say how sure you are.
- "recommended_action": one concrete next step with an owner role ("<Role>: ..."), proportionate to the
  evidence: thin or unverified evidence calls for validation or monitoring, not a major commitment.
- relevance / impact / urgency: integers 1-5, each with a short reason. Use the full scale and be sparing with 5.
  Urgency 5 = a decision or deadline within ~2 weeks; 4 = this month; 3 = this quarter; 2 = monitor; 1 = background.
  Impact 5 = could move a core revenue line by itself.
- signal_type: "opportunity", "threat" or "neutral".
- business_area: one of {areas}.

Return JSON: {{"signals": [{{"record_ids": [ids], "title": "max 12 words", "what_happened": "...",
"event_date": "YYYY-MM-DD or null", "why_it_matters": "...", "business_area": "...", "signal_type": "...",
"recommended_action": "...", "relevance": n, "relevance_reason": "...", "impact": n, "impact_reason": "...",
"urgency": n, "urgency_reason": "..."}}]}}"""


def _profile(company_id: int, limit: int = 6000) -> str:
    return clip(profile_text(company_id, include_interview=False), limit)


# ---------------------------------------------------------------------------
# Stage 1: triage
# ---------------------------------------------------------------------------

def triage(company_id: int, name: str, log: Log) -> dict:
    with get_session() as s:
        rows = (s.query(Record).filter(Record.company_id == company_id, Record.passed_filter.is_(None))
                .order_by(Record.id).all())
        # page changes are always analysed; baselines are context (current state), not news
        for r in rows:
            if r.kind == "change":
                r.passed_filter, r.relevance_sim = True, 1.0
            elif r.kind == "baseline":
                r.passed_filter, r.relevance_sim = False, None
        todo = [(r.id, r.category, r.publisher, r.title, r.snippet) for r in rows if r.kind in ("item", "upload")]
    profile = _profile(company_id, 3500)
    passed = failed = 0
    for i in range(0, len(todo), TRIAGE_BATCH):
        batch = todo[i:i + TRIAGE_BATCH]
        items = "\n".join(f"[{rid}] ({cat}) {pub or ''}: {clip(title, 140)} — {clip(snip, 160)}"
                          for rid, cat, pub, title, snip in batch)
        try:
            out = complete_json(TRIAGE_PROMPT.format(name=name, profile=profile, items=items),
                                purpose="analysis:triage", fast=True, max_tokens=3000)
            verdict = {int(x["id"]): float(x.get("relevance", 0)) for x in out.get("items", []) if "id" in x}
        except Exception as exc:  # if triage fails, keep records for the next run rather than dropping them
            log(f"  triage batch failed ({type(exc).__name__}); will retry next run")
            continue
        with get_session() as s:
            for rid, *_ in batch:
                if rid not in verdict:
                    continue  # model skipped it: leave for next run
                rec = s.get(Record, rid)
                rec.relevance_sim = round(max(0.0, min(1.0, verdict[rid])), 3)
                rec.passed_filter = rec.relevance_sim >= RELEVANCE_THRESHOLD
                passed += rec.passed_filter
                failed += not rec.passed_filter
        log(f"  triaged {min(i + TRIAGE_BATCH, len(todo))}/{len(todo)}")
    return {"triaged": passed + failed, "relevant": passed, "filtered_out": failed}


# ---------------------------------------------------------------------------
# Stage 2 + 3: synthesis, validation, scoring
# ---------------------------------------------------------------------------

def _result_tier(url: str) -> tuple[str, float]:
    from .discovery import FORUMS, REVIEW_SITES, SOCIAL
    d = domain_of(url)
    match = lambda group: any(d == f or d.endswith("." + f) for f in group)
    if match(FORUMS):
        return "community / forum", 0.45
    if match(REVIEW_SITES):
        return "review platform", 0.55
    if match(SOCIAL):
        return "social media", 0.35
    return "publication / blog", 0.5


def _evidence_rows(s, company_id: int) -> list[dict]:
    used = set()
    for sig in s.query(Signal).filter(Signal.company_id == company_id):
        used.add(sig.record_id)
        used.update(sig.corroborating_record_ids or [])
    q = (s.query(Record, Source).join(Source, Source.id == Record.source_id)
         .filter(Record.company_id == company_id, Record.passed_filter.is_(True)))
    rows = []
    for rec, src in q:
        if rec.id in used:
            continue
        tier, cred = src.credibility_tier, src.credibility or 0.5
        if rec.is_sample_input:                         # demo uploads: never treated as verified first-party data
            tier, cred = "sample data (synthetic demo upload)", 0.5
        elif src.source_type == "search_query":          # a web search returns many kinds of pages: rate each result
            tier, cred = _result_tier(rec.url)
            if tier == "publication / blog" and rec.published_at is None:
                continue  # undated article/guide from a web search: no evidence it is a new development
        rows.append(dict(id=rec.id, category=rec.category, kind=rec.kind, title=rec.title, snippet=rec.snippet,
                         publisher=rec.publisher, domain=domain_of(rec.url), url=rec.url,
                         published=rec.published_at, discovered=rec.discovered_at, tier=tier,
                         credibility=cred, competitor_id=src.competitor_id,
                         dup_of=rec.duplicate_of_id, crawl_run_id=rec.crawl_run_id, relevance_sim=rec.relevance_sim))
    return rows


def _fmt_record(r: dict) -> str:
    date = r["published"].date().isoformat() if r["published"] else "undated"
    kind = "PAGE CHANGE" if r["kind"] == "change" else r["tier"]
    room = 1500 if r["kind"] == "upload" else 420     # internal table summaries need the full figures
    return f"[R{r['id']}] {date} | {r['publisher'] or r['domain']} | {kind}\n  {clip(r['title'], 160)}\n  {clip(r['snippet'], room)}"


def _groups(rows: list[dict], competitors: dict[int, str]) -> list[tuple[str, list[dict]]]:
    by: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        key = f"competitor:{r['competitor_id']}" if r["competitor_id"] else r["category"]
        by[key].append(r)
    out = []
    for key, items in by.items():
        items.sort(key=lambda r: (r["relevance_sim"] or 0, r["published"] or r["discovered"]), reverse=True)
        if key.startswith("competitor:"):
            focus = f"FOCUS: competitor {competitors.get(int(key.split(':')[1]), '')} — what are they doing and what does it mean for us?\n"
        else:
            focus = f"FOCUS: {key} signals.\n"
        for i in range(0, len(items), SYNTH_BATCH):
            out.append((focus, items[i:i + SYNTH_BATCH]))
    return out


def _as01(x, default: int = 3) -> float:
    try:
        v = int(round(float(x)))
    except (TypeError, ValueError):
        v = default
    return (max(1, min(5, v)) - 1) / 4


def synthesize(company_id: int, name: str, log: Log) -> dict:
    with get_session() as s:
        rows = _evidence_rows(s, company_id)
        competitors = {c.id: c.name for c in s.query(Competitor).filter(Competitor.company_id == company_id)}
        past = [tokens(f"{x.title} {x.what_happened}") for x in s.query(Signal).filter(Signal.company_id == company_id)]
    if not rows:
        log("  no new relevant records to analyse")
        return {"signals": 0, "new_ids": []}
    by_id = {r["id"]: r for r in rows}
    profile = _profile(company_id)
    today = datetime.now(timezone.utc).date().isoformat()
    created, flagged, dropped = [], 0, 0
    this_run: list[frozenset] = []

    for focus, batch in _groups(rows, competitors):
        records = "\n".join(_fmt_record(r) for r in batch)
        prompt = SYNTH_PROMPT.format(name=name, today=today, profile=profile, focus=focus,
                                     records=records, areas=", ".join(BUSINESS_AREAS))
        out = _llm_with_retry(prompt, "analysis:synthesis", 5000, log)
        if out is None:
            log("  synthesis failed for a batch; records stay queued for the next run")
            continue
        allowed = {r["id"] for r in batch}
        for sig in out.get("signals", []):
            ids = []
            for x in sig.get("record_ids", []):
                m = re.search(r"\d+", str(x))
                if m and int(m.group()) in allowed and int(m.group()) not in ids:
                    ids.append(int(m.group()))
            what = (sig.get("what_happened") or "").strip()
            if not ids or not what:
                dropped += 1
                continue
            ev = [by_id[i] for i in ids]
            # pull in near-duplicates of the cited records (same story, other publishers) as corroboration
            for r in rows:
                if r["dup_of"] in ids and r["id"] not in ids:
                    ids.append(r["id"])
                    ev.append(r)
            allowed -= set(ids)

            # validation: every figure in the fact statement must appear in the evidence
            ev_text = " ".join(f"{e['title']} {e['snippet']} {e['published'].isoformat() if e['published'] else ''}"
                               for e in ev)
            missing = unsupported_figures(what, ev_text)
            flagged += bool(missing)

            status = verification_status(ev)
            n_pub = count_publishers(ev)
            dated = [e["published"] for e in ev if e["published"]]
            latest = max(dated) if dated else None      # undated evidence (forum threads) is not "fresh"
            title = clip(sig.get("title") or what, 160)
            toks = tokens(f"{title} {what}")
            m = dict(relevance=_as01(sig.get("relevance")), impact=_as01(sig.get("impact")),
                     urgency=_as01(sig.get("urgency"), 2),
                     source_reliability=round(max(e["credibility"] for e in ev), 3),
                     evidence_strength=evidence_strength(status, n_pub, not missing),
                     recency=recency_score(latest),
                     novelty=novelty_score(title, what, past + this_run, reused_records=False))
            capped = m["recency"] < 0.25 and m["urgency"] > 0.5    # newest evidence > ~4 weeks old (or undated)
            if capped:
                m["urgency"] = 0.5
            weak = status == "unverified" and (m["urgency"] > 0.5 or m["impact"] > 0.75)
            if weak:                                              # community claims alone can't drive urgent action
                m["urgency"], m["impact"] = min(m["urgency"], 0.5), min(m["impact"], 0.75)
            # same development already turned into a signal in this run (different batch)? merge instead
            def _overlap(c: dict) -> bool:   # same evidence = same development, however it is worded
                theirs = set(c["ids"]) | set(c["extra_ids"])
                return len(set(ids) & theirs) * 2 >= max(1, min(len(ids), len(c["ids"])))
            dup_sig = next((c for c in created if jaccard(toks, c["toks"]) >= 0.55 or _overlap(c)), None)
            if dup_sig:
                dup_sig["extra_ids"].extend(ids)
                continue
            this_run.append(toks)
            reasons = "; ".join(f"{k}: {sig.get(k + '_reason')}" for k in ("relevance", "impact", "urgency")
                                if sig.get(k + "_reason"))
            primary = max(ev, key=lambda e: (e["credibility"], e["published"] or e["discovered"]))
            created.append(dict(
                toks=toks, extra_ids=[], primary=primary["id"], ids=ids, competitor_id=primary["competitor_id"],
                crawl_run_id=primary["crawl_run_id"], category=primary["category"], title=title, what=what,
                event_date=sig.get("event_date") if sig.get("event_date") not in (None, "null", "") else None,
                status=status, why=(sig.get("why_it_matters") or "").strip(),
                area=sig.get("business_area") if sig.get("business_area") in BUSINESS_AREAS else "Strategy & Expansion",
                type=sig.get("signal_type") if sig.get("signal_type") in ("opportunity", "threat", "neutral") else "neutral",
                action=(sig.get("recommended_action") or "").strip() or None, m=m, missing=missing, n_pub=n_pub,
                reasons=reasons + ("; urgency capped at 0.5 because the newest evidence is over 4 weeks old or undated"
                                   if capped else "")
                + ("; urgency/impact capped because the evidence is community claims only" if weak else "")))
        log(f"  {focus.strip()[:70]} -> {len(created)} signals so far")

    new_ids = []
    with get_session() as s:
        for c in created:
            if c["extra_ids"]:  # merged corroboration from another batch
                c["ids"] += [i for i in c["extra_ids"] if i not in c["ids"]]
                ev = [by_id[i] for i in c["ids"]]
                c["status"] = verification_status(ev)
                c["n_pub"] = count_publishers(ev)
                c["m"]["evidence_strength"] = evidence_strength(c["status"], c["n_pub"], not c["missing"])
                c["m"]["source_reliability"] = round(max(e["credibility"] for e in ev), 3)
            reason = rank_reason(c["m"], c["status"], c["missing"], c["n_pub"])
            if c["reasons"]:
                reason += f" Model's reasons — {c['reasons']}"
            s.add(Signal(company_id=company_id, record_id=c["primary"], crawl_run_id=c["crawl_run_id"],
                         category=c["category"], competitor_id=c["competitor_id"], title=c["title"],
                         what_happened=c["what"], event_date=c["event_date"], verification_status=c["status"],
                         corroborating_record_ids=[i for i in c["ids"] if i != c["primary"]],
                         why_it_matters=c["why"], business_area=c["area"], signal_type=c["type"],
                         recommended_action=c["action"], score=total_score(c["m"]), rank_reason=reason, **c["m"]))
            s.flush()
        new_ids = [x.id for x in s.query(Signal.id).filter(Signal.company_id == company_id)
                   .order_by(Signal.id.desc()).limit(len(created))]
    return {"signals": len(created), "figure_flags": flagged, "dropped_invalid": dropped, "new_ids": new_ids}


CRITIC_PROMPT = """You are a sceptical senior analyst reviewing draft signals for {name} before they reach the CEO.

COMPANY PROFILE:
{profile}

DRAFT SIGNALS (with the evidence they cite):
{signals}

Check each signal:
1. Does the FACT actually support the WHY IT MATTERS? Flag any leap beyond the evidence.
2. Does the development apply to {name}'s customers? (right customer type, product category, geography and
   segment). Check who the rule, scheme or offer actually covers (type, purpose, eligible group): if the evidence
   shows it is for a different group (e.g. tourist/short-stay visas when the customers are students), DROP it.
   One actor's decision is weak evidence of a market shift.
3. Is it a new, dated development, not an evergreen guide or general explainer?
4. Is the direction right? An expiring or ending programme is a risk; a rival's gain may be a threat.
5. Are relevance, impact and urgency honest? (1-5; 5 only if it directly hits a core revenue line or priority;
   urgency 5 = decision within ~2 weeks, 2 = monitor). Thin or community-only evidence is rarely urgent.
6. Does the recommended action follow from the corrected interpretation and match the strength of the evidence?
   Thin evidence calls for validation or monitoring, not a launch, campaign or big spend.

verdict: "keep" (sound), "revise" (fix relevance/type/interpretation), "drop" (misleading, irrelevant or not new).
For "revise", give corrected values for ALL fields; "why_it_matters" and "recommended_action" must stay grounded
in the facts and agree with each other.

Return JSON: {{"reviews": [{{"id": <signal id>, "verdict": "keep|revise|drop", "relevance": 1-5, "impact": 1-5,
"urgency": 1-5, "signal_type": "opportunity|threat|neutral", "why_it_matters": "corrected text or null",
"recommended_action": "corrected '<Role>: ...' or null", "issue": "max 20 words"}}]}}"""

CRITIC_BATCH = 8
REVIEW_MARK = " Reviewer ("


def _llm_with_retry(prompt: str, purpose: str, max_tokens: int, log: Log):
    """One retry after a pause: covers network blips and per-minute rate limits on every provider at once."""
    for attempt in (1, 2):
        try:
            return complete_json(prompt, purpose=purpose, max_tokens=max_tokens)
        except Exception as exc:
            first = str(exc).strip().splitlines()
            log(f"  {purpose} attempt {attempt} failed: {type(exc).__name__}: "
                f"{' | '.join(x.strip() for x in first[:3])[:220]}")
            if attempt == 1:
                time.sleep(20)
    return None


def unreviewed_ids(company_id: int) -> list[int]:
    """Signals that never got a reviewer verdict (e.g. the review call failed last time)."""
    with get_session() as s:
        return [x.id for x in s.query(Signal).filter(Signal.company_id == company_id)
                if REVIEW_MARK not in (x.rank_reason or "")]


def critique(company_id: int, name: str, signal_ids: list[int], log: Log) -> dict:
    """Second-opinion pass: a separate review of every new signal; drops or corrects weak ones."""
    if not signal_ids:
        return {"reviewed": 0, "kept": 0, "revised": 0, "dropped": 0}
    profile = _profile(company_id, 3500)
    stats = {"reviewed": 0, "kept": 0, "revised": 0, "dropped": 0}
    for i in range(0, len(signal_ids), CRITIC_BATCH):
        ids = signal_ids[i:i + CRITIC_BATCH]
        with get_session() as s:
            blocks = []
            for sig in s.query(Signal).filter(Signal.id.in_(ids)):
                ev = s.query(Record).filter(Record.id.in_([sig.record_id] + (sig.corroborating_record_ids or []))).all()
                ev_txt = "\n".join(f"    - {r.publisher or domain_of(r.url)} "
                                    f"({r.published_at.date().isoformat() if r.published_at else 'undated'}): "
                                    f"{clip(r.title, 120)} — {clip(r.snippet, 200)}" for r in ev[:5])
                blocks.append(f"[S{sig.id}] {sig.title} ({sig.signal_type}, relevance {sig.relevance:.2f}, "
                              f"impact {sig.impact:.2f}, urgency {sig.urgency:.2f}, evidence {sig.verification_status})\n"
                              f"  FACT: {sig.what_happened}\n  WHY IT MATTERS: {sig.why_it_matters}\n"
                              f"  ACTION: {sig.recommended_action}\n"
                              f"  EVIDENCE:\n{ev_txt}")
        out = _llm_with_retry(CRITIC_PROMPT.format(name=name, profile=profile, signals="\n\n".join(blocks)),
                              "analysis:critic", 3500, log)
        if out is None:
            log("  review batch failed; signals stay unreviewed and are reviewed on the next run")
            continue
        with get_session() as s:
            for rv in out.get("reviews", []):
                m = re.search(r"\d+", str(rv.get("id", "")))
                sig = s.get(Signal, int(m.group())) if m else None
                if sig is None or sig.id not in ids:
                    continue
                stats["reviewed"] += 1
                verdict = (rv.get("verdict") or "keep").lower()
                issue = clip(rv.get("issue") or "", 200)
                if issue.strip().lower() in ("none", "null", "n/a", "-", "no issue", "no issues"):
                    issue = ""
                if verdict == "drop":
                    for rid in [sig.record_id] + (sig.corroborating_record_ids or []):
                        rec = s.get(Record, rid)
                        if rec:
                            rec.passed_filter = False  # don't let the next run resurrect it
                    log(f"  dropped: {clip(sig.title, 60)} — {issue}")
                    s.delete(sig)
                    stats["dropped"] += 1
                    continue
                if verdict == "revise":
                    for k in ("relevance", "impact", "urgency"):
                        setattr(sig, k, _as01(rv.get(k), int(round(getattr(sig, k) * 4 + 1))))
                    if sig.recency < 0.25 and sig.urgency > 0.5:
                        sig.urgency = 0.5
                    if sig.verification_status == "unverified":
                        sig.urgency, sig.impact = min(sig.urgency, 0.5), min(sig.impact, 0.75)
                    if rv.get("signal_type") in ("opportunity", "threat", "neutral"):
                        sig.signal_type = rv["signal_type"]
                    if rv.get("why_it_matters") and str(rv["why_it_matters"]).lower() != "null":
                        sig.why_it_matters = rv["why_it_matters"].strip()
                    if rv.get("recommended_action") and str(rv["recommended_action"]).lower() != "null":
                        sig.recommended_action = rv["recommended_action"].strip()
                    m = {k: getattr(sig, k) for k in ("relevance", "impact", "urgency",
                         "evidence_strength", "source_reliability", "recency", "novelty")}
                    sig.score = total_score(m)
                    ev = s.query(Record).filter(Record.id.in_([sig.record_id] + (sig.corroborating_record_ids or []))).all()
                    n_pub = count_publishers([dict(publisher=r.publisher, domain=domain_of(r.url)) for r in ev])
                    old = sig.rank_reason or ""
                    tail = old.split(" Model's reasons", 1)[1] if " Model's reasons" in old else ""
                    sig.rank_reason = rank_reason(m, sig.verification_status, [], n_pub) + \
                        (f" Model's reasons (before review){tail}" if tail else "")
                    stats["revised"] += 1
                    log(f"  revised: {clip(sig.title, 60)} — {issue}")
                else:
                    stats["kept"] += 1
                extra = f" Relevance set to {sig.relevance:.2f}, score now {sig.score:.2f}." if verdict == "revise" else ""
                sig.rank_reason = f"{sig.rank_reason}{REVIEW_MARK}{verdict}): {issue or 'sound'}.{extra}"
    return stats


def reset(company_id: int) -> None:
    """Re-analyse from scratch (used after changing prompts): drop signals and triage verdicts, keep records."""
    with get_session() as s:
        s.query(Signal).filter(Signal.company_id == company_id).delete(synchronize_session=False)
        s.query(Record).filter(Record.company_id == company_id).update(
            {Record.passed_filter: None, Record.relevance_sim: None}, synchronize_session=False)


def analyse(company_id: int, log: Log = print) -> dict:
    with get_session() as s:
        from .db import Company
        name = s.get(Company, company_id).name
    log("Stage 1: relevance triage")
    t = triage(company_id, name, log)
    log(f"  {t}")
    log("Stage 2: signal synthesis + validation + scoring")
    sy = synthesize(company_id, name, log)
    log("Stage 3: reviewer pass")
    pending = list(dict.fromkeys(sy.pop("new_ids", []) + unreviewed_ids(company_id)))
    cr = critique(company_id, name, pending, log)
    log(f"  {cr}")
    stats = {**t, **sy, "review": cr}
    log(f"Analysis done: {stats}")
    return stats
