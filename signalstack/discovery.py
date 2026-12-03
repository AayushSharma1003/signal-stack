"""Step 5: build the Signal Stack — discover competitors and justified sources for one company.

Nothing is hard-coded per company or industry:
  1. LLM reads the profile + interview and writes a search plan (queries per category).
  2. Queries run on free search; results are the candidate pool.
  3. Competitors are extracted from real search snippets; a name is kept only if it appears in the cited snippet.
  4. Every candidate source is test-run once: we MEASURE recency (items in last 30 days) instead of guessing it.
  5. Credibility comes from deterministic source-type rules; specificity + reason come from the LLM.
  6. Sources are saved as `proposed`; the founder approves them (dashboard or CLI).

Sites whose robots.txt disallows crawling (e.g. Reddit) are never fetched. Customer conversations there are
monitored through search-engine results (title + snippet + link), which is reported as such.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from typing import Callable, Optional
from urllib.parse import urlparse

from .db import Company, Competitor, Source, get_session
from .fetch import allowed_by_robots, fetch
from .research import _site_links
from .llm import complete_json
from .profile import profile_text
from .search import SearchResult, news_search, web_search
from .textutil import clip, domain_of, parse_date

Log = Callable[[str], None]

# ---------------------------------------------------------------------------
# Credibility tiers: deterministic and explainable (kept separate from LLM judgement)
# ---------------------------------------------------------------------------
GOV_PATTERNS = re.compile(r"((^|\.)(gov|gouv|govt|nic|mil)(\.[a-z]{2,3})?$|(^|\.)gc\.ca$|(^|\.)europa\.eu$)")
OFFICIAL_DOMAINS = {"canada.ca", "gov.au", "auswaertiges-amt.de", "bund.de", "bundesregierung.de", "bamf.de", "daad.de",
                    "make-it-in-germany.com", "service.berlin.de", "ec.europa.eu", "eu", "immigration.govt.nz",
                    "irishimmigration.ie", "ukri.org", "britishcouncil.org", "unesco.org", "oecd.org", "un.org",
                    # central banks / financial regulators and market infrastructure without .gov domains
                    "rbi.org.in", "npci.org.in", "fca.org.uk", "bankofengland.co.uk", "ecb.europa.eu", "bis.org",
                    "imf.org", "worldbank.org", "fatf-gafi.org", "irdai.gov.in", "pfrda.org.in", "ifsca.gov.in",
                    "bnm.gov.my", "mas.gov.sg", "fintrac-canafe.canada.ca", "fsb.org", "iosco.org"}
EDU_PATTERNS = re.compile(r"((^|\.)edu(\.[a-z]{2})?$|(^|\.)ac\.[a-z]{2}$)")
FORUMS = {"reddit.com", "quora.com", "stackexchange.com", "stackoverflow.com", "news.ycombinator.com"}
REVIEW_SITES = {"trustpilot.com", "g2.com", "capterra.com", "glassdoor.com", "glassdoor.co.in", "ambitionbox.com",
                "mouthshut.com", "sitejabber.com", "producthunt.com", "justdial.com"}
SOCIAL = {"youtube.com", "facebook.com", "instagram.com", "pinterest.com", "slideshare.net", "twitter.com", "x.com",
          "tiktok.com", "linkedin.com"}


def credibility_for(url: str, source_type: str, company_domain: str, competitor_domains: set[str]) -> tuple[float, str]:
    d = domain_of(url)
    if source_type == "news_query":
        return 0.7, "news aggregate (per-article publisher varies)"
    if GOV_PATTERNS.search(d) or d in OFFICIAL_DOMAINS or d.endswith(".canada.ca"):
        return 0.95, "official / government"
    if EDU_PATTERNS.search(d):
        return 0.85, "academic institution"
    if d == company_domain or d in competitor_domains:
        return 0.85, "primary (company's own channel)"
    if any(d == f or d.endswith("." + f) for f in REVIEW_SITES):
        return 0.55, "review platform"
    if any(d == f or d.endswith("." + f) for f in FORUMS) or source_type == "search_query":
        return 0.45, "community / forum"
    if any(d == f or d.endswith("." + f) for f in SOCIAL):
        return 0.35, "social media"
    return 0.6, "publication / blog"


def fix_dashes(t) -> str:
    if isinstance(t, (list, tuple)):          # LLMs sometimes return a list where a string was asked for
        t = " ".join(str(x) for x in t[:1])
    return re.sub(r"[\u2010\u2011\u2012\u2013\u2014]", "-", str(t or ""))


def clean_query(q: str, keep_site: bool) -> str:
    q = fix_dashes(q)
    """Drop stale years; drop site: operators where they don't work (news queries)."""
    q = re.sub(r"\b20(?:0\d|1\d|2[0-5])\b", "", q)
    if not keep_site:
        q = re.sub(r"\bsite:\S+", "", q)
    return re.sub(r"\s+", " ", q.replace('"', "")).strip() if not keep_site else re.sub(r"\s+", " ", q).strip()


