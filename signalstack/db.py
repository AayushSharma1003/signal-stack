"""Database schema for Signal Stack.

Every piece of intelligence is traceable: Signal -> Record -> Source (+ URL, dates, snippet).
Works on SQLite locally and Postgres (Supabase) in deployment via DATABASE_URL.
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Iterator, Optional

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
    create_engine,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, relationship, sessionmaker

from .config import settings


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    pass


# --- Company & profile -------------------------------------------------------

class Company(Base):
    __tablename__ = "companies"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    url: Mapped[str] = mapped_column(String(500))
    stage: Mapped[str] = mapped_column(String(40), default="created")
    # created -> researched -> interviewed -> stack_built -> monitoring
    settings: Mapped[dict] = mapped_column(
        JSON,
        default=lambda: {
            "brief_day": "monday",
            "brief_time": "08:00",
            "timezone": "Asia/Kolkata",
            "monitoring_frequency": "weekly",
            "source_refresh_frequency": "monthly",
        },
    )
    # research output: summary, industry, knowledge gaps, list of documents read (id, url, title, kind)
    research: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    profile_items: Mapped[list["ProfileItem"]] = relationship(back_populates="company", cascade="all, delete-orphan")
    interview_turns: Mapped[list["InterviewTurn"]] = relationship(back_populates="company", cascade="all, delete-orphan")
    sources: Mapped[list["Source"]] = relationship(back_populates="company", cascade="all, delete-orphan")
    competitors: Mapped[list["Competitor"]] = relationship(back_populates="company", cascade="all, delete-orphan")


class ProfileItem(Base):
    """One fact or assumption about the company. Versioned by `active`; edits create a new row."""

    __tablename__ = "profile_items"
    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id"))
    field: Mapped[str] = mapped_column(String(80))  # e.g. products, customer_segments, geography
    value: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(30))  # verified | assumption | founder_confirmed | founder_corrected
    source_type: Mapped[str] = mapped_column(String(30))  # website | web_search | interview | inferred | manual_edit
    source_url: Mapped[Optional[str]] = mapped_column(String(1000), nullable=True)
    evidence: Mapped[Optional[str]] = mapped_column(Text, nullable=True)  # snippet supporting a verified fact
    interview_turn_id: Mapped[Optional[int]] = mapped_column(ForeignKey("interview_turns.id"), nullable=True)
    replaced_by_id: Mapped[Optional[int]] = mapped_column(ForeignKey("profile_items.id"), nullable=True)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    company: Mapped[Company] = relationship(back_populates="profile_items")


class InterviewTurn(Base):
    __tablename__ = "interview_turns"
    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id"))
    position: Mapped[int] = mapped_column(Integer)
    topic: Mapped[str] = mapped_column(String(80))
    question: Mapped[str] = mapped_column(Text)
    rationale: Mapped[Optional[str]] = mapped_column(Text, nullable=True)  # why this question for this company
    answer: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    skipped: Mapped[bool] = mapped_column(Boolean, default=False)
    is_followup: Mapped[bool] = mapped_column(Boolean, default=False)
    parent_id: Mapped[Optional[int]] = mapped_column(ForeignKey("interview_turns.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    answered_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)

    company: Mapped[Company] = relationship(back_populates="interview_turns")


# --- Signal Stack ------------------------------------------------------------

class Competitor(Base):
    __tablename__ = "competitors"
    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id"))
    name: Mapped[str] = mapped_column(String(200))
    website: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    kind: Mapped[str] = mapped_column(String(30), default="direct")  # direct | indirect | substitute
    description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    why_relevant: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    evidence_url: Mapped[Optional[str]] = mapped_column(String(1000), nullable=True)  # where we found it
    status: Mapped[str] = mapped_column(String(20), default="proposed")  # proposed | approved | rejected
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    company: Mapped[Company] = relationship(back_populates="competitors")


class Source(Base):
    __tablename__ = "sources"
    __table_args__ = (UniqueConstraint("company_id", "url", name="uq_source_company_url"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id"))
    category: Mapped[str] = mapped_column(String(20))  # customers | competitors | market | internal
    name: Mapped[str] = mapped_column(String(300))
    url: Mapped[str] = mapped_column(String(1000))
    source_type: Mapped[str] = mapped_column(String(30))  # rss | page | news_query | search_query | upload
    query: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)  # for news/search-query sources
    competitor_id: Mapped[Optional[int]] = mapped_column(ForeignKey("competitors.id"), nullable=True)
    reason: Mapped[str] = mapped_column(Text)  # why this source is monitored, specific to this company
    specificity: Mapped[Optional[float]] = mapped_column(Float, nullable=True)  # 0-1
    recency: Mapped[Optional[float]] = mapped_column(Float, nullable=True)  # 0-1
    credibility: Mapped[Optional[float]] = mapped_column(Float, nullable=True)  # 0-1, rule-based tier
    credibility_tier: Mapped[Optional[str]] = mapped_column(String(30), nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="proposed")  # proposed | approved | rejected | removed
    health: Mapped[str] = mapped_column(String(20), default="unknown")  # ok | dead | inactive | blocked | unknown
    discovered_via: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)  # search query that found it
    consecutive_failures: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    approved_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    last_checked_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    last_new_item_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)

    company: Mapped[Company] = relationship(back_populates="sources")


# --- Monitoring --------------------------------------------------------------

class CrawlRun(Base):
    __tablename__ = "crawl_runs"
    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id"))
    trigger: Mapped[str] = mapped_column(String(20))  # scheduled | manual
    status: Mapped[str] = mapped_column(String(20), default="running")  # running | success | partial | failed
    stats: Mapped[dict] = mapped_column(JSON, default=dict)
    error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    finished_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)


class SourceCheck(Base):
    __tablename__ = "source_checks"
    id: Mapped[int] = mapped_column(primary_key=True)
    crawl_run_id: Mapped[int] = mapped_column(ForeignKey("crawl_runs.id"))
    source_id: Mapped[int] = mapped_column(ForeignKey("sources.id"))
    status: Mapped[str] = mapped_column(String(20))  # ok | error | blocked_robots | not_modified
    http_status: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    items_found: Mapped[int] = mapped_column(Integer, default=0)
    new_items: Mapped[int] = mapped_column(Integer, default=0)
    duplicates: Mapped[int] = mapped_column(Integer, default=0)
    error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    checked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Snapshot(Base):
    """Page snapshots for change detection on non-feed sources (e.g. competitor pricing pages)."""

    __tablename__ = "snapshots"
    id: Mapped[int] = mapped_column(primary_key=True)
    source_id: Mapped[int] = mapped_column(ForeignKey("sources.id"))
    content_hash: Mapped[str] = mapped_column(String(64))
    text: Mapped[str] = mapped_column(Text)
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Record(Base):
    """A raw collected item (article, post, page change, uploaded doc chunk) with its evidence."""

    __tablename__ = "records"
    __table_args__ = (UniqueConstraint("company_id", "url_norm", "content_hash", name="uq_record_dedup"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id"))
    source_id: Mapped[int] = mapped_column(ForeignKey("sources.id"))
    crawl_run_id: Mapped[Optional[int]] = mapped_column(ForeignKey("crawl_runs.id"), nullable=True)
    category: Mapped[str] = mapped_column(String(20))
    url: Mapped[str] = mapped_column(String(1500))
    url_norm: Mapped[str] = mapped_column(String(1500))
    title: Mapped[str] = mapped_column(Text)
    publisher: Mapped[Optional[str]] = mapped_column(String(300), nullable=True)
    snippet: Mapped[str] = mapped_column(Text)  # evidence snippet shown in the appendix
    content: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    content_hash: Mapped[str] = mapped_column(String(64))
    published_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    discovered_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    embedding: Mapped[Optional[list]] = mapped_column(JSON, nullable=True)
    duplicate_of_id: Mapped[Optional[int]] = mapped_column(ForeignKey("records.id"), nullable=True)
    relevance_sim: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    passed_filter: Mapped[Optional[bool]] = mapped_column(Boolean, nullable=True)
    is_sample_input: Mapped[bool] = mapped_column(Boolean, default=False)  # demo internal uploads, labelled
    kind: Mapped[str] = mapped_column(String(20), default="item")  # item | baseline | change | upload


class Signal(Base):
    """An analysed, ranked development. Facts and interpretation are stored in separate fields."""

    __tablename__ = "signals"
    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id"))
    record_id: Mapped[int] = mapped_column(ForeignKey("records.id"))
    crawl_run_id: Mapped[Optional[int]] = mapped_column(ForeignKey("crawl_runs.id"), nullable=True)
    category: Mapped[str] = mapped_column(String(20))
    competitor_id: Mapped[Optional[int]] = mapped_column(ForeignKey("competitors.id"), nullable=True)
    title: Mapped[str] = mapped_column(Text)
    # Evidence (facts)
    what_happened: Mapped[str] = mapped_column(Text)
    event_date: Mapped[Optional[str]] = mapped_column(String(40), nullable=True)
    verification_status: Mapped[str] = mapped_column(String(30))  # verified_primary | corroborated | single_source | unverified
    corroborating_record_ids: Mapped[list] = mapped_column(JSON, default=list)
    # Interpretation (AI analysis)
    why_it_matters: Mapped[str] = mapped_column(Text)
    business_area: Mapped[str] = mapped_column(String(80))
    signal_type: Mapped[str] = mapped_column(String(20))  # opportunity | threat | neutral
    recommended_action: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # Separate measures (never collapse these into one "confidence")
    relevance: Mapped[float] = mapped_column(Float)  # 0-1 strategic relevance
    impact: Mapped[float] = mapped_column(Float)  # 0-1
    urgency: Mapped[float] = mapped_column(Float)  # 0-1
    source_reliability: Mapped[float] = mapped_column(Float)  # 0-1 from source tier
    evidence_strength: Mapped[float] = mapped_column(Float)  # 0-1 from verification status
    recency: Mapped[float] = mapped_column(Float)  # 0-1 decay
    novelty: Mapped[float] = mapped_column(Float)  # 0-1 vs past signals
    score: Mapped[float] = mapped_column(Float)
    rank_reason: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


# --- Outputs -----------------------------------------------------------------

class Brief(Base):
    __tablename__ = "briefs"
    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id"))
    crawl_run_id: Mapped[Optional[int]] = mapped_column(ForeignKey("crawl_runs.id"), nullable=True)
    period_start: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    period_end: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    content_md: Mapped[str] = mapped_column(Text)
    content_json: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class BriefAction(Base):
    __tablename__ = "brief_actions"
    id: Mapped[int] = mapped_column(primary_key=True)
    brief_id: Mapped[int] = mapped_column(ForeignKey("briefs.id"))
    action: Mapped[str] = mapped_column(Text)
    reason: Mapped[str] = mapped_column(Text)
    owner: Mapped[str] = mapped_column(String(100))
    priority: Mapped[str] = mapped_column(String(10))  # high | medium | low
    signal_ids: Mapped[list] = mapped_column(JSON, default=list)
    status: Mapped[str] = mapped_column(String(20), default="open")  # open | in_progress | done | dismissed


class AuditRun(Base):
    __tablename__ = "audit_runs"
    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id"))
    trigger: Mapped[str] = mapped_column(String(20))  # scheduled | manual | context_change
    status: Mapped[str] = mapped_column(String(20), default="running")
    report_md: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    report_json: Mapped[dict] = mapped_column(JSON, default=dict)
    error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    finished_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)


class JobRun(Base):
    """Every scheduled or manual job (weekly brief, monthly audit), so failures are visible in the dashboard."""

    __tablename__ = "job_runs"
    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[Optional[int]] = mapped_column(ForeignKey("companies.id"), nullable=True)
    job: Mapped[str] = mapped_column(String(30))  # weekly_brief | monthly_audit | context_change
    trigger: Mapped[str] = mapped_column(String(20))  # scheduled | manual
    status: Mapped[str] = mapped_column(String(20), default="running")  # running | success | partial | failed
    detail: Mapped[dict] = mapped_column(JSON, default=dict)
    error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    finished_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)


class LLMCall(Base):
    """Every LLM call is logged: powers the response cache and the cost/limits statement."""

    __tablename__ = "llm_calls"
    id: Mapped[int] = mapped_column(primary_key=True)
    purpose: Mapped[str] = mapped_column(String(80))
    provider: Mapped[str] = mapped_column(String(30))
    model: Mapped[str] = mapped_column(String(80))
    prompt_hash: Mapped[str] = mapped_column(String(64), index=True)
    response: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    ok: Mapped[bool] = mapped_column(Boolean)
    error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    prompt_tokens: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    completion_tokens: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    latency_ms: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


def normalize_db_url(url: str) -> str:
    """Pin the Postgres driver to psycopg2 (SQLAlchemy 2.1+ defaults postgresql:// to psycopg 3)."""
    for prefix in ("postgres://", "postgresql://"):
        if url.startswith(prefix):
            return "postgresql+psycopg2://" + url[len(prefix):]
    return url


def relax_string_lengths() -> None:
    """SQLite ignores VARCHAR(n); Postgres enforces it. Use unbounded VARCHAR on Postgres so long labels
    (publisher names, tiers, reasons) never fail a write in deployment. Same data either way."""
    for table in Base.metadata.tables.values():
        for col in table.columns:
            if isinstance(col.type, String) and not isinstance(col.type, Text) and col.type.length:
                col.type.length = None


DB_URL = normalize_db_url(settings.database_url)
if not DB_URL.startswith("sqlite"):
    relax_string_lengths()
_connect_args = {"check_same_thread": False} if DB_URL.startswith("sqlite") else {}
engine = create_engine(DB_URL, connect_args=_connect_args, pool_pre_ping=True)
SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)


def init_db() -> None:
    Base.metadata.create_all(engine)
    _add_missing_columns()


def _add_missing_columns() -> None:
    """Tiny migration: add columns introduced after a table was created (keeps existing data)."""
    from sqlalchemy import inspect, text

    insp = inspect(engine)
    with engine.begin() as conn:
        for table in Base.metadata.sorted_tables:
            if not insp.has_table(table.name):
                continue
            have = {c["name"] for c in insp.get_columns(table.name)}
            for col in table.columns:
                if col.name in have:
                    continue
                ddl_type = col.type.compile(dialect=engine.dialect)
                default = col.default.arg if col.default is not None and not callable(col.default.arg) else None
                default_sql = f" DEFAULT '{default}'" if isinstance(default, str) else (
                    f" DEFAULT {int(default)}" if isinstance(default, bool) else "")
                conn.execute(text(f'ALTER TABLE {table.name} ADD COLUMN {col.name} {ddl_type}{default_sql}'))


@contextmanager
def get_session() -> Iterator[Session]:
    session = SessionLocal()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
