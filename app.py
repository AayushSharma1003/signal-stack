"""Signal Stack dashboard (Streamlit).

  streamlit run app.py

Every page reads from and writes to the same database the scheduler and CLI use; every button calls the
real pipeline (research, interview, discovery, crawl, analysis, brief, audit). Nothing here is mocked.
"""
from __future__ import annotations

from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import pandas as pd
import streamlit as st

from signalstack.db import (AuditRun, Brief, BriefAction, Company, Competitor, CrawlRun, InterviewTurn, JobRun,
                            LLMCall, ProfileItem, Record, Signal, Source, SourceCheck, get_session, init_db)
from signalstack.profile import FIELD_LABELS

st.set_page_config(page_title="Signal Stack", page_icon="📡", layout="wide")


@st.cache_resource
def _init() -> bool:
    init_db()
    return True


_init()

CATS = ["customers", "competitors", "market", "internal"]
CAT_LABEL = {"customers": "Customers", "competitors": "Competitors", "market": "Market & regulation",
             "internal": "Internal"}
VERIF = {"verified_primary": "Verified (official / first-party)", "corroborated": "Corroborated (2+ publishers)",
         "single_source": "Single source", "unverified": "Unverified community claim"}
PAGES = ["1 · Company Setup", "2 · Company Profile", "3 · AI Interview", "4 · Signal Stack", "5 · Source Manager",
         "6 · Intelligence Feed", "7 · Monday Brief", "8 · Settings & Automation"]


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

def fmt_dt(dt) -> str:
    if dt is None:
        return "—"
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(ZoneInfo("Asia/Kolkata")).strftime("%Y-%m-%d %H:%M")


def run_task(label: str, fn):
    """Run a real pipeline step with a live log. fn receives a log callback."""
    with st.status(label, expanded=True) as status:
        lines: list[str] = []
        box = st.empty()

        def log(msg) -> None:
            lines.append(str(msg))
            box.code("\n".join(lines[-40:]), language=None)

        try:
            result = fn(log)
            status.update(label=f"{label} — done", state="complete", expanded=False)
            return result
        except Exception as exc:  # show the failure; the job log keeps it too
            status.update(label=f"{label} — failed", state="error", expanded=True)
            st.exception(exc)
            return None


def companies() -> list[tuple[int, str]]:
    with get_session() as s:
        return [(c.id, c.name) for c in s.query(Company).order_by(Company.id)]


def company(cid: int) -> Company:
    with get_session() as s:
        return s.get(Company, cid)


def link_cfg(*cols: str) -> dict:
    return {c: st.column_config.LinkColumn(c) for c in cols}


# ---------------------------------------------------------------------------
# sidebar
# ---------------------------------------------------------------------------

st.sidebar.title("📡 Signal Stack")
st.sidebar.caption("AI company intelligence & Monday Morning Brief")
page = st.sidebar.radio("Page", PAGES, label_visibility="collapsed")

comp_list = companies()
cid = None
if comp_list:
    names = [n for _, n in comp_list]
    default = st.session_state.get("company_name", names[0])
    pick = st.sidebar.selectbox("Company", names, index=names.index(default) if default in names else 0)
    st.session_state["company_name"] = pick
    cid = dict((n, i) for i, n in comp_list)[pick]
    c = company(cid)
    st.sidebar.markdown(f"**Stage:** `{c.stage}`  \n{c.url}")
    with get_session() as s:
        last_fail = (s.query(JobRun).filter(JobRun.status == "failed")
                     .order_by(JobRun.id.desc()).first())
        last_job = s.query(JobRun).order_by(JobRun.id.desc()).first()
    if last_job is not None and last_job.status == "failed":
        st.sidebar.error(f"Latest job failed: {last_job.job} ({fmt_dt(last_job.started_at)}). See Settings & Automation.")
    elif last_fail is not None:
        st.sidebar.warning(f"Last failed job: #{last_fail.id} {last_fail.job} on {fmt_dt(last_fail.started_at)}")

st.sidebar.divider()
st.sidebar.caption("Facts and AI analysis are kept separate. Every reported development links to its source.")


def need_company() -> bool:
    if cid is None:
        st.info("No company yet. Create one on **Company Setup**.")
        return False
    return True


# ---------------------------------------------------------------------------
# 1. Company Setup
# ---------------------------------------------------------------------------

