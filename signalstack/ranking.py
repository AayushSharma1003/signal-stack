"""Deterministic scoring for signals.

The LLM judges only what needs judgement (strategic relevance, impact, urgency) and must give a reason.
Everything about *proof* is computed from the evidence itself and is kept separate:
  source_reliability  how trustworthy the best source is (official > company's own channel > press > forum)
  evidence_strength   how well the facts are supported (official / corroborated / single source / community claim)
  recency             how fresh the newest evidence is
  novelty             how different it is from signals already reported in earlier runs
AI confidence is never used as proof.
"""
from __future__ import annotations

import math
import re
from datetime import datetime, timezone
from typing import Iterable, Optional

WEIGHTS = {"relevance": 0.25, "impact": 0.20, "urgency": 0.15, "evidence_strength": 0.15,
           "source_reliability": 0.10, "recency": 0.10, "novelty": 0.05}

EVIDENCE_BASE = {"verified_primary": 0.95, "corroborated": 0.8, "single_source": 0.55, "unverified": 0.3}
RECENCY_HALF_LIFE_DAYS = 14

_STOP = set("a an the of to in on for and or is are was were be by with from at as its it this that new news "
            "will has have after over into amid".split())


def tokens(text: str) -> frozenset:
    out = set()
    for t in re.findall(r"[a-z0-9]+", (text or "").lower()):
        if t in _STOP or len(t) < 2:
            continue
        out.add(t[:-1] if t.endswith("s") and len(t) > 4 else t)
    return frozenset(out)


def jaccard(a: frozenset, b: frozenset) -> float:
    return len(a & b) / len(a | b) if a and b else 0.0


def canonical_publisher(publisher: str | None, domain: str | None) -> str:
    """'Hindustan Times on MSN' -> 'hindustan times'; 'Reuters · via Yahoo News' -> 'reuters'."""
    p = (publisher or "").strip()
    p = re.split(r"\s+(?:on msn|via\s.*|·\s*via\s.*)$", p, flags=re.I)[0]
    p = re.sub(r"\s*[·|-]\s*via\s.*$", "", p, flags=re.I).strip(" ·|-")
    if not p or p.lower() in ("msn", "yahoo", "yahoo news", "google news"):
        return f"aggregator:{domain or ''}"
    return p.lower()


def count_publishers(evidence: list[dict]) -> int:
    """Independent publishers. Copies on aggregators (MSN, Yahoo) without a named original count once."""
    names = {canonical_publisher(e.get("publisher"), e.get("domain")) for e in evidence}
    named = {n for n in names if not n.startswith("aggregator:")}
    return len(named) + (1 if len(named) < len(names) and not named else 0)


def verification_status(evidence: list[dict]) -> str:
    """evidence: dicts with tier, publisher, duplicate count. Deterministic, explainable."""
    tiers = {e["tier"] or "" for e in evidence}
    if any(t.startswith(("official", "academic", "primary", "internal")) for t in tiers):
        return "verified_primary"
    if count_publishers(evidence) >= 2 and not all(t.startswith("community") for t in tiers):
        return "corroborated"
    if all(t.startswith(("community", "social", "review")) for t in tiers):
        return "unverified"
    return "single_source"


def evidence_strength(status: str, n_publishers: int, figures_ok: bool) -> float:
    base = EVIDENCE_BASE[status]
    if status == "corroborated":
        base = min(0.9, base + 0.05 * (n_publishers - 2))
    return round(max(0.1, base - (0.25 if not figures_ok else 0)), 3)


def recency_score(latest: Optional[datetime], now: Optional[datetime] = None) -> float:
    if latest is None:
        return 0.4
    now = now or datetime.now(timezone.utc)
    latest = latest if latest.tzinfo else latest.replace(tzinfo=timezone.utc)
    days = max(0.0, (now - latest).total_seconds() / 86400)
    return round(math.pow(0.5, days / RECENCY_HALF_LIFE_DAYS), 3)


def novelty_score(title: str, what: str, past: Iterable[frozenset], reused_records: bool) -> float:
    if reused_records:
        return 0.1
    toks = tokens(f"{title} {what}")
    best = max((jaccard(toks, p) for p in past), default=0.0)
    return round(1 - best, 3)


_NUM = re.compile(r"(?<![\w.])(\d[\d,]*(?:\.\d+)?)\s*(%|percent)?")


def unsupported_figures(text: str, evidence_text: str) -> list[str]:
    """Numbers (2+ digits, or percentages) in the AI's fact statement that do not appear in the evidence."""
    ev = re.sub(r"(?<=\d),(?=\d)", "", evidence_text or "").lower()
    missing = []
    for m in _NUM.finditer(text or ""):
        raw, pct = m.group(1), m.group(2)
        num = raw.replace(",", "").rstrip(".")
        if len(num.replace(".", "")) < 2 and not pct:
            continue
        if not re.search(rf"(?<![\d.]){re.escape(num)}(?![\d])", ev):
            missing.append(raw + ("%" if pct else ""))
    return missing


def total_score(m: dict) -> float:
    return round(sum(WEIGHTS[k] * float(m[k]) for k in WEIGHTS), 4)


def rank_reason(m: dict, status: str, missing: list[str], n_pub: int) -> str:
    labels = {"relevance": "strategic relevance", "impact": "business impact", "urgency": "urgency",
              "evidence_strength": "evidence", "source_reliability": "source reliability", "recency": "recency",
              "novelty": "novelty"}
    contrib = sorted(((WEIGHTS[k] * m[k], k) for k in WEIGHTS), reverse=True)
    top = ", ".join(f"{labels[k]} {m[k]:.2f}" for _, k in contrib[:3])
    evid = {"verified_primary": "confirmed by an official or first-party source",
            "corroborated": f"reported by {n_pub} independent publishers",
            "single_source": "single source so far",
            "unverified": "community claim only, not independently verified"}[status]
    note = f"; figure(s) {', '.join(missing)} not found in the evidence" if missing else ""
    return f"Driven by {top}. Evidence: {evid}{note}."