# ---------------------------------------------------------------------------
# 1. Search plan
# ---------------------------------------------------------------------------
PLAN_PROMPT = """You are designing the intelligence-source plan for {name}. Today's date is {today}.
Never put a year in a query unless it is {year} or later; prefer no year at all (we want the latest information).

COMPANY PROFILE (research + founder interview):
{profile}

Write search queries that will find where intelligence about THIS business actually lives.
Return JSON:
{{
 "competitor_queries": 5 queries to find direct competitors and substitutes (e.g. "<category> platforms <geography>",
     "<company> alternatives", "best <service> for <segment>"),
 "customer_queries": 6 queries to find where THEIR CUSTOMERS discuss the problems this company solves, written in customer
     language (problems, complaints, questions — not the company name). At least 3 must target communities using
     "site:reddit.com" or "site:quora.com". Others can target review/forum sites relevant to this market.
 "industry_term": 2-3 plain words naming this company's industry (e.g. "study abroad"), added to competitor news queries
     so ambiguous names ("Global Reach") don't return unrelated news.
 "official_queries": 6 queries that find OFFICIAL pages of the governments, regulators, universities' bodies or industry
     associations that publish rules and announcements affecting THIS business (e.g. "<country> immigration department student
     visa updates"). One per key market/geography/regulator.
 "market_queries": 4 queries for industry, economic and technology developments that materially affect THIS business
     (demand drivers, consolidation, new entrants). Not generic industry news.
 "news_watch": 10 ongoing news watches, each {{"category": "market"|"customers", "query": short plain news query (NO site:
     operators, NO quotes, NO years), "why": one sentence linking it to this company's business}}. Cover each key
     geography/regulator and each major risk or demand driver from the profile.
}}
Queries must be short (3-8 words), search-engine style, and specific to this company's segments and geographies.
{focus}"""

FOCUS_BLOCK = """
PRIORITY FOR THIS RUN — the business context changed and/or the audit found coverage gaps:
{focus}
The company ALREADY monitors the sources listed below. At least half of competitor_queries, customer_queries,
official_queries, market_queries and news_watch must target the priority items above (new geographies, regulators,
segments, competitors, channels). Do not write queries for topics the existing sources already cover.
EXISTING SOURCES:
{existing}
"""


def _existing_names(company_id: int) -> str:
    with get_session() as s:
        rows = [f"- ({x.category}) {clip(x.name, 90)}" for x in
                s.query(Source).filter(Source.company_id == company_id, Source.status == "approved")]
    return "\n".join(rows[:60]) or "(none)"


def _focus_text(company_id: int, focus: str) -> str:
    return FOCUS_BLOCK.format(focus=focus.strip(), existing=_existing_names(company_id)) if focus.strip() else ""