def page_setup() -> None:
    st.header("Company Setup")
    with st.form("new_company"):
        st.subheader("Add a company")
        col1, col2 = st.columns(2)
        name = col1.text_input("Company name", placeholder="MeetUniversity")
        url = col2.text_input("Website URL", placeholder="https://www.meetuniversity.com")
        research_now = st.checkbox("Research the company now (website + public search)", value=True)
        ok = st.form_submit_button("Create company")
    if ok:
        if not name.strip() or not url.strip().startswith("http"):
            st.error("Enter a name and a full URL starting with http.")
        else:
            with get_session() as s:
                existing = s.query(Company).filter(Company.name == name.strip()).first()
                if existing:
                    new_id = existing.id
                    st.warning("A company with that name exists; using it.")
                else:
                    co = Company(name=name.strip(), url=url.strip())
                    s.add(co)
                    s.flush()
                    new_id = co.id
            st.session_state["company_name"] = name.strip()
            if research_now:
                from signalstack.research import research_company
                run_task(f"Researching {name}", lambda log: research_company(new_id, log=log))
            st.rerun()

    if not need_company():
        return
    c = company(cid)
    st.subheader(f"{c.name} — workflow")
    with get_session() as s:
        n_items = s.query(ProfileItem).filter(ProfileItem.company_id == cid, ProfileItem.active.is_(True)).count()
        turns = s.query(InterviewTurn).filter(InterviewTurn.company_id == cid).all()
        n_src = s.query(Source).filter(Source.company_id == cid, Source.status == "approved").count()
        n_rec = s.query(Record).filter(Record.company_id == cid).count()
        n_sig = s.query(Signal).filter(Signal.company_id == cid).count()
        n_brief = s.query(Brief).filter(Brief.company_id == cid).count()
    answered = sum(1 for t in turns if not t.is_followup and (t.answer is not None or t.skipped))
    steps = [("Research → initial profile", n_items, f"{n_items} profile items"),
             ("Founder interview (10 questions)", answered >= 10, f"{answered}/10 answered"),
             ("Signal Stack + approved sources", n_src, f"{n_src} approved sources"),
             ("Crawl → records", n_rec, f"{n_rec} records"),
             ("Analysis → ranked signals", n_sig, f"{n_sig} signals"),
             ("Monday Morning Brief", n_brief, f"{n_brief} briefs")]
    cols = st.columns(len(steps))
    for col, (label, done, detail) in zip(cols, steps):
        col.metric(label, "✅" if done else "⏳", detail, delta_color="off")

    research = c.research or {}
    if research.get("summary"):
        st.markdown(f"**Research summary:** {research['summary']}")
    gaps = research.get("knowledge_gaps") or []
    if gaps:
        with st.expander(f"Knowledge gaps found by research ({len(gaps)}) — these drive the interview"):
            for g in gaps:
                st.markdown(f"- **{g.get('topic')}** — {g.get('why_it_matters')}")
    docs = research.get("documents") or []
    if docs:
        with st.expander(f"Documents read during research ({len(docs)})"):
            st.dataframe(pd.DataFrame(docs), hide_index=True, use_container_width=True)

    st.subheader("Run steps")
    b1, b2, b3 = st.columns(3)
    if b1.button("Re-run research", use_container_width=True):
        from signalstack.research import research_company
        run_task("Researching", lambda log: research_company(cid, log=log))
    if b2.button("Discover competitors & sources", use_container_width=True,
                 help="Builds the Signal Stack from the profile and interview. Review on Signal Stack."):
        from signalstack.discovery import discover
        run_task("Discovering sources", lambda log: discover(cid, log=log))
    if b3.button("Run full weekly job now (crawl → analyse → brief)", use_container_width=True, type="primary"):
        from signalstack.pipeline import run_weekly
        run_task("Weekly job", lambda log: run_weekly(cid, trigger="manual", log=log))


# ---------------------------------------------------------------------------
# 2. Profile
# ---------------------------------------------------------------------------

STATUS_BADGE = {"verified": "🟢 verified (quoted source)", "assumption": "🟠 assumption",
                "founder_confirmed": "🔵 founder confirmed", "founder_corrected": "🔵 founder corrected"}


