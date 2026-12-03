"""Company intelligence profile helpers: one evolving set of ProfileItems with provenance."""
from __future__ import annotations

from typing import Optional

from .db import Company, InterviewTurn, ProfileItem, get_session

FIELD_LABELS = {
    "what_they_do": "What the company does",
    "products_services": "Products / services",
    "customer_segments": "Customer segments",
    "geography": "Geography / markets served",
    "business_model": "Business model / revenue streams",
    "pricing": "Pricing",
    "positioning": "Positioning / value proposition",
    "partners": "Partners",
    "traction": "Scale / traction",
    "team": "Founders / team",
    "competitors_mentioned": "Competitors / alternatives",
    "recent_developments": "Recent developments",
    "industry": "Industry",
    "growth_priorities": "Growth priorities",
    "customer_problems": "Customer problems / unmet needs",
    "differentiation": "Why customers choose them",
    "risks": "Material risks",
    "internal_context": "Internal business context",
    "decisions_to_support": "Decisions the founder needs help with",
}

STATUS_RANK = {"founder_corrected": 4, "founder_confirmed": 3, "verified": 2, "assumption": 1}


def active_items(company_id: int) -> list[ProfileItem]:
    with get_session() as s:
        return (
            s.query(ProfileItem)
            .filter(ProfileItem.company_id == company_id, ProfileItem.active.is_(True))
            .order_by(ProfileItem.field, ProfileItem.id)
            .all()
        )


def profile_text(company_id: int, with_ids: bool = False, include_interview: bool = True) -> str:
    """Compact text rendering of the profile for prompts. Every line carries its provenance."""
    with get_session() as s:
        company = s.get(Company, company_id)
        name, url, research = company.name, company.url, company.research or {}
        turns = (
            s.query(InterviewTurn)
            .filter(InterviewTurn.company_id == company_id)
            .order_by(InterviewTurn.position)
            .all()
        )
    lines = [f"Company: {name} ({url})"]
    if research.get("summary"):
        lines.append(f"Summary: {research['summary']}")
    if research.get("industry"):
        lines.append(f"Industry: {research['industry']}")
    by_field: dict[str, list[ProfileItem]] = {}
    for item in active_items(company_id):
        by_field.setdefault(item.field, []).append(item)
    for field, items in by_field.items():
        lines.append(f"\n[{FIELD_LABELS.get(field, field)}]")
        for it in items:
            tag = f"#{it.id} " if with_ids else ""
            src = f" (source: {it.source_url})" if it.source_url else ""
            lines.append(f"- {tag}{it.value} [{it.status}, {it.source_type}{src}]")
    if include_interview:
        answered = [t for t in turns if t.answer or t.skipped]
        if answered:
            lines.append("\n[Founder interview]")
            for t in answered:
                ans = "(skipped: confidential)" if t.skipped else t.answer
                lines.append(f"Q: {t.question}\nA: {ans}")
    return "\n".join(lines)


def add_item(
    company_id: int,
    field: str,
    value: str,
    status: str,
    source_type: str,
    source_url: Optional[str] = None,
    evidence: Optional[str] = None,
    interview_turn_id: Optional[int] = None,
    replaces_id: Optional[int] = None,
) -> int:
    with get_session() as s:
        target = s.get(ProfileItem, replaces_id) if replaces_id else None
        if target is None or not target.active:  # same fact restated -> supersede it instead of duplicating
            replaces_id = None
            norm = " ".join(value.lower().split())
            for existing in s.query(ProfileItem).filter(
                ProfileItem.company_id == company_id, ProfileItem.field == field, ProfileItem.active.is_(True)
            ):
                if " ".join(existing.value.lower().split()) == norm:
                    replaces_id = existing.id
                    break
        item = ProfileItem(
            company_id=company_id,
            field=field,
            value=value.strip(),
            status=status,
            source_type=source_type,
            source_url=source_url,
            evidence=evidence,
            interview_turn_id=interview_turn_id,
        )
        s.add(item)
        s.flush()
        if replaces_id:
            old = s.get(ProfileItem, replaces_id)
            if old and old.company_id == company_id:
                old.active = False
                old.replaced_by_id = item.id
        return item.id


def edit_item(item_id: int, new_value: str) -> int:
    """Manual edit from the dashboard: keeps history by superseding the old row."""
    with get_session() as s:
        old = s.get(ProfileItem, item_id)
        company_id, field = old.company_id, old.field
    return add_item(company_id, field, new_value, "founder_confirmed", "manual_edit", replaces_id=item_id)


def deactivate_item(item_id: int) -> None:
    with get_session() as s:
        item = s.get(ProfileItem, item_id)
        if item:
            item.active = False
