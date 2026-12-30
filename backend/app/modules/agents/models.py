"""agents ORM models (spec EPIC-06-08 §8.2; E8-02): ``AgentRun``, ``AgentSuggestion``,
``AgentDecision`` and ``AgentStep``.

Private to the agents module: other modules use ``app.modules.agents.service``. Foreign keys only
within agents, composite with the agency (``(agency_id, run_id) -> agent_runs(agency_id, id)``),
so a row always has its run's agency. References elsewhere are plain ids with no foreign key
(ADR 0003): ``campaign_id`` (hiring), ``person_id`` (talent), ``application_id`` (hiring),
``started_by_user_id`` and ``decided_by_user_id`` (identity).

Under agency row-level security (revision ``e8b02a4c7d16``). ``agent_decisions`` is append-only
**by grant** (``SELECT, INSERT`` for the application role, like ``audit_events``): a correction is
a new row. Deleting a run (its campaign deleted) cascades to all four; the cascade runs as the
tables' owner, so the decisions go with their run.

The checkpoint tables (E8-01) have no model: :mod:`app.modules.agents.tables`.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKeyConstraint,
    Identity,
    Index,
    Integer,
    Numeric,
    SmallInteger,
    Text,
    UniqueConstraint,
    false,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.modules.agents.schemas_v2 import (
    ACTIVE_RUN_STATUSES,
    AgentErrorCode,
    AgentRunKind,
    AgentRunStatus,
    DecisionKind,
    StepStatus,
    SuggestionStatus,
)
from app.platform.database import Base


def _in(column: str, values: Any) -> str:
    return f"{column} IN (" + ", ".join(f"'{v.value}'" for v in values) + ")"


ACTIVE_RUN_PREDICATE = _in("status", ACTIVE_RUN_STATUSES)
"""The partial unique index's predicate: one active run per campaign (spec §7.7)."""


def _run_fk(name: str) -> ForeignKeyConstraint:
    return ForeignKeyConstraint(
        ["agency_id", "run_id"],
        ["agent_runs.agency_id", "agent_runs.id"],
        name=name,
        ondelete="CASCADE",
    )


def _zero() -> Any:
    return text("0")


