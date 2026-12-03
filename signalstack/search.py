"""Pluggable search layer. Every result comes back in one shape, so providers can be swapped or chained.

Providers (all free, no key needed):
  - web:  DuckDuckGo via the `ddgs` library
  - news: DuckDuckGo news, then Google News RSS as fallback
"""
from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Optional
from urllib.parse import quote_plus

import feedparser

from .textutil import clip, domain_of


@dataclass
class SearchResult:
    title: str
    url: str
    snippet: str
    published: Optional[str]
    publisher: Optional[str]
    provider: str
    query: str

    @property
    def domain(self) -> str:
        return domain_of(self.url)


def _ddgs():
    from ddgs import DDGS

    return DDGS()


TEXT_BACKENDS = ("auto", "duckduckgo", "bing", "brave", "mojeek", "yahoo")
LAST_ERRORS: list[str] = []  # most recent provider errors, for debugging/health display


def web_search(query: str, max_results: int = 10, timelimit: Optional[str] = None) -> list[SearchResult]:
    """timelimit: None | 'd' | 'w' | 'm' | 'y'. Tries several free engines until one returns results."""
    LAST_ERRORS.clear()
    rows: list[dict] = []
    for backend in TEXT_BACKENDS:
        try:
            rows = _ddgs().text(query, max_results=max_results, timelimit=timelimit, backend=backend) or []
        except Exception as exc:
            LAST_ERRORS.append(f"{backend}: {type(exc).__name__}: {str(exc)[:150]}")
            rows = []
            time.sleep(1)
        if rows:
            break
        LAST_ERRORS.append(f"{backend}: 0 results")
    out = []
    for r in rows:
        url = r.get("href") or r.get("url") or r.get("link")
        if not url or "bing.com/aclick" in url or "duckduckgo.com/y.js" in url:  # sponsored ad redirects
            continue
        out.append(
            SearchResult(
                title=r.get("title", ""),
                url=url,
                snippet=clip(r.get("body", ""), 500),
                published=None,
                publisher=None,
                provider="ddgs_web",
                query=query,
            )
        )
    return out


def news_search_ddgs(query: str, max_results: int = 15, timelimit: Optional[str] = "m") -> list[SearchResult]:
    try:
        rows = _ddgs().news(query, max_results=max_results, timelimit=timelimit) or []
    except Exception:
        rows = []
    out = []
    for r in rows:
        url = r.get("url") or r.get("href")
        if not url:
            continue
        out.append(
            SearchResult(
                title=r.get("title", ""),
                url=url,
                snippet=clip(r.get("body", ""), 500),
                published=r.get("date"),
                publisher=r.get("source"),
                provider="ddgs_news",
                query=query,
            )
        )
    return out


def google_news_rss_url(query: str, country: str = "IN", lang: str = "en") -> str:
    return f"https://news.google.com/rss/search?q={quote_plus(query)}&hl={lang}-{country}&gl={country}&ceid={country}:{lang}"


def news_search_google_rss(query: str, max_results: int = 20, country: str = "IN") -> list[SearchResult]:
    """Google News RSS links are news.google.com redirects; they still open the original article in a browser."""
    from .fetch import fetch

    res = fetch(google_news_rss_url(query, country), extract=False)  # robots.txt + rate limit respected
    if not res.ok or not res.html:
        LAST_ERRORS.append(f"google_news_rss: {res.error}")
        return []
    feed = feedparser.parse(res.html)
    out = []
    for e in feed.entries[:max_results]:
        src = e.get("source") or {}
        out.append(
            SearchResult(
                title=e.get("title", ""),
                url=e.get("link", ""),
                snippet=clip(e.get("summary", ""), 500),
                published=e.get("published"),
                publisher=src.get("title") if isinstance(src, dict) else None,
                provider="google_news_rss",
                query=query,
            )
        )
    return out


def news_search(query: str, max_results: int = 15, timelimit: Optional[str] = "m") -> list[SearchResult]:
    results = news_search_ddgs(query, max_results=max_results, timelimit=timelimit)
    if len(results) < 3:
        results += news_search_google_rss(query, max_results=max_results)
    return results


def multi_search(queries: list[str], per_query: int = 8, news: bool = False) -> list[SearchResult]:
    """Run several queries and merge, de-duplicating by URL."""
    seen, merged = set(), []
    for q in queries:
        batch = news_search(q, per_query) if news else web_search(q, per_query)
        for r in batch:
            if r.url not in seen:
                seen.add(r.url)
                merged.append(r)
        time.sleep(1.0)  # be gentle with free search endpoints
    return merged