def make_plan(company_id: int, focus: str = "") -> dict:
    with get_session() as s:
        name = s.get(Company, company_id).name
    now = datetime.now(timezone.utc)
    plan = complete_json(PLAN_PROMPT.format(name=name, profile=profile_text(company_id), today=now.date().isoformat(),
                                            year=now.year, focus=_focus_text(company_id, focus)),
                        purpose="discovery:plan", max_tokens=2500)
    for key in ("competitor_queries", "customer_queries", "market_queries", "official_queries"):
        plan[key] = [clean_query(q, key == "customer_queries") for q in plan.get(key, []) if q]
    for w in plan.get("news_watch", []):
        w["query"] = clean_query(w.get("query", ""), False)
    return plan


# ---------------------------------------------------------------------------
# 2. Competitors
# ---------------------------------------------------------------------------
COMPETITOR_PROMPT = """Identify the real competitors and substitutes of {name} ({domain}).

COMPANY PROFILE:
{profile}

SEARCH SNIPPETS (numbered):
{snippets}

Return JSON {{"competitors": [{{"name": str, "website": str|null, "kind": "direct"|"indirect"|"substitute",
 "description": "what they offer, one sentence", "why_relevant": "why they matter to {name} specifically: overlapping
 segment / geography / offer", "evidence_ids": ["S3", ...]}}]}}
Rules:
- 5 to 10 entries. Only organisations NAMED in the snippets or in the profile. Cite the snippet ids where each is named.
- Exclude {name} itself, directories, news sites, and generic articles.
- A substitute is a different way customers solve the same problem (e.g. doing it themselves, a different channel).
"""


def _name_in(name: str, text: str) -> bool:
    core = re.sub(r"\b(inc|ltd|llc|pvt|private|limited|the|com|in)\b", " ", name.lower())
    tokens = [t for t in re.split(r"[^a-z0-9]+", core) if len(t) > 2]
    t = text.lower().replace(" ", "")
    return bool(tokens) and all(tok in text.lower() or tok in t for tok in tokens)


def discover_competitors(company_id: int, queries: list[str], log: Log) -> list[int]:
    with get_session() as s:
        company = s.get(Company, company_id)
        name, domain = company.name, domain_of(company.url)
    pool: list[SearchResult] = []
    seen = set()
    for q in queries[:6]:
        for r in web_search(q, 8):
            if r.url not in seen and r.domain != domain:
                seen.add(r.url)
                pool.append(r)
        log(f"Competitor search '{q}'")
    snippets = {f"S{i+1}": r for i, r in enumerate(pool[:45])}
    snippet_block = "\n".join(f"[{k}] {r.title} | {r.url}\n{clip(r.snippet, 260)}" for k, r in snippets.items())
    profile = profile_text(company_id)
    out = complete_json(
        COMPETITOR_PROMPT.format(name=name, domain=domain, profile=profile, snippets=snippet_block),
        purpose="discovery:competitors", max_tokens=2500,
    )
    ids = []
    with get_session() as s:
        s.query(Competitor).filter(Competitor.company_id == company_id, Competitor.status == "proposed").delete()
        known = [c.name for c in s.query(Competitor).filter(Competitor.company_id == company_id)]
    for c in out.get("competitors", [])[:10]:
        cname = fix_dashes((c.get("name") or "").strip())
        if not cname or _name_in(name, cname):
            continue
        if any(_name_in(cname, k) or _name_in(k, cname) for k in known):
            continue  # already tracked (re-discovery during the monthly audit)
        cited = [snippets[e] for e in c.get("evidence_ids", []) if e in snippets]
        evidence_text = " ".join(f"{r.title} {r.snippet}" for r in cited)
        if not (_name_in(cname, evidence_text) or _name_in(cname, profile)):
            log(f"  dropped '{cname}': not found in cited evidence")
            continue
        website = c.get("website") or ""
        if website and not website.startswith("http"):
            website = "https://" + website
        if not website:
            hit = next((r for r in web_search(f"{cname} official site", 3) if _name_in(cname, r.domain + r.title)), None)
            website = f"https://{hit.domain}" if hit else ""
        with get_session() as s:
            comp = Competitor(
                company_id=company_id, name=cname, website=website or None, kind=c.get("kind") or "direct",
                description=c.get("description"), why_relevant=c.get("why_relevant"),
                evidence_url=cited[0].url if cited else None, status="proposed",
            )
            s.add(comp)
            s.flush()
            ids.append(comp.id)
        log(f"  competitor: {cname} ({website or 'no site found'})")
    return ids