def page_profile() -> None:
    st.header("Company Profile")
    if not need_company():
        return
    st.caption("Verified facts carry a quote from a source; assumptions are marked separately. "
               "Edits keep history (the old value is superseded, not deleted).")
    with get_session() as s:
        items = (s.query(ProfileItem).filter(ProfileItem.company_id == cid, ProfileItem.active.is_(True))
                 .order_by(ProfileItem.field, ProfileItem.id).all())
    counts = pd.Series([i.status for i in items]).value_counts().to_dict() if items else {}
    m = st.columns(4)
    for col, key in zip(m, ["verified", "assumption", "founder_confirmed", "founder_corrected"]):
        col.metric(STATUS_BADGE[key], counts.get(key, 0))

    show = st.multiselect("Show statuses", list(STATUS_BADGE), default=list(STATUS_BADGE),
                          format_func=lambda k: STATUS_BADGE[k])
    for field in [f for f in FIELD_LABELS if any(i.field == f for i in items)] + \
            sorted({i.field for i in items} - set(FIELD_LABELS)):
        rows = [i for i in items if i.field == field and i.status in show]
        if not rows:
            continue
        st.markdown(f"#### {FIELD_LABELS.get(field, field)}")
        for i in rows:
            src = f" · [source]({i.source_url})" if i.source_url and i.source_url.startswith("http") else ""
            st.markdown(f"- `#{i.id}` {i.value}  \n  <small>{STATUS_BADGE.get(i.status, i.status)} · "
                        f"{i.source_type}{src}</small>", unsafe_allow_html=True)
            if i.evidence:
                st.caption(f"Evidence: “{i.evidence[:300]}”")

    st.divider()
    t1, t2, t3, t4 = st.tabs(["Edit an item", "Add an item", "Remove an item", "Business context change"])
    ids = {f"#{i.id} {FIELD_LABELS.get(i.field, i.field)}: {i.value[:80]}": i.id for i in items}
    from signalstack import profile as prof
    with t1:
        if ids:
            k = st.selectbox("Item", list(ids), key="edit_pick")
            cur = next(i for i in items if i.id == ids[k])
            new_val = st.text_area("New value", value=cur.value, key=f"edit_val_{cur.id}")
            if st.button("Save edit"):
                prof.edit_item(cur.id, new_val)
                st.toast("Saved (previous value kept in history).")
                st.rerun()
    with t2:
        f = st.selectbox("Field", list(FIELD_LABELS), format_func=lambda x: FIELD_LABELS[x])
        v = st.text_area("Value", key="add_val")
        if st.button("Add item") and v.strip():
            prof.add_item(cid, f, v, "founder_confirmed", "manual_edit")
            st.toast("Added.")
            st.rerun()
    with t3:
        if ids:
            k = st.selectbox("Item to remove", list(ids), key="del_pick")
            if st.button("Remove item"):
                prof.deactivate_item(ids[k])
                st.rerun()
    with t4:
        st.markdown("Describe what changed in the business. The system re-checks every source against the updated "
                    "profile, flags sources that no longer fit, searches for new ones and explains what changed.")
        note = st.text_area("What changed?", placeholder="e.g. We are pausing Canada and launching a Germany "
                                                         "admissions service for engineering students.")
        if st.button("Reassess Signal Stack", type="primary") and note.strip():
            prof.add_item(cid, "internal_context", f"Business change: {note.strip()}", "founder_confirmed",
                          "manual_edit")
            from signalstack.pipeline import context_change
            run_task("Reassessing the Signal Stack", lambda log: context_change(cid, note.strip(), log=log))
            with get_session() as s:
                a = (s.query(AuditRun).filter(AuditRun.company_id == cid, AuditRun.trigger == "context_change")
                     .order_by(AuditRun.id.desc()).first())
            if a and a.report_md:
                st.markdown(a.report_md)


# ---------------------------------------------------------------------------
# 3. Interview
# ---------------------------------------------------------------------------

def page_interview() -> None:
    st.header("AI Founder Interview")
    if not need_company():
        return
    from signalstack import interview as iv
    stt = iv.state(cid)
    st.progress(min(stt["main_done"], iv.MAIN_QUESTIONS) / iv.MAIN_QUESTIONS,
                text=f"{stt['main_done']}/{iv.MAIN_QUESTIONS} main questions · {stt['followups']} follow-ups")
    st.caption("Questions are generated one at a time from this company's profile, knowledge gaps and earlier answers, "
               "so no two companies get the same interview. Answers update the profile.")

    turns = stt["turns"]
    for t in turns:
        if t.answer is None and not t.skipped:
            continue
        label = "↳ Follow-up" if t.is_followup else f"Q · {t.topic}"
        with st.chat_message("assistant"):
            st.markdown(f"**{label}** — {t.question}")
            if t.rationale:
                st.caption(f"Why this question: {t.rationale}")
        with st.chat_message("user"):
            st.markdown("_skipped_" if t.skipped else t.answer)

    if stt["complete"]:
        st.success("Interview complete. Next: build the Signal Stack.")
    else:
        pending = stt["pending"]
        if pending is None:
            if st.button("Ask the next question", type="primary"):
                with st.spinner("Choosing the most useful next question..."):
                    iv.next_question(cid)
                st.rerun()
        else:
            with st.chat_message("assistant"):
                label = "Follow-up" if pending.is_followup else f"Q{stt['main_done'] + 1}/{iv.MAIN_QUESTIONS}"
                st.markdown(f"**{label} [{pending.topic}]** {pending.question}")
                if pending.rationale:
                    st.caption(f"Why this question: {pending.rationale}")
            with st.form(f"answer_{pending.id}"):
                ans = st.text_area("Your answer", height=140)
                c1, c2 = st.columns(2)
                send = c1.form_submit_button("Submit answer", type="primary")
                skp = c2.form_submit_button("Skip (confidential)")
            if send and ans.strip():
                with st.spinner("Updating the profile..."):
                    n = iv.answer(pending.id, ans)
                st.success(f"Profile updated with {n} item(s).")
                st.rerun()
            if skp:
                iv.skip(pending.id)
                st.rerun()

    answered = [t for t in turns if t.answer]
    if answered:
        with st.expander("Edit an earlier answer"):
            opts = {f"#{t.id} {t.question[:90]}": t for t in answered}
            k = st.selectbox("Question", list(opts))
            txt = st.text_area("Corrected answer", value=opts[k].answer, key=f"edit_ans_{opts[k].id}")
            if st.button("Save corrected answer"):
                with st.spinner("Re-extracting profile items..."):
                    iv.edit_answer(opts[k].id, txt)
                st.rerun()


# ---------------------------------------------------------------------------
# 4. Signal Stack
# ---------------------------------------------------------------------------