class AgentRun(Base):
    """One run of an agent on a campaign, from start to its end (spec §7.7, §8.2).

    The run's LangGraph thread is ``thread_id`` (``{agency_id}:{id}``); its checkpoints are
    deleted when the run ends. The token, call and cost totals are those of its ``agent_steps``.
    """

    __tablename__ = "agent_runs"
    __table_args__ = (
        # Target of the composite foreign keys from the other agents tables.
        UniqueConstraint("agency_id", "id", name="uq_agent_runs_agency_id_id"),
        UniqueConstraint("thread_id", name="uq_agent_runs_thread_id"),
        UniqueConstraint(
            "agency_id", "idempotency_key", name="uq_agent_runs_agency_id_idempotency_key"
        ),
        CheckConstraint(_in("kind", AgentRunKind), name="ck_agent_runs_kind"),
        CheckConstraint(_in("status", AgentRunStatus), name="ck_agent_runs_status"),
        CheckConstraint(_in("error_code", AgentErrorCode), name="ck_agent_runs_error_code"),
        # A campaign's runs, newest first.
        Index(
            "ix_agent_runs_agency_id_campaign_id_created_at",
            "agency_id",
            "campaign_id",
            text("created_at DESC"),
        ),
        Index(
            "uq_agent_runs_active_campaign",
            "agency_id",
            "campaign_id",
            unique=True,
            postgresql_where=text(ACTIVE_RUN_PREDICATE),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    agency_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    campaign_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    step: Mapped[str | None] = mapped_column(Text, nullable=True)
    thread_id: Mapped[str] = mapped_column(Text, nullable=False)
    started_by_user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    idempotency_key: Mapped[str | None] = mapped_column(Text, nullable=True)
    brief: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    # The campaign brief judged against (hiring's ``campaign_briefs``, E7-02; a plain id, ADR
    # 0003); NULL for a run that read its own.
    brief_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    queries: Mapped[list[Any] | None] = mapped_column(JSONB, nullable=True)
    outreach_template: Mapped[str | None] = mapped_column(Text, nullable=True)
    rounds: Mapped[int] = mapped_column(SmallInteger, nullable=False, server_default=_zero())
    candidates_checked: Mapped[int] = mapped_column(
        SmallInteger, nullable=False, server_default=_zero()
    )
    suggestion_count: Mapped[int] = mapped_column(
        SmallInteger, nullable=False, server_default=_zero()
    )
    error_code: Mapped[str | None] = mapped_column(Text, nullable=True)
    error_detail: Mapped[str | None] = mapped_column(Text, nullable=True)
    retry_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    cancel_requested_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    input_tokens: Mapped[int] = mapped_column(Integer, nullable=False, server_default=_zero())
    output_tokens: Mapped[int] = mapped_column(Integer, nullable=False, server_default=_zero())
    embedding_tokens: Mapped[int] = mapped_column(Integer, nullable=False, server_default=_zero())
    model_calls: Mapped[int] = mapped_column(Integer, nullable=False, server_default=_zero())
    cost_usd: Mapped[Decimal] = mapped_column(
        Numeric(10, 6), nullable=False, server_default=_zero()
    )
    models: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    prompt_versions: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class AgentSuggestion(Base):
    """A Person the agent suggests for the campaign, with verified evidence (spec §7.5, §8.2).

    The evidence is **copied** in when the suggestion is made, so the record of what the
    recruiter saw survives a later re-index of the profile.
    """

    __tablename__ = "agent_suggestions"
    __table_args__ = (
        UniqueConstraint("agency_id", "id", name="uq_agent_suggestions_agency_id_id"),
        UniqueConstraint("run_id", "person_id", name="uq_agent_suggestions_run_id_person_id"),
        CheckConstraint(_in("status", SuggestionStatus), name="ck_agent_suggestions_status"),
        _run_fk("fk_agent_suggestions_agency_id_run_id_agent_runs"),
        # The cascade from agent_runs, and a run's suggestions.
        Index("ix_agent_suggestions_agency_id_run_id", "agency_id", "run_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    agency_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    run_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    # talent's Person (no foreign key, ADR 0003).
    person_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    rank: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    verdicts: Mapped[list[Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'[]'::jsonb")
    )
    met_count: Mapped[int] = mapped_column(SmallInteger, nullable=False, server_default=_zero())
    must_have_count: Mapped[int] = mapped_column(
        SmallInteger, nullable=False, server_default=_zero()
    )
    must_have_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    rrf: Mapped[float | None] = mapped_column(Float, nullable=True)
    dropped_quotes: Mapped[int] = mapped_column(
        SmallInteger, nullable=False, server_default=_zero()
    )
    outreach_line: Mapped[str | None] = mapped_column(Text, nullable=True)
    # hiring's application, once the approval is applied (no foreign key).
    application_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    applied_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class AgentDecision(Base):
    """A person's decision on a suggestion: the append-only audit of human oversight (spec §10.3).

    ``seq`` orders them (the order ``apply`` follows); deciding again adds a row, and the latest
    one counts. ``evidence_opened`` records whether the evidence was looked at.
    """

    __tablename__ = "agent_decisions"
    __table_args__ = (
        UniqueConstraint("seq", name="uq_agent_decisions_seq"),
        CheckConstraint(_in("decision", DecisionKind), name="ck_agent_decisions_decision"),
        _run_fk("fk_agent_decisions_agency_id_run_id_agent_runs"),
        ForeignKeyConstraint(
            ["agency_id", "suggestion_id"],
            ["agent_suggestions.agency_id", "agent_suggestions.id"],
            name="fk_agent_decisions_agency_id_suggestion_id_agent_suggestions",
            ondelete="CASCADE",
        ),
        # A run's decisions in order (apply reads those after the last applied seq).
        Index("ix_agent_decisions_agency_id_run_id_seq", "agency_id", "run_id", "seq"),
        Index("ix_agent_decisions_agency_id_suggestion_id", "agency_id", "suggestion_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    agency_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    run_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    suggestion_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    seq: Mapped[int] = mapped_column(BigInteger, Identity(always=True), nullable=False)
    decision: Mapped[str] = mapped_column(Text, nullable=False)
    message: Mapped[str | None] = mapped_column(Text, nullable=True)
    evidence_opened: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=false())
    # identity's user (no foreign key).
    decided_by_user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    decided_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class AgentStep(Base):
    """One node's execution: the run's trace (spec §8.2). Column names follow the OpenTelemetry
    GenAI concepts (``model``, the tokens), so an export later is mechanical. ``detail`` holds
    counts, query texts and error classes: **never resume text or quotes**."""

    __tablename__ = "agent_steps"
    __table_args__ = (
        UniqueConstraint("run_id", "seq", name="uq_agent_steps_run_id_seq"),
        CheckConstraint(_in("status", StepStatus), name="ck_agent_steps_status"),
        _run_fk("fk_agent_steps_agency_id_run_id_agent_runs"),
        Index("ix_agent_steps_agency_id_run_id", "agency_id", "run_id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    agency_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    run_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    node: Mapped[str] = mapped_column(Text, nullable=False)
    attempt: Mapped[int] = mapped_column(SmallInteger, nullable=False, server_default=text("1"))
    status: Mapped[str] = mapped_column(Text, nullable=False)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    model: Mapped[str | None] = mapped_column(Text, nullable=True)
    prompt_version: Mapped[str | None] = mapped_column(Text, nullable=True)
    input_tokens: Mapped[int] = mapped_column(Integer, nullable=False, server_default=_zero())
    output_tokens: Mapped[int] = mapped_column(Integer, nullable=False, server_default=_zero())
    cost_usd: Mapped[Decimal] = mapped_column(
        Numeric(10, 6), nullable=False, server_default=_zero()
    )
    detail: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