# ---------------------------------------------------------------------------
# 3. Candidate sources (+ measured recency)
# ---------------------------------------------------------------------------
def _recency_from_results(results: list[SearchResult]) -> tuple[float, int, Optional[str]]:
    now = datetime.now(timezone.utc)
    dates = [d for d in (parse_date(r.published) for r in results) if d]
    recent = [d for d in dates if now - d <= timedelta(days=30)]
    latest = max(dates).date().isoformat() if dates else None
    return min(1.0, len(recent) / 5), len(recent), latest


WATCH_KEYWORDS = {"pricing": 6, "price": 5, "fee": 5, "plan": 4, "offer": 4, "news": 5, "press": 5, "blog": 4,
                  "update": 4, "announcement": 4, "service": 3, "program": 2}


def _tokens(url: str) -> list[str]:
    path = urlparse(url).path.lower()
    raw = [t for t in re.split(r"[/\-_.]+", path) if t]
    return raw + [t[:-1] for t in raw if t.endswith("s") and t[:-1] not in raw]   # keep 'news'/'press' and add singulars


def _watch_kind(url: str) -> Optional[str]:
    toks = set(_tokens(url))
    best = max(((w, k) for k, w in WATCH_KEYWORDS.items() if k in toks), default=None)
    return best[1] if best else None


def _watch_score(url: str) -> int:
    """Score by whole path words (so 'express' is not 'press', 'feed' is not 'fee'); penalise articles and feeds."""
    path = urlparse(url).path.lower()
    toks = set(_tokens(url))
    score = sum(w for k, w in WATCH_KEYWORDS.items() if k in toks)
    if any(t in toks for t in ("feed", "rss", "xml", "atom", "sitemap")):
        score -= 20
    if any(seg.count("-") >= 4 for seg in path.split("/")):   # long slug = a single article, not a hub page
        score -= 10
    return score - max(0, path.count("/") - 2)


def _rss_link(page_html: str) -> Optional[str]:
    m = re.search(r'<link[^>]+type="application/(?:rss|atom)\+xml"[^>]*>', page_html or "", re.I)
    if not m:
        return None
    href = re.search(r'href="([^"]+)"', m.group(0))
    return href.group(1) if href else None