def page_stack() -> None:
    st.header("Signal Stack")
    if not need_company():
        return
    with get_session() as s:
        comps = s.query(Competitor).filter(Competitor.company_id == cid).order_by(Competitor.id).all()
        srcs = s.query(Source).filter(Source.company_id == cid).all()
    appr = [x for x in srcs if x.status == "approved"]
    cols = st.columns(5)
    cols[0].metric("Approved sources", len(appr))
    for col, cat in zip(cols[1:], CATS):
        col.metric(CAT_LABEL[cat], sum(1 for x in appr if x.category == cat))

    st.subheader(f"Competitors & substitutes ({len(comps)})")
    st.caption("Discovered from search results; a competitor is kept only if it is named in the cited evidence.")
    if comps:
        df = pd.DataFrame([dict(id=c.id, name=c.name, kind=c.kind, status=c.status, why_relevant=c.why_relevant,
                                website=c.website, found_in=c.evidence_url) for c in comps])
        st.dataframe(df, hide_index=True, use_container_width=True, column_config=link_cfg("website", "found_in"))
        c1, c2, c3 = st.columns([3, 1, 1])
        pick = c1.multiselect("Competitors", [c.id for c in comps],
                              format_func=lambda i: next(c.name for c in comps if c.id == i))
        if c2.button("Approve") and pick:
            _set_comp(pick, "approved")
        if c3.button("Reject") and pick:
            _set_comp(pick, "rejected")

    st.subheader("Sources by category")
    show = st.radio("Show", ["approved", "proposed", "rejected", "removed", "all"], horizontal=True)
    for cat in CATS:
        rows = [x for x in srcs if x.category == cat and (show == "all" or x.status == show)]
        with st.expander(f"{CAT_LABEL[cat]} — {len(rows)} {show}", expanded=cat != "internal"):
            if not rows:
                st.caption("None.")
                continue
            df = pd.DataFrame([dict(id=x.id, name=x.name, type=x.source_type, status=x.status, health=x.health,
                                    why_monitored=x.reason, specificity=x.specificity, recency=x.recency,
                                    credibility=x.credibility, tier=x.credibility_tier,
                                    url=x.url if x.url.startswith("http") else None,
                                    query=None if x.url.startswith("http") else x.url) for x in rows])
            st.dataframe(df, hide_index=True, use_container_width=True, column_config=link_cfg("url"))


def _set_comp(ids: list[int], status: str) -> None:
    with get_session() as s:
        for i in ids:
            c = s.get(Competitor, i)
            if c:
                c.status = status
    st.rerun()


# ---------------------------------------------------------------------------
# 5. Source Manager
# ---------------------------------------------------------------------------

