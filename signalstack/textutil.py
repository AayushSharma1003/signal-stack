import hashlib
import re
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

_TRACKING_PREFIXES = ("utm_", "fbclid", "gclid", "mc_", "ref", "igshid", "si")


def normalize_url(url: str) -> str:
    """Canonical form for dedup: lowercase host, no www, no fragment, no tracking params, no trailing slash."""
    try:
        p = urlparse(url.strip())
    except ValueError:
        return url.strip()
    host = (p.hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    query = urlencode(
        sorted((k, v) for k, v in parse_qsl(p.query, keep_blank_values=False) if not k.lower().startswith(_TRACKING_PREFIXES))
    )
    path = re.sub(r"/+$", "", p.path) or "/"
    return urlunparse(((p.scheme or "https").lower(), host, path, "", query, ""))


def domain_of(url: str) -> str:
    host = (urlparse(url).hostname or "").lower()
    return host[4:] if host.startswith("www.") else host


def content_hash(text: str) -> str:
    cleaned = re.sub(r"\s+", " ", (text or "").lower()).strip()
    return hashlib.sha256(cleaned.encode("utf-8")).hexdigest()


def parse_date(value):
    """Best-effort parse of ISO / RFC822 / common date strings to an aware UTC datetime, else None."""
    from datetime import datetime, timezone
    from email.utils import parsedate_to_datetime

    if not value:
        return None
    if isinstance(value, datetime):
        dt = value
    else:
        s = str(value).strip()
        dt = None
        try:
            dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        except ValueError:
            try:
                dt = parsedate_to_datetime(s)
            except (TypeError, ValueError):
                for fmt in ("%Y-%m-%d", "%d %B %Y", "%B %d, %Y", "%d %b %Y", "%b %d, %Y"):
                    try:
                        dt = datetime.strptime(s[:30], fmt)
                        break
                    except ValueError:
                        continue
        if dt is None:
            return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def clip(text: str, n: int) -> str:
    text = re.sub(r"\s+", " ", text or "").strip()
    return text if len(text) <= n else text[: n - 1].rsplit(" ", 1)[0] + "…"