def build_candidates(company_id: int, plan: dict, competitor_ids: list[int], log: Log) -> list[dict]:
    with get_session() as s:
        company = s.get(Company, company_id)
        company_domain = domain_of(company.url)
        competitors = [s.get(Competitor, i) for i in competitor_ids]
    cands: list[dict] = []

    # Competitors: news watch per competitor + their website for change detection (+ blog RSS if advertised)
    for comp in competitors:
        cname = fix_dashes(comp.name)
        term = fix_dashes(plan.get("industry_term") or "").strip()[:40]
        q = f'"{cname}" {term}'.strip()
        res = news_search(q, max_results=10)
        score, n_recent, latest = _recency_from_results(res)
        cands.append(dict(category="competitors", name=f"News: {cname}", url=f"newsquery:{q}",
                          source_type="news_query", query=q, competitor_id=comp.id, discovered_via="competitor discovery",
                          recency=score, test=f"{len(res)} results, {n_recent} in last 30 days, latest {latest}",
                          samples=[r.title for r in res[:3]]))
        if comp.website:
            page = fetch(comp.website)
            if page.ok:
                rss = _rss_link(page.html or "")
                if rss:
                    rss = rss if rss.startswith("http") else comp.website.rstrip("/") + "/" + rss.lstrip("/")
                    cands.append(dict(category="competitors", name=f"{comp.name} blog/updates feed", url=rss,
                                      source_type="rss", competitor_id=comp.id, discovered_via=comp.website,
                                      recency=0.5, test="RSS feed advertised on homepage", samples=[]))
                links = _site_links(page.html or "", page.final_url or comp.website)
                ranked = sorted(links, key=_watch_score, reverse=True)
                picked = [u for u in ranked if _watch_score(u) > 0][:2] or [page.final_url or comp.website]
                for u in picked:
                    kind = _watch_kind(u) or "page"
                    cands.append(dict(category="competitors", name=f"{comp.name} {kind} page (change detection)", url=u,
                                      source_type="page", competitor_id=comp.id, discovered_via="competitor website",
                                      recency=0.5, hint="Monitored for changes to pricing, offers, services and announcements",
                                      test=f"linked from homepage; {len(page.text or '')} chars readable on homepage",
                                      samples=[u]))
            elif page.blocked_by_robots:
                log(f"  {comp.name} website disallows crawling; monitoring via news only")
        log(f"Competitor sources for {comp.name}")

    # Customers: community searches (search-result monitoring) + review/forum pages that allow crawling
    for q in plan.get("customer_queries", [])[:6]:
        res = web_search(q, 10, timelimit="y")
        if not res:
            continue
        cands.append(dict(category="customers", name=f"Community search: {q}", url=f"searchquery:{q}",
                          source_type="search_query", query=q, discovered_via=q, recency=0.5,
                          test=f"{len(res)} results in past year", samples=[r.title for r in res[:3]]))
        for r in res[:4]:
            if any(r.domain == f or r.domain.endswith("." + f) for f in REVIEW_SITES) and allowed_by_robots(r.url):
                cands.append(dict(category="customers", name=f"{r.domain}: {clip(r.title, 60)}", url=r.url,
                                  source_type="page", discovered_via=q, recency=0.5,
                                  test="review page, crawl allowed by robots.txt", samples=[r.title]))
        log(f"Customer search '{q}': {len(res)} results")

    # Market: news watches + authoritative pages/feeds from market searches
    for w in plan.get("news_watch", [])[:6]:
        q = w.get("query", "").strip()
        if not q:
            continue
        res = news_search(q, max_results=10)
        score, n_recent, latest = _recency_from_results(res)
        cat = w.get("category") if w.get("category") in ("market", "customers") else "market"
        cands.append(dict(category=cat, name=f"News watch: {q}", url=f"newsquery:{q}", source_type="news_query",
                          query=q, discovered_via="search plan", recency=score, hint=w.get("why"),
                          test=f"{len(res)} results, {n_recent} in last 30 days, latest {latest}",
                          samples=[r.title for r in res[:3]]))
        log(f"News watch '{q}': {n_recent} recent")
    # Official pages (government / regulator / academic bodies): monitored for change
    for q in plan.get("official_queries", [])[:6]:
        res = web_search(q, 10)
        official = [r for r in res if (GOV_PATTERNS.search(r.domain) or EDU_PATTERNS.search(r.domain))
                    or r.domain in OFFICIAL_DOMAINS or r.domain.endswith(".canada.ca")]
        official = [r for r in official if urlparse(r.url).path.strip("/")]   # homepages are too noisy to monitor
        for r in official[:2]:
            pg = fetch(r.url)
            feed = _rss_link(pg.html or "") if pg.ok else None
            if feed:
                feed = feed if feed.startswith("http") else f"https://{r.domain}/" + feed.lstrip("/")
                cands.append(dict(category="market", name=f"{r.domain} updates feed", url=feed, source_type="rss",
                                  discovered_via=q, recency=0.5, test="official feed advertised on the page", samples=[r.title]))
            cands.append(dict(category="market", name=f"{r.domain}: {clip(r.title, 60)}", url=r.url, source_type="page",
                              discovered_via=q, recency=0.5, test="official source found via targeted search",
                              hint="Official page: monitored for rule or policy changes", samples=[r.title]))
        log(f"Official-source search '{q}': {len(official)} official results")

    # Industry/tech sources: only publishers that offer a feed (one-off articles never update, so are not sources)
    for q in plan.get("market_queries", [])[:4]:
        res = web_search(q, 10)
        tried = 0
        for r in res:
            if r.domain in SOCIAL or r.domain == company_domain or tried >= 4:
                continue
            tried += 1
            page = fetch(r.url)
            rss = _rss_link(page.html or "") if page.ok else None
            if rss:
                rss = rss if rss.startswith("http") else f"https://{r.domain}/" + rss.lstrip("/")
                cands.append(dict(category="market", name=f"{r.domain} feed", url=rss, source_type="rss",
                                  discovered_via=q, recency=0.5, test=f"publisher feed found via '{q}'",
                                  samples=[r.title]))
        log(f"Market search '{q}'")

    # De-duplicate by URL
    seen, unique = set(), []
    for c in cands:
        if c["url"] not in seen:
            seen.add(c["url"])
            unique.append(c)
    return unique


