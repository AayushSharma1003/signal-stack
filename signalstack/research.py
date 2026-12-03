"""Step 2-3: research a company from its website + public web, build the initial profile.

Anti-hallucination: a fact is stored as `verified` only if the quote the LLM cites
can actually be found in the document it cites. Otherwise it is downgraded to `assumption`.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Callable, Optional
from urllib.parse import urljoin, urlparse

from lxml import html as lxml_html

from .db import Company, ProfileItem, get_session
from .fetch import fetch
from .llm import complete_json
from .profile import FIELD_LABELS, add_item
from .search import SearchResult, news_search, web_search
from .textutil import clip, domain_of

PAGE_KEYWORDS = {
    "about": 5, "company": 3, "who-we-are": 5, "story": 3, "team": 3, "founder": 4,
    "service": 5, "product": 5, "solution": 4, "feature": 3, "course": 3, "program": 3,
    "pricing": 5, "plans": 4, "price": 4, "fees": 3,
    "partner": 4, "customer": 3, "case-stud": 3, "testimonial": 3, "review": 2,
    "career": 3, "jobs": 2, "press": 3, "news": 2, "media": 2,
    "how-it-works": 4, "why": 2, "faq": 2, "contact": 1,
}
SKIP_PATTERNS = re.compile(
    r"(login|signin|sign-in|signup|register|cart|checkout|privacy|terms|cookie|\.pdf$|\.jpg$|\.png$|wp-admin|#|mailto:|tel:)",
    re.I,
)
LOW_VALUE_DOMAINS = {
    "youtube.com", "m.youtube.com", "facebook.com", "m.facebook.com", "instagram.com", "pinterest.com",
    "slideshare.net", "twitter.com", "x.com", "tiktok.com", "scribd.com", "issuu.com",
}
MAX_SITE_PAGES = 8
PAGE_CHARS = 1800
SNIPPET_CHARS = 300


@dataclass
class Doc:
    id: str
    url: str
    title: str
    kind: str  # website | web_search | news
    text: str


def _site_links(page_html: str, base_url: str) -> list[str]:
    try:
        tree = lxml_html.fromstring(page_html)
    except Exception:
        return []
    base_domain = domain_of(base_url)
    links = []
    for href in tree.xpath("//a/@href"):
        url = urljoin(base_url, href.strip())
        if domain_of(url) != base_domain or SKIP_PATTERNS.search(url):
            continue
        links.append(url.split("#")[0].rstrip("/"))
    return list(dict.fromkeys(links))


def _sitemap_links(base_url: str, limit: int = 300) -> list[str]:
    root = f"{urlparse(base_url).scheme}://{urlparse(base_url).netloc}"
    res = fetch(urljoin(root, "/sitemap.xml"), extract=False)
    if not res.ok or not res.html:
        return []
    locs = re.findall(r"<loc>\s*(.*?)\s*</loc>", res.html)
    # sitemap index -> follow the first child sitemap only (keeps it cheap)
    if locs and all(l.endswith(".xml") for l in locs[:5]):
        child = fetch(locs[0], extract=False)
        locs = re.findall(r"<loc>\s*(.*?)\s*</loc>", child.html or "") if child.ok else []
    return [l.rstrip("/") for l in locs[:limit] if not SKIP_PATTERNS.search(l)]


def _score_url(url: str) -> int:
    path = urlparse(url).path.lower()
    depth = path.count("/")
    score = sum(w for k, w in PAGE_KEYWORDS.items() if k in path)
    return score - max(0, depth - 2)  # prefer top-level pages


def pick_pages(homepage_html: str, base_url: str) -> list[str]:
    candidates = _site_links(homepage_html, base_url) + _sitemap_links(base_url)
    candidates = list(dict.fromkeys(c for c in candidates if c.rstrip("/") != base_url.rstrip("/")))
    ranked = sorted(candidates, key=_score_url, reverse=True)
    chosen, seen_sections = [], set()
    for url in ranked:
        if _score_url(url) <= 0:
            break
        section = urlparse(url).path.strip("/").split("/")[0]
        if section in seen_sections and len(chosen) >= 4:
            continue  # spread across sections instead of 8 blog posts
        seen_sections.add(section)
        chosen.append(url)
        if len(chosen) >= MAX_SITE_PAGES:
            break
    return chosen


def search_queries(name: str, domain: str) -> list[tuple[str, str]]:
    """(query, kind). Generic templates only: nothing company- or industry-specific."""
    q = f'"{name}"'
    return [
        (f"{q} {domain}", "web_search"),
        (f"{q} reviews", "web_search"),
        (f"{q} founder OR CEO OR funding", "web_search"),
        (f"{q} alternatives OR competitors OR vs", "web_search"),
        (f"{name}", "news"),
    ]


def gather_documents(name: str, url: str, log: Callable[[str], None] = print) -> list[Doc]:
    docs: list[Doc] = []
    home = fetch(url)
    if home.ok and home.text:
        docs.append(Doc("D1", home.final_url or url, home.title or name, "website", clip(home.text, PAGE_CHARS * 2)))
        log(f"Homepage read ({len(home.text)} chars)")
        pages = pick_pages(home.html or "", home.final_url or url)
        for page_url in pages:
            res = fetch(page_url)
            if res.ok and res.text and len(res.text) > 200:
                docs.append(Doc(f"D{len(docs)+1}", page_url, res.title or page_url, "website", clip(res.text, PAGE_CHARS)))
                log(f"Read {page_url}")
            elif res.blocked_by_robots:
                log(f"Skipped (robots.txt): {page_url}")
    else:
        reason = "blocked by robots.txt" if home.blocked_by_robots else (home.error or "no extractable text")
        log(f"Homepage not readable: {reason}")

    domain = domain_of(url)
    seen_urls = {d.url for d in docs}
    for query, kind in search_queries(name, domain):
        results: list[SearchResult] = news_search(query, max_results=8) if kind == "news" else web_search(query, 8)
        for r in results:
            if r.url in seen_urls or not r.snippet or r.domain in LOW_VALUE_DOMAINS:
                continue
            seen_urls.add(r.url)
            text = f"{r.title}. {r.snippet}" + (f" (published {r.published})" if r.published else "")
            docs.append(Doc(f"D{len(docs)+1}", r.url, r.title, kind, clip(text, SNIPPET_CHARS)))
        log(f"Search '{query}': {len(results)} results")
    return docs


EXTRACTION_PROMPT = """You are building a company intelligence profile for {name} ({url}).
Below are numbered documents: pages from the company's own website and public web/news search results.
Search results may be about a DIFFERENT entity with a similar name; ignore anything not clearly about {name}.

