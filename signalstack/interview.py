"""Step 4: adaptive founder interview.

- 10 main questions, generated one at a time from the profile + research knowledge gaps + previous answers.
- The 10 topic AREAS below are a coverage checklist, not a questionnaire: the LLM writes each question
  for this specific company, so two companies never get the same questions.
- Up to MAX_FOLLOWUPS follow-ups (at most one per main question) when an answer is vague or opens a thread.
- Skip (confidential) is allowed. Answers can be edited later; profile items derived from an answer are replaced.
"""
from __future__ import annotations

from typing import Optional

from .db import Company, InterviewTurn, ProfileItem, get_session, utcnow
from .llm import complete_json
from .profile import FIELD_LABELS, add_item, profile_text

MAIN_QUESTIONS = 10
MAX_FOLLOWUPS = 4

TOPIC_AREAS = {
    "revenue_streams": "Primary business lines and revenue streams",
    "priority_segments": "Highest-value customer segments",
    "customer_problems": "Current customer problems and unmet needs",
    "differentiation": "Why customers choose the company over alternatives",
    "competitors": "Important competitors or substitutes",
    "market_changes": "Major industry and market changes",
    "material_risks": "Developments that could materially affect the business",
    "growth_priorities": "Growth priorities for the next 6-12 months",
    "internal_data": "Internal business information that should influence decisions",
    "decisions": "Decisions the intelligence system should help the founder make",
}

NEXT_QUESTION_PROMPT = """You are interviewing the founder of {name} to set up a business-intelligence system for them.
Your goal: learn what research could NOT find, and confirm the shakiest assumptions, so the system knows
which customers, competitors and market developments matter to THIS business.

WHAT WE KNOW (with provenance; "assumption" items are unconfirmed):
{profile}

KNOWLEDGE GAPS FROM RESEARCH:
{gaps}

TOPIC AREAS STILL UNCOVERED: {uncovered}
TOPIC AREAS ALREADY COVERED: {covered}

QUESTIONS ALREADY ASKED (never repeat or rephrase these):
{asked}

{followup_block}

Write the next question. Requirements:
- Specific to {name}: reference concrete things from the profile (their products, segments, markets, named competitors,
  assumptions to confirm). A question that could be asked to any company is a failure.
- One question only, conversational, under 45 words. Do not stack multiple questions.
- You MUST pick a topic from TOPIC AREAS STILL UNCOVERED (unless it is a follow-up). Never revisit a covered topic.
- Ask what changes what the system should MONITOR (customers, competitors, markets, regulation, priorities, decisions).
  Do not ask for exact revenue figures, percentages, headcounts, budgets or tech-stack internals; founders skip those.

Return JSON: {{"type": "followup"|"question", "topic": one of {topic_keys}, "question": str,
"rationale": "one sentence: why this question matters for this company / what gap or assumption it targets"}}
"""

FOLLOWUP_BLOCK = """THE FOUNDER JUST ANSWERED:
Q: {q}
A: {a}
Return type "followup" ONLY if the answer reveals something worth one deeper question that changes what we should
monitor (a named competitor, a new market or regulation, a specific customer problem). Never follow up to ask for numbers,
budgets or internal technical details. Otherwise return type "question" for a new topic area."""

EXTRACT_PROMPT = """A founder of {name} answered an interview question. Update the company profile.

CURRENT PROFILE ITEMS (with ids):
{profile}

QUESTION: {question}
ANSWER: {answer}

Return JSON {{"updates": [{{"field": one of {fields}, "value": str,
  "kind": "confirm"|"correct"|"new", "replaces_id": int|null}}]}}
- "confirm": answer confirms an existing item (give replaces_id of that item; value may restate it).
- "correct": answer contradicts an existing item (give replaces_id; value is the corrected fact).
- "new": new information.
Only include what the founder actually said. Keep their concrete terms (names, numbers, segments). Max 6 updates.
"""


def _turns(company_id: int) -> list[InterviewTurn]:
    with get_session() as s:
        return (
            s.query(InterviewTurn)
            .filter(InterviewTurn.company_id == company_id)
            .order_by(InterviewTurn.position)
            .all()
        )


def state(company_id: int) -> dict:
    turns = _turns(company_id)
    main = [t for t in turns if not t.is_followup]
    pending = next((t for t in turns if t.answer is None and not t.skipped), None)
    done_main = [t for t in main if t.answer is not None or t.skipped]
    return {
        "turns": turns,
        "pending": pending,
        "main_done": len(done_main),
        "followups": sum(1 for t in turns if t.is_followup),
        "complete": len(done_main) >= MAIN_QUESTIONS and pending is None,
    }