def page_sources() -> None:
    st.header("Source Manager")
    if not need_company():
        return
    from signalstack.discovery import add_source, approve, set_status
    with get_session() as s:
        srcs = s.query(Source).filter(Source.company_id == cid).order_by(Source.category, Source.id).all()
    tabs = st.tabs(["Review & approve", "Add source", "Health & history", "Duplicates", "Internal uploads",
                    "Monthly audit"])

    with tabs[0]:
        c1, c2, c3 = st.columns(3)
        f_status = c1.multiselect("Status", ["proposed", "approved", "rejected", "removed"],
                                  default=["proposed", "approved"])
        f_cat = c2.multiselect("Category", CATS, default=CATS)
        f_health = c3.multiselect("Health", sorted({x.health for x in srcs}), default=sorted({x.health for x in srcs}))
        rows = [x for x in srcs if x.status in f_status and x.category in f_cat and x.health in f_health]
        df = pd.DataFrame([dict(id=x.id, category=x.category, name=x.name, status=x.status, health=x.health,
                                type=x.source_type, reason=x.reason, url=x.url if x.url.startswith("http") else None,
                                query=None if x.url.startswith("http") else x.url,
                                last_checked=fmt_dt(x.last_checked_at), last_new_item=fmt_dt(x.last_new_item_at))
                           for x in rows])
        st.dataframe(df, hide_index=True, use_container_width=True, column_config=link_cfg("url"))
        sel = st.multiselect("Select sources", [x.id for x in rows],
                             format_func=lambda i: next(f"#{x.id} {x.name[:70]}" for x in rows if x.id == i))
        b = st.columns(4)
        if b[0].button("Approve selected") and sel:
            approve(cid, sel)
            st.rerun()
        if b[1].button("Reject selected") and sel:
            for i in sel:
                set_status(i, "rejected")
            st.rerun()
        if b[2].button("Remove selected (keep history)") and sel:
            for i in sel:
                set_status(i, "removed")
            st.rerun()
        if b[3].button("Approve ALL proposed"):
            st.success(f"Approved {approve(cid)} sources.")
            st.rerun()

    with tabs[1]:
        kind = st.radio("Source kind", ["Web page / RSS feed (URL)", "News query (Google News)",
                                        "Web / community search query"], horizontal=True)
        with st.form("add_src"):
            cat = st.selectbox("Category", CATS, format_func=lambda x: CAT_LABEL[x])
            val = st.text_input("URL" if kind.startswith("Web page") else "Query",
                                placeholder="https://..." if kind.startswith("Web page") else "site:reddit.com brand review")
            nm = st.text_input("Name")
            why = st.text_area("Why monitor it (specific to this company)")
            go = st.form_submit_button("Add & approve")
        if go:
            if not (val.strip() and nm.strip() and why.strip()):
                st.error("Fill in all fields.")
            else:
                prefix = "" if kind.startswith("Web page") else ("newsquery:" if kind.startswith("News") else "searchquery:")
                try:
                    sid = add_source(cid, cat, prefix + val.strip(), nm.strip(), why.strip())
                    st.success(f"Added source #{sid}. Crawl it now from Health & history, or wait for the next run.")
                except Exception as exc:
                    st.error(f"Could not add: {exc}")

    with tabs[2]:
        appr = [x for x in srcs if x.status == "approved" and x.source_type != "upload"]
        health = pd.Series([x.health for x in appr]).value_counts().to_dict() if appr else {}
        st.write({k: int(v) for k, v in health.items()})
        if appr:
            pick = st.selectbox("Source", [x.id for x in appr],
                                format_func=lambda i: next(f"#{x.id} [{x.health}] {x.name[:80]}" for x in appr if x.id == i))
            with get_session() as s:
                checks = (s.query(SourceCheck).filter(SourceCheck.source_id == pick)
                          .order_by(SourceCheck.id.desc()).limit(30).all())
                recs = (s.query(Record).filter(Record.source_id == pick).order_by(Record.id.desc()).limit(30).all())
            st.markdown("**Check history**")
            st.dataframe(pd.DataFrame([dict(run=c.crawl_run_id, checked=fmt_dt(c.checked_at), status=c.status,
                                            http=c.http_status, found=c.items_found, new=c.new_items,
                                            dup=c.duplicates, note=c.error) for c in checks]),
                         hide_index=True, use_container_width=True)
            st.markdown("**Latest records from this source**")
            st.dataframe(pd.DataFrame([dict(id=r.id, kind=r.kind, title=r.title, published=fmt_dt(r.published_at),
                                            url=r.url) for r in recs]),
                         hide_index=True, use_container_width=True, column_config=link_cfg("url"))
            if st.button("Crawl this source now"):
                from signalstack.crawler import crawl
                run_task("Crawling", lambda log: crawl(cid, trigger="manual", source_ids=[pick], log=log))
        if st.button("Crawl all approved sources now"):
            from signalstack.crawler import crawl
            run_task("Crawling all sources", lambda log: crawl(cid, trigger="manual", log=log))

    with tabs[3]:
        with get_session() as s:
            dups = (s.query(Record).filter(Record.company_id == cid, Record.duplicate_of_id.isnot(None))
                    .order_by(Record.id.desc()).limit(200).all())
            originals = {r.id: r for r in s.query(Record).filter(
                Record.id.in_({d.duplicate_of_id for d in dups}))} if dups else {}
            names = {x.id: x.name for x in srcs}
        st.caption("Near-duplicate stories are linked to the first record of the story and counted once "
                   "(syndicated copies do not inflate evidence). Exact duplicates are skipped at crawl time.")
        if dups:
            st.dataframe(pd.DataFrame([dict(record=d.id, title=d.title, source=names.get(d.source_id),
                                            same_story_as=d.duplicate_of_id,
                                            original_title=originals.get(d.duplicate_of_id).title
                                            if originals.get(d.duplicate_of_id) else None,
                                            original_source=names.get(originals[d.duplicate_of_id].source_id)
                                            if originals.get(d.duplicate_of_id) else None) for d in dups]),
                         hide_index=True, use_container_width=True)
            overlap = pd.DataFrame([dict(source=names.get(d.source_id),
                                         overlaps_with=names.get(originals[d.duplicate_of_id].source_id))
                                    for d in dups if d.duplicate_of_id in originals])
            if not overlap.empty:
                st.markdown("**Source overlap** (sources that mostly repeat another source are audit candidates)")
                st.dataframe(overlap.value_counts().reset_index(name="shared_stories"), hide_index=True,
                             use_container_width=True)
        else:
            st.info("No duplicates recorded yet.")

    with tabs[4]:
        st.caption("Upload CSV, Excel, PDF or text exports (CRM, support tickets, reviews, sales). Tables are "
                   "summarised deterministically; the analysis cites the uploaded file as evidence.")
        internal = [x for x in srcs if x.category == "internal" and x.status in ("proposed", "approved")]
        target = st.selectbox("Attach to internal source", [None] + [x.id for x in internal],
                              format_func=lambda i: "New upload source" if i is None else
                              next(f"#{x.id} {x.name}" for x in internal if x.id == i))
        up = st.file_uploader("File", type=["csv", "xlsx", "xls", "pdf", "txt", "md"])
        sample = st.checkbox("This is sample / demo data (label it as SAMPLE everywhere)", value=True)
        if up is not None and st.button("Ingest file", type="primary"):
            from signalstack.ingest import ingest_file
            run_task(f"Ingesting {up.name}",
                     lambda log: ingest_file(cid, up.name, up.getvalue(), source_id=target, sample=sample, log=log))
        with get_session() as s:
            ups = (s.query(Record).filter(Record.company_id == cid, Record.kind == "upload")
                   .order_by(Record.id.desc()).limit(50).all())
        if ups:
            st.dataframe(pd.DataFrame([dict(id=r.id, title=r.title, sample=r.is_sample_input,
                                            uploaded=fmt_dt(r.discovered_at), summary=r.snippet[:300]) for r in ups]),
                         hide_index=True, use_container_width=True)

    with tabs[5]:
        st.caption("Checks dead URLs, inactive / empty / duplicate sources and declining relevance, re-runs "
                   "discovery and recommends additions and removals.")
        if st.button("Run source-health audit now", type="primary"):
            from signalstack.pipeline import run_monthly_audit
            run_task("Monthly source audit", lambda log: run_monthly_audit(cid, trigger="manual", log=log))
        with get_session() as s:
            audits = s.query(AuditRun).filter(AuditRun.company_id == cid).order_by(AuditRun.id.desc()).all()
        if audits:
            a_id = st.selectbox("Audit report", [a.id for a in audits],
                                format_func=lambda i: next(f"#{a.id} {fmt_dt(a.started_at)} · {a.trigger} · {a.status}"
                                                           for a in audits if a.id == i))
            a = next(x for x in audits if x.id == a_id)
            rem = (a.report_json or {}).get("recommended_removals", [])
            if rem and st.button(f"Accept {len(set(rem))} recommended removals"):
                from signalstack.audit import apply_audit
                st.success(f"Removed {apply_audit(a.id)} sources (kept in history).")
            st.markdown(a.report_md or "_No report._")


