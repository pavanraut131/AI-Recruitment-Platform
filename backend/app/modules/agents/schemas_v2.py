"""agents resources of the ``/api/v2`` API (spec EPIC-06-08 §8.2, §9; E8-02): agent runs, their
suggestions, decisions and steps, and the ``agent_run_update`` event.

Public, like every module's ``schemas_v2``: the composition layer types the campaign stream with
:class:`AgentRunEvent` (spec §7.9), and the generated TypeScript client gets these names.

**No candidate text in an event or a step:** an event carries counts and the run's state, a step
its node, timing and tokens. Evidence (quotes cut from a Person's stored profile) appears only in
a suggestion, which only a member who may read the campaign sees.
"""

from __future__ import annotations

import enum
import uuid
from datetime import datetime
from decimal import Decimal
from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, Field, StringConstraints


# ── Vocabularies ──────────────────────────────────────────────
class AgentRunKind(str, enum.Enum):
    """What the run does. Only the rediscovery agent exists (the screening agent is later)."""

    rediscovery = "rediscovery"


class AgentRunStatus(str, enum.Enum):
    """Where a run is (spec §7.7)::

    queued → running → awaiting_approval ⇄ applying → completed
               │  │           │
               │  └→ waiting_quota → running
               └→ failed      └→ expired (14 days) / cancelled (any time)
    """

    queued = "queued"
    running = "running"
    waiting_quota = "waiting_quota"
    awaiting_approval = "awaiting_approval"
    applying = "applying"
    completed = "completed"
    failed = "failed"
    expired = "expired"
    cancelled = "cancelled"


ACTIVE_RUN_STATUSES: tuple[AgentRunStatus, ...] = (
    AgentRunStatus.queued,
    AgentRunStatus.running,
    AgentRunStatus.waiting_quota,
    AgentRunStatus.awaiting_approval,
    AgentRunStatus.applying,
)
"""A run in one of these holds its campaign: at most one per campaign (a partial unique index)."""

FINISHED_RUN_STATUSES: tuple[AgentRunStatus, ...] = tuple(
    s for s in AgentRunStatus if s not in ACTIVE_RUN_STATUSES
)


class AgentErrorCode(str, enum.Enum):
    """Why a run failed (spec §7.7)."""

    provider = "provider"
    budget_exceeded = "budget_exceeded"
    timeout = "timeout"
    internal = "internal"


class SuggestionStatus(str, enum.Enum):
    """A suggestion's state. ``pending`` until a person decides; ``approved`` and ``skipped`` may
    be decided again until the approval is applied; the rest are final."""

    pending = "pending"
    approved = "approved"
    skipped = "skipped"
    applied = "applied"
    already_in_campaign = "already_in_campaign"
    cancelled = "cancelled"
    failed = "failed"


DECIDABLE_SUGGESTION_STATUSES: tuple[SuggestionStatus, ...] = (
    SuggestionStatus.pending,
    SuggestionStatus.approved,
    SuggestionStatus.skipped,
)


class DecisionKind(str, enum.Enum):
    approve = "approve"
    skip = "skip"


class StepStatus(str, enum.Enum):
    ok = "ok"
    retry = "retry"
    error = "error"
    cancelled = "cancelled"


# ── Requests ──────────────────────────────────────────────────
OutreachTemplate = Annotated[str, StringConstraints(strip_whitespace=True, max_length=2000)]


class AgentRunCreate(BaseModel):
    """Starting a run. Everything is optional: the agent reads the campaign's brief itself."""

    model_config = ConfigDict(extra="forbid")

    outreach_template: OutreachTemplate | None = Field(
        default=None,
        description="An outreach message to adapt for each suggestion (plain text). The agent "
        "drafts one from the campaign without it.",
    )


Message = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]


class DecisionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    suggestion_id: uuid.UUID
    decision: DecisionKind
    message: Message | None = Field(
        default=None, description="The outreach line as edited by the recruiter (plain text)."
    )
    evidence_opened: bool = Field(
        description="Whether the recruiter opened any of the suggestion's evidence."
    )


class DecisionsIn(BaseModel):
    """One to ten decisions on a run's suggestions. Deciding a suggestion again before its
    approval is applied replaces the decision (the record keeps both)."""

    model_config = ConfigDict(extra="forbid")

    decisions: list[DecisionIn] = Field(min_length=1, max_length=10)