# ---------------------------------------------------------------------------
# 4. LLM evaluation: specificity + company-specific reason
# ---------------------------------------------------------------------------
EVAL_PROMPT = """You are curating the intelligence sources for {name}. Monitoring everything is useless; each source must earn its place.

COMPANY PROFILE:
{profile}

CANDIDATE SOURCES:
{candidates}

For EACH candidate return {{"id": str, "include": bool, "specificity": 0-1, "reason": str}}.
- specificity: how directly it covers this company's actual problem space (1 = squarely on their customers/market/competitors).
- reason: one sentence saying what decision-relevant intelligence it will provide for {name} specifically
  (mention the segment, geography, competitor or risk). If excluded, say why (too generic, off-topic, duplicate, low quality).
- Sources are monitored over time: feeds, news queries and search queries bring new items; "page" sources are re-checked
  for changes (pricing, offers, rules, announcements). Judge a page by whether a CHANGE on it would matter, not by whether
  it has changed yet. A competitor's pricing/services/news page or an official rule page is worth keeping.
- Exclude generic listicles, SEO content farms, one-off articles that will never update, ads, and anything off-topic.
{focus}Return JSON {{"evaluations": [...]}}.
"""

EVAL_FOCUS = """- THIS RUN fills specific gaps: {focus}
  Prefer candidates that cover these. Exclude a candidate that only repeats what an existing source already covers
  (same regulator, same competitor, same topic). Existing sources:
{existing}
"""


def evaluate_candidates(company_id: int, cands: list[dict], log: Log, focus: str = "") -> list[dict]:
    with get_session() as s:
        name = s.get(Company, company_id).name
    profile = profile_text(company_id)
    focus_txt = EVAL_FOCUS.format(focus=focus.strip(), existing=_existing_names(company_id)) if focus.strip() else ""
    evaluated: dict[str, dict] = {}
    for start in range(0, len(cands), 12):
        batch = cands[start : start + 12]
        block = "\n".join(
            f"[C{start+i+1}] category={c['category']} type={c['source_type']} | {c['name']} | {c['url']}"
            + (f"\n   hint: {c['hint']}" if c.get("hint") else "")
            + f"\n   test run: {c['test']}"
            + (f"\n   samples: {' || '.join(clip(x, 80) for x in c['samples'][:3])}" if c.get("samples") else "")
            for i, c in enumerate(batch)
        )
        out = complete_json(EVAL_PROMPT.format(name=name, profile=profile, candidates=block, focus=focus_txt),
                            purpose="discovery:evaluate", max_tokens=2500)
        for e in out.get("evaluations", []):
            evaluated[str(e.get("id"))] = e
        log(f"Evaluated candidates {start+1}-{start+len(batch)}")
    for i, c in enumerate(cands):
        e = evaluated.get(f"C{i+1}", {})
        c["include"] = bool(e.get("include", False))
        c["specificity"] = float(e.get("specificity") or 0)
        c["reason"] = e.get("reason") or "Not evaluated"
    return cands