Extract facts into these fields (use only the keys listed):
{fields}

Rules:
- status "verified": the document explicitly states it. You MUST give doc_id and an exact quote (5-25 words) copied verbatim from that document.
- status "assumption": a reasonable inference not stated outright. Give your basis in "basis". No quote needed.
- Prefer the company's own website for what they offer; prefer third-party sources for reviews, news and competitors.
- Do not invent numbers, customers, partners or dates.
- Each item must be one specific claim. Several items per field are fine.

Also return:
- "summary": 2-3 sentence plain description of the business.
- "industry": short industry label.
- "knowledge_gaps": 6-10 things you could NOT determine or are only assuming, that the founder could answer and that
  change WHAT this business should monitor: which segments/products drive revenue, which competitors they actually lose
  deals to, which markets/regulations they depend on, current priorities and risks, what decisions they face.
  Not investor metrics (valuation, profitability). Each with "topic" and "why_it_matters" (tie it to monitoring).

JSON shape:
{{"summary": str, "industry": str,
  "items": [{{"field": str, "value": str, "status": "verified"|"assumption", "doc_id": str|null, "quote": str|null, "basis": str|null}}],
  "knowledge_gaps": [{{"topic": str, "why_it_matters": str}}]}}

DOCUMENTS:
{documents}
"""


def quote_supported(quote: Optional[str], doc_text: str) -> bool:
    """True if the cited quote is really in the document (exact after normalisation, or >=85% token overlap)."""
    if not quote:
        return False
    q_tokens = re.sub(r"[^a-z0-9 ]+", " ", quote.lower()).split()
    d_norm = " ".join(re.sub(r"[^a-z0-9 ]+", " ", doc_text.lower()).split())
    if not q_tokens:
        return False
    if " ".join(q_tokens) in d_norm:
        return True
    d_tokens = set(d_norm.split())
    overlap = sum(1 for t in q_tokens if t in d_tokens) / len(q_tokens)
    return overlap >= 0.85 and len(q_tokens) >= 5


def research_company(company_id: int, log: Callable[[str], None] = print) -> dict:
    with get_session() as s:
        company = s.get(Company, company_id)
        name, url = company.name, company.url

    docs = gather_documents(name, url, log)
    if not docs:
        raise RuntimeError("No documents could be collected. Check the URL and network.")
    doc_by_id = {d.id: d for d in docs}
    doc_block = "\n\n".join(f"[{d.id}] ({d.kind}) {d.title}\nURL: {d.url}\n{d.text}" for d in docs)
    fields = "\n".join(f"- {k}: {v}" for k, v in FIELD_LABELS.items() if k in RESEARCH_FIELDS)

    log("Extracting profile with LLM...")
    out = complete_json(
        EXTRACTION_PROMPT.format(name=name, url=url, fields=fields, documents=doc_block),
        purpose="research:extract",
        max_tokens=4000,
    )

    stats = {"verified": 0, "assumption": 0, "downgraded": 0}
    with get_session() as s:  # re-research replaces earlier research-derived items
        for item in s.query(ProfileItem).filter(
            ProfileItem.company_id == company_id,
            ProfileItem.active.is_(True),
            ProfileItem.source_type.in_(["website", "web_search", "inferred"]),
        ):
            item.active = False

    for item in out.get("items", []):
        field, value = item.get("field"), (item.get("value") or "").strip()
        if field not in FIELD_LABELS or not value:
            continue
        doc = doc_by_id.get(item.get("doc_id") or "")
        status = item.get("status")
        if status == "verified" and doc and quote_supported(item.get("quote"), doc.text):
            add_item(company_id, field, value, "verified", doc.kind if doc.kind != "news" else "web_search",
                     source_url=doc.url, evidence=item.get("quote"))
            stats["verified"] += 1
        else:
            if status == "verified":
                stats["downgraded"] += 1
            basis = item.get("basis") or ("Cited quote not found in source" if status == "verified" else None)
            add_item(company_id, field, value, "assumption", "inferred",
                     source_url=doc.url if doc else None, evidence=basis)
            stats["assumption"] += 1

    research = {
        "summary": out.get("summary", ""),
        "industry": out.get("industry", ""),
        "knowledge_gaps": out.get("knowledge_gaps", []),
        "documents": [{"id": d.id, "url": d.url, "title": d.title, "kind": d.kind} for d in docs],
        "stats": stats,
    }
    with get_session() as s:
        company = s.get(Company, company_id)
        company.research = research
        company.stage = "researched"
    log(f"Profile built: {stats['verified']} verified, {stats['assumption']} assumptions "
        f"({stats['downgraded']} claimed-verified facts downgraded: quote not found in source)")
    return research


RESEARCH_FIELDS = [
    "what_they_do", "products_services", "customer_segments", "geography", "business_model", "pricing",
    "positioning", "partners", "traction", "team", "competitors_mentioned", "recent_developments", "industry",
]