# ---------------------------------------------------------------------------
# 6. Intelligence Feed
# ---------------------------------------------------------------------------

def page_feed() -> None:
    st.header("Intelligence Feed")
    if not need_company():
        return
    with get_session() as s:
        sigs = s.query(Signal).filter(Signal.company_id == cid).order_by(Signal.score.desc()).all()
        rec_ids = {i for g in sigs for i in [g.record_id] + (g.corroborating_record_ids or [])}
        recs = {r.id: r for r in s.query(Record).filter(Record.id.in_(rec_ids))} if rec_ids else {}
        comps = {c.id: c.name for c in s.query(Competitor).filter(Competitor.company_id == cid)}
    t_sig, t_rec = st.tabs([f"Ranked signals ({len(sigs)})", "All collected records"])

    with t_sig:
        c = st.columns(5)
        f_cat = c[0].multiselect("Category", CATS, default=CATS)
        f_type = c[1].multiselect("Type", ["threat", "opportunity", "neutral"],
                                  default=["threat", "opportunity", "neutral"])
        f_ver = c[2].multiselect("Evidence", list(VERIF), default=list(VERIF), format_func=lambda k: VERIF[k])
        f_comp = c[3].multiselect("Competitor", list(comps.values()))
        f_min = c[4].slider("Min score", 0.0, 1.0, 0.0, 0.05)
        q = st.text_input("Search", placeholder="keyword in title, fact or analysis")
        rows = [g for g in sigs if g.category in f_cat and g.signal_type in f_type and g.verification_status in f_ver
                and g.score >= f_min and (not f_comp or comps.get(g.competitor_id) in f_comp)
                and (not q or q.lower() in f"{g.title} {g.what_happened} {g.why_it_matters}".lower())]
        st.caption(f"{len(rows)} signals")
        icon = {"threat": "🔴", "opportunity": "🟢", "neutral": "⚪"}
        for g in rows:
            with st.expander(f"{icon.get(g.signal_type, '')} [{g.score:.2f}] {g.title}  ·  {CAT_LABEL.get(g.category)}"
                             f"{' · ' + comps[g.competitor_id] if g.competitor_id in comps else ''}"):
                st.markdown(f"**What happened (facts from sources):** {g.what_happened}")
                st.markdown(f"**Evidence:** {VERIF.get(g.verification_status, g.verification_status)}"
                            f"{' · event date ' + g.event_date if g.event_date else ''}")
                st.markdown(f"**Why it matters (AI analysis):** {g.why_it_matters}")
                if g.recommended_action:
                    st.markdown(f"**Recommended next step:** {g.recommended_action}")
                st.dataframe(pd.DataFrame([dict(relevance=g.relevance, impact=g.impact, urgency=g.urgency,
                                                source_reliability=g.source_reliability,
                                                evidence_strength=g.evidence_strength, recency=g.recency,
                                                novelty=g.novelty, score=g.score)]), hide_index=True)
                st.caption(f"Why ranked: {g.rank_reason}")
                st.markdown("**Sources**")
                for rid in [g.record_id] + (g.corroborating_record_ids or []):
                    r = recs.get(rid)
                    if r:
                        d = r.published_at.date().isoformat() if r.published_at else "undated"
                        st.markdown(f"- R{r.id} · {r.publisher or ''} · {d} · [{r.title[:110]}]({r.url})")

    with t_rec:
        c = st.columns(4)
        r_cat = c[0].multiselect("Category ", CATS, default=CATS)
        r_rel = c[1].selectbox("Relevance", ["all", "relevant only", "filtered out", "not triaged"])
        r_kind = c[2].multiselect("Kind", ["item", "change", "baseline", "upload"], default=["item", "change", "upload"])
        r_n = c[3].number_input("Max rows", 50, 2000, 300, 50)
        with get_session() as s:
            qq = s.query(Record, Source.name).join(Source, Source.id == Record.source_id).filter(
                Record.company_id == cid, Record.category.in_(r_cat), Record.kind.in_(r_kind))
            if r_rel == "relevant only":
                qq = qq.filter(Record.passed_filter.is_(True))
            elif r_rel == "filtered out":
                qq = qq.filter(Record.passed_filter.is_(False))
            elif r_rel == "not triaged":
                qq = qq.filter(Record.passed_filter.is_(None))
            data = qq.order_by(Record.id.desc()).limit(int(r_n)).all()
        st.dataframe(pd.DataFrame([dict(id=r.id, category=r.category, kind=r.kind, title=r.title,
                                        publisher=r.publisher, published=fmt_dt(r.published_at),
                                        collected=fmt_dt(r.discovered_at), relevance=r.relevance_sim,
                                        duplicate_of=r.duplicate_of_id, source=n, url=r.url) for r, n in data]),
                     hide_index=True, use_container_width=True, column_config=link_cfg("url"))


