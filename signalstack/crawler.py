"""Monitoring crawler: collects new items from every approved source and stores them as evidence records.

Source types
  rss           feed entries (title, link, summary, date)
  news_query    Google News RSS / DuckDuckGo news results for a watch query (last month)
  search_query  web search results for community queries (Reddit/Quora threads are linked, never crawled)
  page          the page is snapshotted; first crawl stores a baseline, later crawls store a diff when the page changes
  upload        internal files are ingested separately (ingest.py), not crawled

Guarantees
  - robots.txt respected, one request per domain every N seconds, identifiable user agent (fetch.py)
  - every record keeps its source, URL, publisher, published date, discovery date and an evidence snippet
  - de-duplication: exact (normalised URL / content hash) is skipped; near-duplicates (same story from another
    publisher) are stored and linked with duplicate_of_id, so corroboration can be counted later
  - one failing source never stops a run; every check is logged (SourceCheck) and source health is updated
"""
from __future__ import annotations

import difflib
import re
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Callable, Optional

import feedparser

from .db import CrawlRun, Record, Snapshot, Source, SourceCheck, get_session
from .fetch import fetch
from . import search as _search
from .search import news_search, web_search
from .textutil import clip, content_hash, domain_of, normalize_url, parse_date

Log = Callable[[str], None]

FEED_LOOKBACK_DAYS = 90       # ignore feed/news items older than this
MAX_ITEMS_PER_SOURCE = 25
MIN_PAGE_CHARS = 200          # less readable text than this -> page probably needs JavaScript
MIN_CHANGE_CHARS = 60         # smaller diffs are treated as noise (timestamps, counters)
DEAD_AFTER_FAILURES = 3
NEAR_DUP_JACCARD = 0.6

_STOP = set("a an the of to in on for and or is are was were be by with from at as its it this that new news".split())


@dataclass
class Item:
    title: str
    url: str
    snippet: str
    publisher: Optional[str] = None
    published: Optional[datetime] = None
    content: Optional[str] = None
    kind: str = "item"


@dataclass
class Collected:
    status: str = "ok"                 # ok | error | blocked_robots | needs_js | not_modified
    http_status: Optional[int] = None
    error: Optional[str] = None
    items: list = field(default_factory=list)
    page_text: Optional[str] = None    # page sources only


# ---------------------------------------------------------------------------
# Collect (network only, no DB) — safe to run in threads
# ---------------------------------------------------------------------------

def _clean_title(title: str, publisher: Optional[str]) -> str:
    title = re.sub(r"\s+", " ", title or "").strip()
    if publisher and title.endswith(f" - {publisher}"):       # Google News appends " - Publisher"
        title = title[: -len(publisher) - 3]
    return title


