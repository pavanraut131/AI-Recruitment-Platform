"""agents public interface: agent runs as data (spec EPIC-06-08 §7.7, §9; E8-02).

Starting a run, listing a campaign's runs, a run's detail, people's decisions on its
suggestions, cancelling it, the runs waiting for decisions (for Home) and deleting a campaign's
runs (for the composition layer). The graph
runs in the worker (:mod:`app.modules.agents.tasks`); these functions write rows and queue it.

**Scope.** A run follows its campaign: the caller's ``AccessScope`` must cover the campaign
(``hiring.service.campaign_exists``), else :class:`NotFoundError`, the same answer as for an
unknown run (EPIC-02 §5.3). The session is bound to the agency, so row-level security keeps
every statement to it.

**Rules** (§7.7, §13): the global kill switch (``AGENTS_ENABLED``: :class:`AgentsDisabled`, new
runs only), one active run per campaign (:class:`ActiveRunExists`; a partial unique index
backs it), ``AGENT_RUNS_PER_AGENCY_PER_DAY`` starts a day (:class:`DailyCapReached`), and an
``Idempotency-Key`` returns the run it started. Starts are serialised per agency by an advisory
lock, so the checks and the insert cannot race.

**Decisions** are accepted while the run waits for them or is applying earlier ones (two quick
batches are applied in order by whichever task runs). Deciding a suggestion again replaces its
decision until the approval is applied (the record keeps both rows). **Cancelling** a run that is
not executing ends it at once (its thread's checkpoints deleted in the same transaction); an
executing one stops at its next node.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime

import structlog
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.agents import checkpointer, repository, tasks
from app.modules.agents import schemas_v2 as v2
from app.modules.agents.models import AgentDecision, AgentRun, AgentSuggestion
from app.modules.agents.rediscovery import publish
from app.modules.hiring import service as hiring
from app.modules.talent import service as talent
from app.platform.config import settings
from app.platform.tenancy import AccessScope, agency_id_of, require_scope

logger = structlog.get_logger()

S = v2.AgentRunStatus

# Statuses a run takes decisions in, and those it is executing in (the worker owns it then).
DECIDING = frozenset({S.awaiting_approval.value, S.applying.value})
EXECUTING = frozenset({S.running.value, S.applying.value})
FINISHED = frozenset(s.value for s in v2.FINISHED_RUN_STATUSES)
DECIDABLE = frozenset(s.value for s in v2.DECIDABLE_SUGGESTION_STATUSES)


# ── Errors ────────────────────────────────────────────────────
class AgentsError(Exception):
    """An agents operation failed; ``detail`` is the message returned to the client."""

    def __init__(self, detail: str) -> None:
        super().__init__(detail)
        self.detail = detail


class NotFoundError(AgentsError):
    """The run or its campaign does not exist, or is outside the caller's scope."""


class InvalidInputError(AgentsError):
    """The request names something that is not the run's (a suggestion of another run)."""


class ConflictError(AgentsError):
    """The run is not in a state that allows the change."""


class ActiveRunExists(ConflictError):  # noqa: N818
    """The campaign already has an active run (``run_id``)."""

    def __init__(self, run_id: uuid.UUID) -> None:
        super().__init__(
            f"This campaign already has an agent run in progress ({run_id}). Stop it to start "
            "another."
        )
        self.run_id = run_id


class DailyCapReached(AgentsError):  # noqa: N818
    """The agency started as many runs today as it may."""


class AgentsDisabled(AgentsError):  # noqa: N818
    """The kill switch is off (``AGENTS_ENABLED=false``): no new run starts."""


DISABLED = "Agent runs are switched off for now. Runs already in progress carry on."


def _now() -> datetime:
    return datetime.now(UTC)