# ---------------------------------------------------------------------------
# 5. Orchestration
# ---------------------------------------------------------------------------
INTERNAL_PROMPT = """Based on this profile and founder interview for {name}, list 3-5 internal data sources the founder should
upload so the intelligence system can spot objections, lost-deal reasons, product requests and sales patterns.
Return JSON {{"internal": [{{"name": str, "reason": str}}]}} — e.g. "CRM export of lost leads (CSV)".
PROFILE:
{profile}
"""


_STOP = {"the", "and", "for", "news", "watch", "india", "indian", "with", "from", "community", "search", "site"}


def _qtokens(text: str) -> set[str]:
    words = re.findall(r"[a-z0-9]+", (text or "").lower())
    return {w[:-1] if w.endswith("s") and len(w) > 4 else w for w in words if len(w) > 2 and w not in _STOP}


def _reg_domain(url: str) -> str:
    parts = domain_of(url).split(".")
    if len(parts) >= 3 and len(parts[-1]) == 2 and parts[-2] in {"gov", "co", "ac", "org", "net", "nic", "edu", "com", "gob", "go"}:
        return ".".join(parts[-3:])
    return ".".join(parts[-2:])


def _norm_url(url: str) -> str:
    u = re.sub(r"^https?://(www\.)?", "", (url or "").lower()).split("#")[0].split("?")[0]
    return u.rstrip("/")


def overlaps_existing(c: dict, existing: list) -> Optional[int]:
    """Id of an existing source this candidate would duplicate (same page, same site, or near-identical query)."""
    for x in existing:
        if c["source_type"] in ("news_query", "search_query") and x.source_type == c["source_type"]:
            a, b = _qtokens(c.get("query") or c["name"]), _qtokens(x.query or x.name)
            if a and b and len(a & b) / len(a | b) >= 0.6:
                return x.id
        elif c["source_type"] in ("page", "rss") and x.source_type in ("page", "rss"):
            if _norm_url(c["url"]) == _norm_url(x.url):
                return x.id
            if (c["source_type"] == "page" and x.source_type == "page" and x.status == "approved"
                    and _reg_domain(c["url"]) == _reg_domain(x.url) and c["category"] == x.category):
                return x.id   # the site is already watched for changes; a second page adds little
    return None


