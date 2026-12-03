"""Polite HTTP fetcher: robots.txt check, per-domain rate limit, identifiable user agent, text extraction.

Never bypasses logins, paywalls, CAPTCHAs or robots.txt disallows.
"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import Optional
from urllib.parse import urljoin, urlparse
from urllib.robotparser import RobotFileParser

import requests
import trafilatura
from lxml import html as lxml_html

from .config import settings
from .textutil import domain_of

_session = requests.Session()
_session.headers.update({"User-Agent": settings.user_agent, "Accept-Language": "en"})

_robots_cache: dict[str, Optional[RobotFileParser]] = {}
_last_hit: dict[str, float] = {}
_lock = threading.Lock()


@dataclass
class FetchResult:
    url: str
    ok: bool
    status: Optional[int] = None
    final_url: Optional[str] = None
    html: Optional[str] = None
    text: Optional[str] = None
    title: Optional[str] = None
    published: Optional[str] = None
    error: Optional[str] = None
    blocked_by_robots: bool = False
    meta: dict = field(default_factory=dict)


def _robots_for(url: str) -> Optional[RobotFileParser]:
    p = urlparse(url)
    base = f"{p.scheme}://{p.netloc}"
    if base in _robots_cache:
        return _robots_cache[base]
    parser: Optional[RobotFileParser] = RobotFileParser()
    try:
        r = _session.get(urljoin(base, "/robots.txt"), timeout=settings.http_timeout)
        if r.status_code >= 400:
            parser = None  # no robots.txt (or unreadable) -> allowed by convention
        else:
            parser.parse(r.text.splitlines())
    except requests.RequestException:
        parser = None
    _robots_cache[base] = parser
    return parser


def allowed_by_robots(url: str) -> bool:
    parser = _robots_for(url)
    return True if parser is None else parser.can_fetch(settings.user_agent, url)


def _throttle(url: str) -> None:
    domain = domain_of(url)
    with _lock:
        wait = settings.domain_delay - (time.time() - _last_hit.get(domain, 0))
        if wait > 0:
            time.sleep(wait)
        _last_hit[domain] = time.time()


def fetch(url: str, *, extract: bool = True, respect_robots: bool = True) -> FetchResult:
    if respect_robots and not allowed_by_robots(url):
        return FetchResult(url=url, ok=False, blocked_by_robots=True, error="Disallowed by robots.txt")
    _throttle(url)
    try:
        r = _session.get(url, timeout=settings.http_timeout, allow_redirects=True)
    except requests.RequestException as exc:
        return FetchResult(url=url, ok=False, error=f"{type(exc).__name__}: {exc}"[:500])
    result = FetchResult(url=url, ok=r.ok, status=r.status_code, final_url=r.url)
    if not r.ok:
        result.error = f"HTTP {r.status_code}"
        return result
    ctype = r.headers.get("Content-Type", "")
    result.html = r.text
    result.meta["content_type"] = ctype
    if extract and "html" in ctype:
        result.text = extract_text(r.text, r.url)
        meta = trafilatura.extract_metadata(r.text, default_url=r.url)
        if meta is not None:
            result.title = meta.title
            result.published = meta.date
    return result


def _visible_text(page_html: str) -> str:
    """Fallback for JS-heavy sites: meta descriptions + headings + all visible text (no scripts/styles)."""
    try:
        tree = lxml_html.fromstring(page_html)
    except Exception:
        return ""
    parts = []
    for xp in ("//meta[@name='description']/@content", "//meta[@property='og:description']/@content"):
        parts += [v.strip() for v in tree.xpath(xp) if v.strip()]
    for bad in tree.xpath("//script|//style|//noscript|//svg|//nav|//footer"):
        bad.drop_tree()
    body = tree.find("body")
    if body is not None:
        lines = [" ".join(t.split()) for t in body.itertext()]
        parts += [l for l in lines if len(l) > 2]
    return "\n".join(dict.fromkeys(parts))


def extract_text(page_html: str, url: str) -> str:
    main = trafilatura.extract(page_html, url=url, include_comments=False, include_tables=True) or ""
    if len(main) >= 1500:
        return main
    recall = trafilatura.extract(page_html, url=url, include_comments=False, include_tables=True, favor_recall=True) or ""
    visible = _visible_text(page_html)
    return max((main, recall, visible), key=len)


def head_ok(url: str) -> tuple[bool, Optional[int], Optional[str]]:
    """Cheap liveness check for the monthly audit."""
    _throttle(url)
    try:
        r = _session.head(url, timeout=settings.http_timeout, allow_redirects=True)
        if r.status_code in (403, 405):  # some servers refuse HEAD; retry with GET
            r = _session.get(url, timeout=settings.http_timeout, allow_redirects=True, stream=True)
            r.close()
        return r.ok, r.status_code, None
    except requests.RequestException as exc:
        return False, None, f"{type(exc).__name__}: {exc}"[:300]