# ── Resources ─────────────────────────────────────────────────
class AgentRun(BaseModel):
    """An agent run on a campaign: its state, progress and cost."""

    id: uuid.UUID
    campaign_id: uuid.UUID
    kind: AgentRunKind
    status: AgentRunStatus
    step: str | None = Field(description="The node in progress, or the one that failed.")
    started_by_user_id: uuid.UUID
    rounds: int = Field(description="Search rounds done.")
    candidates_checked: int
    suggestion_count: int
    error_code: AgentErrorCode | None
    error_detail: str | None = Field(description="A safe message about the failure.")
    retry_at: datetime | None = Field(description="When a run waiting for quota tries again.")
    cancel_requested_at: datetime | None
    expires_at: datetime | None = Field(
        description="When a run waiting for approval expires, if no one decides."
    )
    input_tokens: int
    output_tokens: int
    embedding_tokens: int
    model_calls: int
    cost_usd: Decimal
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None


class Evidence(BaseModel):
    """A quote that supports a verdict, cut by code from the Person's stored profile."""

    model_config = ConfigDict(extra="ignore")

    chunk_id: uuid.UUID
    quote: str
    label: str = Field(description="Where it comes from, e.g. 'Experience · Finch Pay'.")
    verbatim: bool = Field(description="Whether the profile text is the resume's own words.")


class VerdictKind(str, enum.Enum):
    """A verdict on one requirement (spec §7.5). ``unverified``: the model said met or partial,
    but none of its quotes was found in the Person's profile, so it counts for nothing."""

    met = "met"
    partial = "partial"
    missing = "missing"
    unverified = "unverified"


class Verdict(BaseModel):
    """Whether the Person meets one requirement, with the evidence code verified."""

    model_config = ConfigDict(extra="ignore")

    requirement_id: str = Field(description="The brief's id: m1… must-haves, n1… nice-to-haves.")
    requirement: str
    must_have: bool
    verdict: VerdictKind
    evidence: list[Evidence] = Field(description="Verified quotes; empty unless met or partial.")


class SuggestedPerson(BaseModel):
    """In a blind campaign (E7-08) ``name`` is a label ("Candidate 4F2A") and
    ``identity_hidden`` true, until you reveal the application the suggestion became."""

    id: uuid.UUID
    name: str | None
    latest_role: str | None
    identity_hidden: bool = Field(
        default=False,
        description="Blind review hides who this is from you: name is a label, the outreach "
        "line null, and the Person's page is not for this review (E7-08).",
    )


class AgentSuggestion(BaseModel):
    id: uuid.UUID
    rank: int
    status: SuggestionStatus
    person: SuggestedPerson | None = Field(
        description="null when the Person no longer exists (erased since the run)."
    )
    verdicts: list[Verdict]
    met_count: int
    must_have_count: int
    must_have_score: float | None
    outreach_line: str | None
    application_id: uuid.UUID | None
    applied_at: datetime | None
    created_at: datetime


class AgentDecision(BaseModel):
    id: uuid.UUID
    suggestion_id: uuid.UUID
    decision: DecisionKind
    message: str | None
    evidence_opened: bool
    decided_by_user_id: uuid.UUID
    decided_at: datetime


class AgentStep(BaseModel):
    """One node's execution: the run's trace (no candidate text)."""

    seq: int
    node: str
    attempt: int
    status: StepStatus
    started_at: datetime
    duration_ms: int | None
    model: str | None
    input_tokens: int
    output_tokens: int


class AgentRunDetail(AgentRun):
    """A run with what it produced and who decided what."""

    brief: dict[str, Any] | None = Field(description="What the agent understood of the brief.")
    queries: list[Any] | None = Field(description="The searches it ran, per round.")
    outreach_template: str | None
    suggestions: list[AgentSuggestion]
    decisions: list[AgentDecision] = Field(description="Oldest first.")
    steps: list[AgentStep] = Field(description="In order.")


# ── The campaign stream's event ───────────────────────────────
AGENT_RUN_EVENT = "agent_run_update"


class AgentRunEvent(BaseModel):
    """The data of an ``agent_run_update`` event on the campaign stream: a run of the campaign
    moved on (a node finished, a decision was applied, it stopped). Counts only, never names or
    text."""

    model_config = ConfigDict(extra="ignore")

    run_id: uuid.UUID
    status: AgentRunStatus
    step: str | None = None
    round: int = 0
    checked: int = 0
    of: int = Field(default=0, description="How many candidates the run will check.")
    suggestions: int = 0