# ── Resources ─────────────────────────────────────────────────
def run_resource(run: AgentRun) -> v2.AgentRun:
    return v2.AgentRun(
        id=run.id,
        campaign_id=run.campaign_id,
        kind=v2.AgentRunKind(run.kind),
        status=S(run.status),
        step=run.step,
        started_by_user_id=run.started_by_user_id,
        rounds=run.rounds,
        candidates_checked=run.candidates_checked,
        suggestion_count=run.suggestion_count,
        error_code=v2.AgentErrorCode(run.error_code) if run.error_code else None,
        error_detail=run.error_detail,
        retry_at=run.retry_at,
        cancel_requested_at=run.cancel_requested_at,
        expires_at=run.expires_at,
        input_tokens=run.input_tokens,
        output_tokens=run.output_tokens,
        embedding_tokens=run.embedding_tokens,
        model_calls=run.model_calls,
        cost_usd=run.cost_usd,
        created_at=run.created_at,
        started_at=run.started_at,
        finished_at=run.finished_at,
    )


def _suggestion(s: AgentSuggestion, person: v2.SuggestedPerson | None) -> v2.AgentSuggestion:
    return v2.AgentSuggestion(
        id=s.id,
        rank=s.rank,
        status=v2.SuggestionStatus(s.status),
        person=person,
        verdicts=[v2.Verdict.model_validate(v) for v in s.verdicts or []],
        met_count=s.met_count,
        must_have_count=s.must_have_count,
        must_have_score=s.must_have_score,
        outreach_line=s.outreach_line,
        application_id=s.application_id,
        applied_at=s.applied_at,
        created_at=s.created_at,
    )


# ── Scope ─────────────────────────────────────────────────────
async def _require_campaign(db: AsyncSession, scope: AccessScope, campaign_id: uuid.UUID) -> None:
    if not await hiring.campaign_exists(db, scope, campaign_id):
        raise NotFoundError("Campaign not found")


async def _require_run(
    db: AsyncSession, scope: AccessScope, run_id: uuid.UUID, *, for_update: bool = False
) -> AgentRun:
    run, _ = await _require_run_and_blindness(db, scope, run_id, for_update=for_update)
    return run


async def _require_run_and_blindness(
    db: AsyncSession, scope: AccessScope, run_id: uuid.UUID, *, for_update: bool = False
) -> tuple[AgentRun, bool]:
    """The run, and whether its campaign uses blind review (E7-08), in the same queries."""
    require_scope(db, scope)
    run = await repository.get_run(db, run_id, for_update=for_update)
    blind_review = (
        None if run is None else await hiring.campaign_blind_review(db, scope, run.campaign_id)
    )
    if run is None or blind_review is None:
        raise NotFoundError("Agent run not found")
    return run, blind_review


# ── Use cases ─────────────────────────────────────────────────
async def start_run(
    db: AsyncSession,
    scope: AccessScope,
    campaign_id: uuid.UUID,
    user_id: uuid.UUID,
    payload: v2.AgentRunCreate,
    idempotency_key: str | None = None,
) -> v2.AgentRun:
    """Queue a rediscovery run on the campaign and return it (``queued``). With an
    ``idempotency_key`` already used for this campaign, the run it started (in whatever state);
    used for another campaign, :class:`ConflictError`."""
    require_scope(db, scope)
    await _require_campaign(db, scope, campaign_id)
    if not settings.AGENTS_ENABLED:
        raise AgentsDisabled(DISABLED)
    await repository.lock_agency_runs(db)

    if idempotency_key:
        existing = await repository.run_by_idempotency_key(db, idempotency_key)
        if existing is not None:
            if existing.campaign_id != campaign_id:
                raise ConflictError("This Idempotency-Key was already used for another request.")
            await db.commit()
            return run_resource(existing)

    active = await repository.active_run(db, campaign_id)
    if active is not None:
        raise ActiveRunExists(active.id)
    today = _now().replace(hour=0, minute=0, second=0, microsecond=0)
    if await repository.runs_started_since(db, today) >= settings.AGENT_RUNS_PER_AGENCY_PER_DAY:
        raise DailyCapReached(
            f"Your agency has started {settings.AGENT_RUNS_PER_AGENCY_PER_DAY} agent runs today, "
            "the most it may. Try again tomorrow."
        )

    agency_id = agency_id_of(db)
    run_id = uuid.uuid4()
    run = AgentRun(
        id=run_id,
        agency_id=agency_id,
        campaign_id=campaign_id,
        kind=v2.AgentRunKind.rediscovery.value,
        status=S.queued.value,
        thread_id=checkpointer.thread_id(agency_id, run_id),
        started_by_user_id=user_id,
        idempotency_key=idempotency_key,
        outreach_template=payload.outreach_template,
    )
    db.add(run)
    try:
        await db.flush()
    except IntegrityError as exc:  # the partial unique index: a run started meanwhile
        raise ConflictError("This campaign already has an agent run in progress.") from exc
    await db.refresh(run)
    resource = run_resource(run)
    await db.commit()
    tasks.enqueue_run(run_id, agency_id)
    logger.info("agent_run_started", run_id=str(run_id), campaign_id=str(campaign_id))
    return resource