def discover(company_id: int, log: Log = print, focus: str = "") -> dict:
    """focus: change note / audit coverage gaps. When given, the plan targets them and skips what is already covered."""
    log("Planning searches...")
    plan = make_plan(company_id, focus)
    log("Discovering competitors...")
    competitor_ids = discover_competitors(company_id, plan.get("competitor_queries", []), log)
    log("Building and test-running candidate sources...")
    cands = build_candidates(company_id, plan, competitor_ids, log)
    log(f"{len(cands)} candidates; evaluating relevance...")
    cands = evaluate_candidates(company_id, cands, log, focus)

    with get_session() as s:
        company = s.get(Company, company_id)
        company_domain = domain_of(company.url)
        name = company.name
        comp_domains = {domain_of(c.website) for c in s.query(Competitor).filter(Competitor.company_id == company_id) if c.website}
        # re-discovery replaces previous proposals but never touches approved/removed history
        s.query(Source).filter(Source.company_id == company_id, Source.status.in_(("proposed", "rejected"))).delete(
            synchronize_session=False)
        kept = s.query(Source).filter(Source.company_id == company_id).all()
        existing = {src.url for src in kept}
        active = [x for x in kept if x.status in ("approved", "removed")]
        saved = skipped = 0
        for c in cands:
            if c["url"] in existing:
                continue
            dup = overlaps_existing(c, active)
            if dup is not None:
                skipped += 1
                log(f"  skip (overlaps source #{dup}): {c['name']}")
                continue
            cred, tier = credibility_for(c["url"], c["source_type"], company_domain, comp_domains)
            s.add(Source(
                company_id=company_id, category=c["category"], name=clip(c["name"], 290), url=c["url"],
                source_type=c["source_type"], query=c.get("query"), competitor_id=c.get("competitor_id"),
                reason=c["reason"], specificity=c["specificity"], recency=c["recency"], credibility=cred,
                credibility_tier=tier, status="proposed" if c["include"] else "rejected",
                discovered_via=clip(c.get("discovered_via") or "", 490),
            ))
            saved += 1

    internal = complete_json(INTERNAL_PROMPT.format(name=name, profile=profile_text(company_id)),
                             purpose="discovery:internal", fast=True).get("internal", [])
    with get_session() as s:
        for item in internal[:5]:
            url = f"upload:{item.get('name', 'internal')}"
            if not s.query(Source).filter(Source.company_id == company_id, Source.url == url).first():
                s.add(Source(company_id=company_id, category="internal", name=clip(item.get("name", ""), 290), url=url,
                             source_type="upload", reason=item.get("reason", ""), specificity=1.0, credibility=0.9,
                             credibility_tier="internal (first-party data)", status="proposed", health="awaiting_upload"))
        company = s.get(Company, company_id)
        company.research = {**(company.research or {}), "discovery_plan": plan}
        company.stage = "stack_built"

    recommended = sum(1 for c in cands if c["include"])
    log(f"Done: {len(competitor_ids)} competitors, {recommended} recommended sources ({skipped} overlapping skipped), "
        f"{len(cands) - recommended} rejected with reasons, {len(internal)} internal inputs suggested")
    return {"competitors": len(competitor_ids), "recommended": recommended, "candidates": len(cands), "skipped_overlap": skipped}


def approve(company_id: int, source_ids: Optional[list[int]] = None) -> int:
    """Approve proposed sources (all, or the given ids). Approved competitors follow their sources."""
    now = datetime.now(timezone.utc)
    with get_session() as s:
        q = s.query(Source).filter(Source.company_id == company_id, Source.status == "proposed")
        if source_ids is not None:
            q = q.filter(Source.id.in_(source_ids))
        n = 0
        for src in q:
            src.status, src.approved_at = "approved", now
            n += 1
            if src.competitor_id:
                comp = s.get(Competitor, src.competitor_id)
                if comp:
                    comp.status = "approved"
        return n


def set_status(source_id: int, status: str) -> None:
    """Dashboard: approve / reject / remove a single source; manual additions use add_source()."""
    with get_session() as s:
        src = s.get(Source, source_id)
        src.status = status
        if status == "approved":
            src.approved_at = datetime.now(timezone.utc)


def add_source(company_id: int, category: str, url: str, name: str, reason: str) -> int:
    """Manual source addition from the Source Manager."""
    with get_session() as s:
        company = s.get(Company, company_id)
        prefixes = {"newsquery:": "news_query", "searchquery:": "search_query", "upload:": "upload"}
        source_type = next((t for p, t in prefixes.items() if url.startswith(p)), None)
        if source_type is None:
            source_type = "rss" if re.search(r"(rss|feed|atom|\.xml)", url, re.I) else "page"
        cred, tier = credibility_for(url, source_type, domain_of(company.url), set())
        src = Source(company_id=company_id, category=category, name=name, url=url, source_type=source_type,
                     reason=reason, specificity=None, recency=None, credibility=cred, credibility_tier=tier,
                     status="approved", approved_at=datetime.now(timezone.utc), discovered_via="manual")
        s.add(src)
        s.flush()
        return src.id