def next_question(company_id: int) -> Optional[InterviewTurn]:
    """Return the pending question, generating a new one if needed. None when the interview is complete."""
    st = state(company_id)
    if st["pending"]:
        return st["pending"]
    if st["complete"]:
        return None

    with get_session() as s:
        company = s.get(Company, company_id)
        name, research = company.name, company.research or {}
    turns = st["turns"]
    covered = sorted({t.topic for t in turns})
    uncovered = [k for k in TOPIC_AREAS if k not in covered]
    gaps = "\n".join(f"- {g.get('topic')}: {g.get('why_it_matters')}" for g in research.get("knowledge_gaps", [])) or "- none"
    asked = "\n".join(f"- {t.question}" for t in turns) or "- none yet"

    followup_block = ""
    last = turns[-1] if turns else None
    can_follow = (
        last is not None
        and not last.is_followup
        and not last.skipped
        and last.answer
        and st["followups"] < MAX_FOLLOWUPS
    )
    if can_follow:
        followup_block = FOLLOWUP_BLOCK.format(q=last.question, a=last.answer)

    out = complete_json(
        NEXT_QUESTION_PROMPT.format(
            name=name,
            profile=profile_text(company_id),
            gaps=gaps,
            uncovered=", ".join(f"{k} ({TOPIC_AREAS[k]})" for k in uncovered) or "none",
            covered=", ".join(covered) or "none",
            asked=asked,
            followup_block=followup_block,
            topic_keys=list(TOPIC_AREAS),
        ),
        purpose="interview:next_question",
        temperature=0.4,
        use_cache=False,
    )
    is_followup = bool(can_follow and out.get("type") == "followup")
    topic = out.get("topic")
    if is_followup:
        topic = last.topic
    elif topic not in uncovered:
        topic = (uncovered or [topic if topic in TOPIC_AREAS else "decisions"])[0]
    with get_session() as s:
        turn = InterviewTurn(
            company_id=company_id,
            position=len(turns) + 1,
            topic=topic,
            question=out.get("question", "").strip(),
            rationale=out.get("rationale"),
            is_followup=is_followup,
            parent_id=last.id if is_followup else None,
        )
        s.add(turn)
        s.flush()
        return turn


def _apply_answer_to_profile(company_id: int, turn: InterviewTurn) -> int:
    with get_session() as s:
        name = s.get(Company, company_id).name
    out = complete_json(
        EXTRACT_PROMPT.format(
            name=name,
            profile=profile_text(company_id, with_ids=True, include_interview=False),
            question=turn.question,
            answer=turn.answer,
            fields=list(FIELD_LABELS),
        ),
        purpose="interview:extract",
        fast=True,
    )
    n = 0
    for u in out.get("updates", [])[:6]:
        field, value = u.get("field"), (u.get("value") or "").strip()
        if field not in FIELD_LABELS or not value:
            continue
        status = {"confirm": "founder_confirmed", "correct": "founder_corrected"}.get(u.get("kind"), "founder_confirmed")
        replaces = u.get("replaces_id") if u.get("kind") in ("confirm", "correct") else None
        add_item(company_id, field, value, status, "interview", interview_turn_id=turn.id,
                 replaces_id=int(replaces) if isinstance(replaces, (int, str)) and str(replaces).isdigit() else None)
        n += 1
    return n


def answer(turn_id: int, text: str) -> int:
    """Store an answer and fold it into the profile. Returns number of profile updates."""
    with get_session() as s:
        turn = s.get(InterviewTurn, turn_id)
        turn.answer, turn.skipped, turn.answered_at = text.strip(), False, utcnow()
        company_id = turn.company_id
    with get_session() as s:
        turn = s.get(InterviewTurn, turn_id)
    n = _apply_answer_to_profile(company_id, turn)
    _maybe_finish(company_id)
    return n


def skip(turn_id: int) -> None:
    with get_session() as s:
        turn = s.get(InterviewTurn, turn_id)
        turn.skipped, turn.answer, turn.answered_at = True, None, utcnow()
        company_id = turn.company_id
    _maybe_finish(company_id)


def edit_answer(turn_id: int, text: str) -> int:
    """Founder edits an earlier answer: retire profile items derived from the old answer, re-extract."""
    with get_session() as s:
        for item in s.query(ProfileItem).filter(ProfileItem.interview_turn_id == turn_id, ProfileItem.active.is_(True)):
            item.active = False
    return answer(turn_id, text)


def _maybe_finish(company_id: int) -> None:
    if state(company_id)["main_done"] >= MAIN_QUESTIONS:
        with get_session() as s:
            company = s.get(Company, company_id)
            if company.stage in ("created", "researched"):
                company.stage = "interviewed"