async def list_runs(
    db: AsyncSession, scope: AccessScope, campaign_id: uuid.UUID, limit: int
) -> list[v2.AgentRun]:
    """The campaign's runs, newest first."""
    require_scope(db, scope)
    await _require_campaign(db, scope, campaign_id)
    return [run_resource(r) for r in await repository.campaign_runs(db, campaign_id, limit)]


@dataclass(frozen=True, slots=True)
class AwaitingRun:
    """A run waiting for people's decisions, and how many of its suggestions are undecided."""

    run_id: uuid.UUID
    campaign_id: uuid.UUID
    pending: int


async def runs_awaiting_decisions(db: AsyncSession, scope: AccessScope) -> list[AwaitingRun]:
    """The agency's runs awaiting approval with at least one pending suggestion (one query).
    The caller keeps those of the campaigns in ``scope`` (Home looks the campaigns up anyway)."""
    require_scope(db, scope)
    return [AwaitingRun(*row) for row in await repository.runs_awaiting_decisions(db)]


async def get_run(db: AsyncSession, scope: AccessScope, run_id: uuid.UUID) -> v2.AgentRunDetail:
    """The run with its suggestions (and their People), decisions and steps. In a blind campaign
    (E7-08) a suggestion you haven't revealed (as an application) has a label for a name and no
    outreach line."""
    run, blind_review = await _require_run_and_blindness(db, scope, run_id)
    suggestions = await repository.suggestions_of(db, run_id)
    people = await talent.people_summaries(db, [s.person_id for s in suggestions])
    decisions = await repository.decisions_of(db, run_id)
    steps = await repository.steps_of(db, run_id)
    blind = await hiring.blindness_in(
        db,
        scope,
        {run.campaign_id} if blind_review else set(),
        [s.application_id for s in suggestions if s.application_id],
    )

    def suggestion(s: AgentSuggestion) -> v2.AgentSuggestion:
        summary = people.get(s.person_id)
        hidden = blind.hides(run.campaign_id, s.application_id)
        person = (
            None
            if summary is None
            else v2.SuggestedPerson(
                id=summary.id,
                name=hiring.blind_label(s.application_id or s.person_id)
                if hidden
                else summary.name,
                latest_role=summary.latest_role,
                identity_hidden=hidden,
            )
        )
        resource = _suggestion(s, person)
        return resource.model_copy(update={"outreach_line": None}) if hidden else resource

    return v2.AgentRunDetail(
        **run_resource(run).model_dump(),
        brief=run.brief,
        queries=run.queries,
        outreach_template=run.outreach_template,
        suggestions=[suggestion(s) for s in suggestions],
        decisions=[
            v2.AgentDecision(
                id=d.id,
                suggestion_id=d.suggestion_id,
                decision=v2.DecisionKind(d.decision),
                message=d.message,
                evidence_opened=d.evidence_opened,
                decided_by_user_id=d.decided_by_user_id,
                decided_at=d.decided_at,
            )
            for d in decisions
        ],
        steps=[
            v2.AgentStep(
                seq=st.seq,
                node=st.node,
                attempt=st.attempt,
                status=v2.StepStatus(st.status),
                started_at=st.started_at,
                duration_ms=st.duration_ms,
                model=st.model,
                input_tokens=st.input_tokens,
                output_tokens=st.output_tokens,
            )
            for st in steps
        ],
    )