# ---------------------------------------------------------------------------
# 7. Monday Brief
# ---------------------------------------------------------------------------

def page_brief() -> None:
    st.header("Monday Morning Brief")
    if not need_company():
        return
    b = st.columns(3)
    if b[0].button("Generate brief now (from current signals)", use_container_width=True):
        from signalstack.brief import generate_brief
        run_task("Writing the brief", lambda log: generate_brief(cid, log=log))
    if b[1].button("Re-analyse new records, then brief", use_container_width=True):
        from signalstack.analysis import analyse
        from signalstack.brief import generate_brief
        run_task("Analysing + writing", lambda log: (analyse(cid, log=log), generate_brief(cid, log=log)))
    if b[2].button("Full weekly job (crawl → analyse → brief)", type="primary", use_container_width=True):
        from signalstack.pipeline import run_weekly
        run_task("Weekly job", lambda log: run_weekly(cid, trigger="manual", log=log))

    with get_session() as s:
        briefs = s.query(Brief).filter(Brief.company_id == cid).order_by(Brief.id.desc()).all()
    if not briefs:
        st.info("No brief yet.")
        return
    bid = st.selectbox("Brief history", [x.id for x in briefs],
                       format_func=lambda i: next(f"Brief #{x.id} · {fmt_dt(x.created_at)} · "
                                                  f"{len((x.content_json or {}).get('signal_ids', []))} signals"
                                                  for x in briefs if x.id == i))
    br = next(x for x in briefs if x.id == bid)
    from signalstack.brief import to_html
    name = company(cid).name
    stamp = br.created_at.strftime("%Y-%m-%d")
    d1, d2, _ = st.columns([1, 1, 3])
    d1.download_button("Download Markdown", br.content_md, file_name=f"{name}_brief_{stamp}_{br.id}.md")
    d2.download_button("Download HTML", to_html(br.content_md, f"Monday Brief — {name} — {stamp}"),
                       file_name=f"{name}_brief_{stamp}_{br.id}.html", mime="text/html")

    with get_session() as s:
        acts = s.query(BriefAction).filter(BriefAction.brief_id == bid).order_by(BriefAction.id).all()
    t_brief, t_act = st.tabs(["Brief", f"Action tracker ({len(acts)})"])
    with t_brief:
        st.markdown(br.content_md)
    with t_act:
        if acts:
            df = pd.DataFrame([dict(id=a.id, priority=a.priority, owner=a.owner, action=a.action, reason=a.reason,
                                    signals=", ".join(f"S{x}" for x in a.signal_ids or []), status=a.status)
                               for a in acts])
            edited = st.data_editor(df, hide_index=True, use_container_width=True, disabled=[c for c in df.columns
                                                                                               if c != "status"],
                                    column_config={"status": st.column_config.SelectboxColumn(
                                        "status", options=["open", "in_progress", "done", "dismissed"])},
                                    key=f"acts_{bid}")
            if st.button("Save action statuses"):
                with get_session() as s:
                    for _, row in edited.iterrows():
                        a = s.get(BriefAction, int(row["id"]))
                        a.status = row["status"]
                st.success("Saved.")
        else:
            st.caption("No actions recorded for this brief.")


# ---------------------------------------------------------------------------
# 8. Settings & Automation
# ---------------------------------------------------------------------------

DAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]