def _strip_html(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", text or "")).strip()


def collect_rss(src: Source, first_run: bool) -> Collected:
    res = fetch(src.url, extract=False)
    if res.blocked_by_robots:
        return Collected(status="blocked_robots", error=res.error)
    if not res.ok or not res.html:
        return Collected(status="error", http_status=res.status, error=res.error or "empty response")
    feed = feedparser.parse(res.html)
    if not feed.entries:
        return Collected(status="error", http_status=res.status, error="no feed entries (not a valid RSS/Atom feed?)")
    cutoff = datetime.now(timezone.utc) - timedelta(days=FEED_LOOKBACK_DAYS)
    items = []
    for e in feed.entries[:MAX_ITEMS_PER_SOURCE * 2]:
        published = parse_date(e.get("published") or e.get("updated"))
        if published and published < cutoff:   # old archive items are not news, on any run
            continue
        link = e.get("link")
        if not link:
            continue
        summary = _strip_html(e.get("summary") or (e.get("content") or [{}])[0].get("value", ""))
        items.append(Item(title=_clean_title(e.get("title", ""), None), url=link, snippet=clip(summary, 600),
                          publisher=(feed.feed.get("title") or domain_of(src.url))[:300], published=published))
        if len(items) >= MAX_ITEMS_PER_SOURCE:
            break
    return Collected(http_status=res.status, items=items)


def _fresh(items: list) -> list:
    cutoff = datetime.now(timezone.utc) - timedelta(days=FEED_LOOKBACK_DAYS)
    return [i for i in items if i.published is None or i.published >= cutoff]


def collect_news(src: Source) -> Collected:
    results = news_search(src.query or src.url.split(":", 1)[-1], max_results=MAX_ITEMS_PER_SOURCE, timelimit="m")
    items = [Item(title=_clean_title(r.title, r.publisher), url=r.url, snippet=clip(_strip_html(r.snippet), 600),
                  publisher=r.publisher or domain_of(r.url), published=parse_date(r.published)) for r in results if r.url]
    return Collected(items=_fresh(items))


def collect_search(src: Source) -> Collected:
    """Web/community search. Forum threads (site:reddit.com, site:quora.com) are sparse inside one month,
    so widen to the past year when the past month is empty. Results are undated; analysis treats undated
    forum results as community evidence, never as new developments."""
    q = src.query or src.url.split(":", 1)[-1]
    results, window = [], None
    for tl in ("m", "y"):
        results = web_search(q, max_results=15, timelimit=tl)
        if results:
            window = tl
            break
        time.sleep(1.0)
    items = [Item(title=_clean_title(r.title, None), url=r.url, snippet=clip(_strip_html(r.snippet), 600),
                  publisher=domain_of(r.url), published=parse_date(r.published)) for r in results if r.url]
    if not items:
        note = "; ".join(_search.LAST_ERRORS[-3:]) or "no results"
        return Collected(error=f"0 results for past month and past year ({note})"[:500])
    return Collected(items=_fresh(items), error=None if window == "m" else "past month empty; used past-year window")


def collect_page(src: Source) -> Collected:
    res = fetch(src.url)
    if res.blocked_by_robots:
        return Collected(status="blocked_robots", error=res.error)
    if not res.ok:
        return Collected(status="error", http_status=res.status, error=res.error)
    text = (res.text or "").strip()
    if len(text) < MIN_PAGE_CHARS:
        return Collected(status="needs_js", http_status=res.status,
                         error=f"only {len(text)} readable characters; page likely renders with JavaScript")
    return Collected(http_status=res.status, page_text=text)


def collect(src: Source, first_run: bool) -> Collected:
    try:
        if src.source_type == "rss":
            return collect_rss(src, first_run)
        if src.source_type == "news_query":
            return collect_news(src)
        if src.source_type == "search_query":
            return collect_search(src)
        if src.source_type == "page":
            return collect_page(src)
        return Collected(status="error", error=f"unsupported source type {src.source_type}")
    except Exception as exc:  # one bad source must never stop the run
        return Collected(status="error", error=f"{type(exc).__name__}: {exc}"[:500])


# ---------------------------------------------------------------------------
# Change detection for page sources
# ---------------------------------------------------------------------------

def _norm_lines(text: str) -> list[str]:
    lines = []
    for line in (text or "").splitlines():
        line = re.sub(r"\s+", " ", line).strip()
        if len(line) < 3:
            continue
        # mask dates and clock times (they change on every visit); prices and other numbers are kept
        line = re.sub(r"\b\d{1,4}[/.\-]\d{1,2}[/.\-]\d{1,4}\b", "<date>", line)
        line = re.sub(r"\b\d{1,2}:\d{2}(:\d{2})?\s*(am|pm|AM|PM|IST|UTC|GMT)?\b", "<time>", line)
        line = re.sub(r"\b\d+\s+(seconds?|minutes?|mins?|hours?|hrs?|days?)\s+ago\b", "<ago>", line, flags=re.I)
        if re.fullmatch(r"[\d\s/:,.\-<>a-z]*", line) and not re.search(r"[a-z]{3,}", line.replace("<date>", "").replace("<time>", "").replace("<ago>", "")):
            continue
        lines.append(line)
    return lines


def page_diff(old: str, new: str) -> tuple[list[str], list[str]]:
    a, b = _norm_lines(old), _norm_lines(new)
    added, removed = [], []
    for line in difflib.unified_diff(a, b, lineterm="", n=0):
        if line.startswith(("+++", "---", "@@")):
            continue
        if line.startswith("+"):
            added.append(line[1:])
        elif line.startswith("-"):
            removed.append(line[1:])
    return added, removed


def change_item(src: Source, old_text: str, new_text: str) -> Optional[Item]:
    added, removed = page_diff(old_text, new_text)
    if sum(len(x) for x in added + removed) < MIN_CHANGE_CHARS:
        return None
    parts = []
    if added:
        parts.append("ADDED: " + " | ".join(added[:8]))
    if removed:
        parts.append("REMOVED: " + " | ".join(removed[:8]))
    detail = "\n".join(parts)
    return Item(title=f"Change detected: {src.name}", url=src.url, snippet=clip(detail, 900),
                publisher=domain_of(src.url), published=datetime.now(timezone.utc), content=detail[:20000], kind="change")


# ---------------------------------------------------------------------------
# De-duplication
# ---------------------------------------------------------------------------

def _stem(t: str) -> str:
    for suf in ("ies", "es", "s"):
        if t.endswith(suf) and len(t) > len(suf) + 2:
            return t[: -len(suf)] + ("y" if suf == "ies" else "")
    return t


def _title_tokens(title: str) -> frozenset:
    return frozenset(_stem(t) for t in re.findall(r"[a-z0-9]+", (title or "").lower()) if t not in _STOP and len(t) > 1)


def similar_titles(a: frozenset, b: frozenset) -> bool:
    if len(a) < 4 or len(b) < 4:
        return False
    inter = len(a & b)
    return inter / len(a | b) >= NEAR_DUP_JACCARD or (min(len(a), len(b)) >= 5 and inter / min(len(a), len(b)) >= 0.85)


class Deduper:
    """Exact duplicates are skipped; near-duplicate headlines are linked to the first record of the story."""

    def __init__(self, company_id: int, session):
        since = datetime.now(timezone.utc) - timedelta(days=60)
        rows = session.query(Record.id, Record.url_norm, Record.content_hash, Record.title, Record.discovered_at,
                             Record.duplicate_of_id).filter(Record.company_id == company_id).all()
        self.urls = {r.url_norm for r in rows}
        self.hashes = {r.content_hash for r in rows}
        self.recent = [(r.id, _title_tokens(r.title)) for r in rows
                       if r.duplicate_of_id is None and _aware(r.discovered_at) >= since]

    def check(self, url_norm: str, chash: str, title: str, kind: str) -> tuple[bool, Optional[int]]:
        """Returns (is_exact_duplicate, near_duplicate_of_id)."""
        if chash in self.hashes or (kind == "item" and url_norm in self.urls):
            return True, None
        toks = _title_tokens(title)
        if kind == "item" and len(toks) >= 4:
            for rid, other in self.recent:
                if similar_titles(toks, other):
                    return False, rid
        return False, None

    def add(self, rid: int, url_norm: str, chash: str, title: str, dup_of: Optional[int]) -> None:
        self.urls.add(url_norm)
        self.hashes.add(chash)
        if dup_of is None:
            self.recent.append((rid, _title_tokens(title)))


def _aware(dt: Optional[datetime]) -> datetime:
    if dt is None:
        return datetime.min.replace(tzinfo=timezone.utc)
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


# ---------------------------------------------------------------------------
# Run
# ---------------------------------------------------------------------------

def crawl(company_id: int, trigger: str = "manual", source_ids: Optional[list[int]] = None,
          log: Log = print, workers: int = 6) -> int:
    """Crawl all approved sources (or the given ids). Returns the CrawlRun id."""
    started = time.time()
    with get_session() as s:
        run = CrawlRun(company_id=company_id, trigger=trigger, status="running")
        s.add(run)
        s.flush()
        run_id = run.id
        q = s.query(Source).filter(Source.company_id == company_id, Source.status == "approved",
                                   Source.source_type != "upload")
        if source_ids:
            q = q.filter(Source.id.in_(source_ids))
        sources = q.order_by(Source.id).all()
        checked_before = {sid for (sid,) in s.query(SourceCheck.source_id).distinct()}
    log(f"Crawl run #{run_id}: {len(sources)} sources")

    # Network phase. Feeds/pages run in parallel (fetch.py throttles per domain);
    # search-engine queries run one at a time to stay under their rate limits.
    fetchable = [x for x in sources if x.source_type in ("rss", "page")]
    queries = [x for x in sources if x.source_type in ("news_query", "search_query")]
    results: dict[int, Collected] = {}
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(collect, src, src.id not in checked_before): src for src in fetchable}
        for src in queries:
            results[src.id] = collect(src, src.id not in checked_before)
            time.sleep(1.0)
        for fut, src in futures.items():
            results[src.id] = fut.result()

    # Storage phase (single thread)
    totals = dict(sources=len(sources), ok=0, errors=0, items_found=0, new_records=0, duplicates=0,
                  near_duplicates=0, page_changes=0, baselines=0)
    failures = []
    now = datetime.now(timezone.utc)
    with get_session() as s:
        dedup = Deduper(company_id, s)
        for src in sources:
            src = s.get(Source, src.id)
            got = results[src.id]
            items = list(got.items)

            if got.status == "ok" and src.source_type == "page":
                last = (s.query(Snapshot).filter(Snapshot.source_id == src.id)
                        .order_by(Snapshot.fetched_at.desc()).first())
                new_hash = content_hash("\n".join(_norm_lines(got.page_text)))
                if last is None:
                    items.append(Item(title=f"Baseline snapshot: {src.name}", url=src.url,
                                      snippet=clip(got.page_text, 900), publisher=domain_of(src.url),
                                      published=None, content=got.page_text[:20000], kind="baseline"))
                    s.add(Snapshot(source_id=src.id, content_hash=new_hash, text=got.page_text))
                elif last.content_hash != new_hash:
                    ch = change_item(src, last.text, got.page_text)
                    if ch:
                        items.append(ch)
                    s.add(Snapshot(source_id=src.id, content_hash=new_hash, text=got.page_text))
                else:
                    got.status = "not_modified"

            new = dups = near = 0
            for it in items:
                url_norm = normalize_url(it.url)
                chash = content_hash(f"{it.title}\n{it.snippet}" if it.kind == "item" else (it.content or it.snippet))
                exact, dup_of = dedup.check(url_norm, chash, it.title, it.kind)
                if exact:
                    dups += 1
                    continue
                rec = Record(company_id=company_id, source_id=src.id, crawl_run_id=run_id, category=src.category,
                             url=it.url[:1500], url_norm=url_norm[:1500], title=(it.title or it.url)[:1000],
                             publisher=(it.publisher or "")[:300] or None, snippet=it.snippet or "",
                             content=it.content, content_hash=chash, published_at=it.published,
                             discovered_at=now, duplicate_of_id=dup_of, kind=it.kind)
                s.add(rec)
                s.flush()
                dedup.add(rec.id, url_norm, chash, it.title, dup_of)
                new += 1
                near += dup_of is not None
                totals["page_changes"] += it.kind == "change"
                totals["baselines"] += it.kind == "baseline"

            ok = got.status in ("ok", "not_modified")
            s.add(SourceCheck(crawl_run_id=run_id, source_id=src.id, status=got.status, http_status=got.http_status,
                              items_found=len(items), new_items=new, duplicates=dups, error=got.error, checked_at=now))
            src.last_checked_at = now
            if ok:
                src.consecutive_failures = 0
                src.health = "ok"
                if new and any(it.kind != "baseline" for it in items):
                    src.last_new_item_at = now
                totals["ok"] += 1
            else:
                src.consecutive_failures = (src.consecutive_failures or 0) + 1
                if got.status == "blocked_robots":
                    src.health = "blocked"
                elif got.status == "needs_js":
                    src.health = "needs_js"
                elif got.http_status in (404, 410) or src.consecutive_failures >= DEAD_AFTER_FAILURES:
                    src.health = "dead"
                else:
                    src.health = "failing"
                totals["errors"] += 1
                failures.append(f"#{src.id} {src.name}: {got.status} {got.error or ''}".strip())
            totals["items_found"] += len(items)
            totals["new_records"] += new
            totals["duplicates"] += dups
            totals["near_duplicates"] += near
            log(f"  #{src.id:<3} {src.source_type:<12} {got.status:<13} found {len(items):>2}  new {new:>2}  "
                f"dup {dups:>2}  {clip(src.name, 55)}" + (f"  [{clip(got.error, 70)}]" if got.error else ""))

        run = s.get(CrawlRun, run_id)
        totals["seconds"] = round(time.time() - started, 1)
        run.stats = totals
        run.status = "success" if not failures else ("failed" if totals["ok"] == 0 else "partial")
        run.error = "\n".join(failures)[:5000] or None
        run.finished_at = datetime.now(timezone.utc)
    log(f"Run #{run_id} {run.status}: {totals}")
    return run_id