async def decide(
    db: AsyncSession,
    scope: AccessScope,
    run_id: uuid.UUID,
    user_id: uuid.UUID,
    decisions: Sequence[v2.DecisionIn],
) -> v2.AgentRun:
    """Record people's decisions on the run's suggestions and queue their application."""
    run = await _require_run(db, scope, run_id, for_update=True)
    if run.status not in DECIDING or run.cancel_requested_at is not None:
        raise ConflictError("This agent run is not waiting for decisions.")
    ids = [d.suggestion_id for d in decisions]
    if len(set(ids)) != len(ids):
        raise InvalidInputError("Each suggestion may be decided once per request.")
    suggestions = await repository.suggestions_for_update(db, run_id, ids)
    unknown = [i for i in ids if i not in suggestions]
    if unknown:
        raise InvalidInputError(f"Not a suggestion of this run: {unknown[0]}")
    final = [s for s in suggestions.values() if s.status not in DECIDABLE]
    if final:
        raise ConflictError(
            f"A suggestion was already {final[0].status.replace('_', ' ')}: {final[0].id}"
        )

    agency_id = agency_id_of(db)
    for d in decisions:
        db.add(
            AgentDecision(
                agency_id=agency_id,
                run_id=run_id,
                suggestion_id=d.suggestion_id,
                decision=d.decision.value,
                message=d.message,
                evidence_opened=d.evidence_opened,
                decided_by_user_id=user_id,
            )
        )
        # Flushed one by one: seq (an identity) is the order apply follows.
        await db.flush()
        suggestions[d.suggestion_id].status = (
            v2.SuggestionStatus.approved.value
            if d.decision is v2.DecisionKind.approve
            else v2.SuggestionStatus.skipped.value
        )
    resource = run_resource(run)
    await db.commit()
    tasks.enqueue_resume(run_id, agency_id)
    logger.info("agent_decisions_recorded", run_id=str(run_id), count=len(decisions))
    return resource


async def cancel(db: AsyncSession, scope: AccessScope, run_id: uuid.UUID) -> v2.AgentRun:
    """Ask the run to stop. One that is not executing is cancelled at once (undecided
    suggestions cancelled, its checkpoints deleted); an executing one stops at its next node.
    Asking again is harmless; a finished run is a :class:`ConflictError`."""
    run = await _require_run(db, scope, run_id, for_update=True)
    if run.status in FINISHED:
        raise ConflictError("This agent run has already finished.")
    now = _now()
    run.cancel_requested_at = run.cancel_requested_at or now
    ended = run.status not in EXECUTING
    if ended:
        await repository.cancel_undecided(db, run_id)
        await repository.delete_threads(db, [run.thread_id])
        run.status = S.cancelled.value
        run.finished_at = now
        run.expires_at = None
    await db.flush()
    resource = run_resource(run)
    await db.commit()
    if ended:
        await asyncio.to_thread(publish, run)  # a synchronous Redis client: off the event loop
    logger.info("agent_run_cancel_requested", run_id=str(run_id), ended=ended)
    return resource


async def delete_campaign_runs(db: AsyncSession, campaign_id: uuid.UUID) -> None:
    """Delete the campaign's runs (their suggestions, decisions and steps cascade) and their
    threads' checkpoints, in the caller's transaction (``app.api.v2`` deletes the campaign in
    it). A worker still executing one finds its run gone at its next node and stops."""
    threads = await repository.campaign_run_threads(db, campaign_id)
    await repository.delete_threads(db, threads)
    await repository.delete_campaign_runs(db, campaign_id)