def page_settings() -> None:
    st.header("Settings & Automation")
    if not need_company():
        return
    from signalstack.pipeline import _last, audit_due, weekly_due
    c = company(cid)
    stg = dict(c.settings or {})
    with st.form("settings"):
        a, b, d = st.columns(3)
        day = a.selectbox("Brief day", DAYS, index=DAYS.index(stg.get("brief_day", "monday")))
        tm = b.text_input("Brief time (HH:MM)", stg.get("brief_time", "08:00"))
        tz = d.text_input("Time zone", stg.get("timezone", "Asia/Kolkata"))
        e, f, g = st.columns(3)
        freq = e.selectbox("Monitoring frequency", ["weekly", "daily"],
                           index=["weekly", "daily"].index(stg.get("monitoring_frequency", "weekly")))
        refresh = f.selectbox("Source refresh (audit)", ["weekly", "monthly", "quarterly"],
                              index=["weekly", "monthly", "quarterly"].index(stg.get("source_refresh_frequency", "monthly")))
        audit_on = g.checkbox("Monthly audit enabled", stg.get("monthly_audit_enabled", True))
        email = st.text_input("Delivery email (brief is saved as MD/HTML for delivery)", stg.get("delivery_email", ""))
        if st.form_submit_button("Save settings"):
            try:
                ZoneInfo(tz)
                hh, mm = (int(x) for x in tm.split(":"))
                assert 0 <= hh < 24 and 0 <= mm < 60
            except Exception:
                st.error("Check the time (HH:MM) and time zone (e.g. Asia/Kolkata).")
            else:
                with get_session() as s:
                    co = s.get(Company, cid)
                    co.settings = {**stg, "brief_day": day, "brief_time": tm, "timezone": tz,
                                   "monitoring_frequency": freq, "source_refresh_frequency": refresh,
                                   "monthly_audit_enabled": audit_on, "delivery_email": email}
                st.toast("Settings saved. The hourly scheduler reads them on its next tick.")
                st.rerun()

    now = datetime.now(timezone.utc)
    lw, la = _last(cid, "weekly_brief"), _last(cid, "monthly_audit")
    m = st.columns(4)
    m[0].metric("Last weekly job", fmt_dt(lw))
    m[1].metric("Weekly brief due now?", "yes" if weekly_due(stg, lw, now) else "no")
    m[2].metric("Last audit", fmt_dt(la))
    m[3].metric("Audit due now?", "yes" if audit_due(stg, la, now) else "no")
    st.caption("Scheduler: GitHub Actions runs `python -m scripts.run --due` every hour; each company's settings "
               "decide whether its brief or audit is due. Failed runs are logged below and flagged in the sidebar.")

    st.subheader("Job runs (scheduled and manual)")
    with get_session() as s:
        names = {x.id: x.name for x in s.query(Company)}
        jobs = s.query(JobRun).order_by(JobRun.id.desc()).limit(100).all()
        runs = s.query(CrawlRun).filter(CrawlRun.company_id == cid).order_by(CrawlRun.id.desc()).limit(30).all()
    only_fail = st.checkbox("Failures only")
    jrows = [j for j in jobs if not only_fail or j.status == "failed"]
    st.dataframe(pd.DataFrame([dict(id=j.id, started=fmt_dt(j.started_at), finished=fmt_dt(j.finished_at),
                                    company=names.get(j.company_id, "—"), job=j.job, trigger=j.trigger,
                                    status=j.status, error=(j.error or "").splitlines()[0][:200] if j.error else None,
                                    detail=str(j.detail or "")[:200]) for j in jrows]),
                 hide_index=True, use_container_width=True)
    failed = [j for j in jrows if j.error]
    if failed:
        with st.expander("Error details"):
            for j in failed[:10]:
                st.markdown(f"**#{j.id} {j.job} · {fmt_dt(j.started_at)}**")
                st.code(j.error[-2000:], language=None)

    st.subheader("Crawl runs")
    st.dataframe(pd.DataFrame([dict(id=r.id, started=fmt_dt(r.started_at), trigger=r.trigger, status=r.status,
                                    **{k: v for k, v in (r.stats or {}).items() if k != "seconds"}) for r in runs]),
                 hide_index=True, use_container_width=True)

    st.subheader("Free-tier usage (LLM)")
    with get_session() as s:
        calls = s.query(LLMCall.created_at, LLMCall.provider, LLMCall.model, LLMCall.ok, LLMCall.prompt_tokens,
                        LLMCall.completion_tokens).all()
    if calls:
        df = pd.DataFrame(calls, columns=["created", "provider", "model", "ok", "in_tok", "out_tok"])
        df["day"] = pd.to_datetime(df["created"]).dt.date
        agg = df.groupby(["day", "provider", "model"]).agg(calls=("ok", "size"), failed=("ok", lambda x: int((~x).sum())),
                                                           in_tok=("in_tok", "sum"), out_tok=("out_tok", "sum"))
        st.dataframe(agg.reset_index(), hide_index=True, use_container_width=True)
        st.caption("Cost: $0. Groq free tier and Gemini API free tier only; limits are listed in the cost statement.")


# ---------------------------------------------------------------------------

{PAGES[0]: page_setup, PAGES[1]: page_profile, PAGES[2]: page_interview, PAGES[3]: page_stack,
 PAGES[4]: page_sources, PAGES[5]: page_feed, PAGES[6]: page_brief, PAGES[7]: page_settings}[page]()
