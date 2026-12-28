"""The rediscovery run on LangGraph, with the search stubbed (spec EPIC-06-08 §7.3, §7.6–7.7;
E8-02).

``find → wait ⇄ apply → END``:

- ``find`` makes the run's suggestions. **Stubbed in E8-02**: :func:`find_candidates` returns
  none (the tests replace it). E8-04 replaces it with the real nodes (``understand``,
  ``plan_search``, ``search``, ``check_each``, ``draft``).
- ``wait`` waits for people's decisions with ``interrupt()`` while a suggestion is still
  ``pending``. The resume value carries nothing: decisions are rows (``agent_decisions``).
- ``apply`` reads the decisions after the last one it applied (``decided_through``, the only
  thing the state holds) and applies them in order, then goes back to ``wait`` while a suggestion
  is pending, or ends. **Applying an approval is E8-05's** (the Sourced application): here an
  approved suggestion stays ``approved``.

The run's status lives in ``agent_runs`` and is moved by :func:`run` and :func:`resume`, the
bodies of the two Celery tasks (:mod:`app.modules.agents.tasks`), around the graph:
``queued → running → awaiting_approval ⇄ applying → completed``, or ``cancelled`` and
``failed``. Each takes the run's advisory lock on its checkpointer connection (another task holds
it: :class:`Busy`, try again later), and each is idempotent: a redelivered task finds the run
already moved on and does nothing, or continues a thread from its last saved step.

**Every node checks for cancellation first** (``cancel_requested_at``, or the run deleted with
its campaign) and stops the run with :class:`RunCancelled`: the thread's checkpoints are deleted
and undecided suggestions become ``cancelled``. Each node is a step in ``agent_steps`` and an
``agent_run_update`` event on the campaign stream.
"""

from __future__ import annotations

import time
import uuid
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Final, Literal, TypedDict

import psycopg
import structlog
from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import Command, interrupt
from sqlalchemy.orm import Session

from app.modules.agents import checkpointer, repository
from app.modules.agents.models import AgentRun, AgentStep, AgentSuggestion
from app.modules.agents.schemas_v2 import (
    AGENT_RUN_EVENT,
    FINISHED_RUN_STATUSES,
    AgentErrorCode,
    AgentRunEvent,
    AgentRunStatus,
    StepStatus,
    SuggestionStatus,
)
from app.platform.config import settings
from app.platform.events import publish_campaign_event

logger = structlog.get_logger()

S = AgentRunStatus
Outcome = Literal["waiting", "completed", "cancelled", "failed", "busy", "queued", "nothing"]

FIND: Final = "find"
WAIT: Final = "wait"
APPLY: Final = "apply"
FINISHED: Final = frozenset(s.value for s in FINISHED_RUN_STATUSES)
SAFE_FAILURE = "The run stopped because of an internal error. Try again later."


class RunCancelled(Exception):  # noqa: N818 (a signal, not an error)
    """The run was cancelled, or deleted with its campaign: stop at the node boundary."""


class Busy(Exception):  # noqa: N818
    """Another task holds the run's lock: try again in a moment."""


# ── What the stub's search finds ──────────────────────────────
@dataclass(frozen=True)
class Candidate:
    """A Person the search suggests, with what the recruiter will see (E8-04 fills it)."""

    person_id: uuid.UUID
    verdicts: Sequence[dict[str, Any]] = ()
    met_count: int = 0
    must_have_count: int = 0
    must_have_score: float | None = None
    rrf: float | None = None
    outreach_line: str | None = None


def find_candidates(run: AgentRun) -> list[Candidate]:
    """The stub of the agent's search (E8-02): nobody. E8-04's graph replaces it."""
    return []


# ── The run's context ─────────────────────────────────────────
SessionFactory = Callable[[], Session]


@dataclass(frozen=True)
class RunContext:
    agency_id: uuid.UUID
    run_id: uuid.UUID
    session: SessionFactory
    """A new session bound to the agency (the task's ``tenant_session``)."""

    @property
    def thread_id(self) -> str:
        return checkpointer.thread_id(self.agency_id, self.run_id)

    def config(self) -> Any:
        return {"configurable": {"thread_id": self.thread_id}}


class RediscoveryState(TypedDict, total=False):
    # A number, stored in the checkpoint's JSON in the clear: control flow only (E8-01 finding).
    decided_through: int


def publish(run: AgentRun) -> None:
    """The run's ``agent_run_update`` on its campaign's stream: counts only."""
    event = AgentRunEvent(
        run_id=run.id,
        status=AgentRunStatus(run.status),
        step=run.step,
        round=run.rounds,
        checked=run.candidates_checked,
        suggestions=run.suggestion_count,
    )
    try:
        publish_campaign_event(
            AGENT_RUN_EVENT,
            event.model_dump(mode="json"),
            agency_id=run.agency_id,
            campaign_id=run.campaign_id,
        )
    except Exception as exc:  # a missed progress event: the page catches up on its next fetch
        logger.warning("agent_event_not_published", run_id=str(run.id), error=type(exc).__name__)


def _now() -> datetime:
    return datetime.now(UTC)


# ── Nodes ─────────────────────────────────────────────────────
@contextmanager
def _step(ctx: RunContext, node: str) -> Iterator[tuple[Session, AgentRun]]:
    """One node's execution: checks for cancellation, marks the run's step, records the step's
    row and publishes the run's progress. The node's writes commit with the step."""
    started, clock = _now(), time.monotonic()
    with ctx.session() as db:
        run = repository.get_run_sync(db, ctx.run_id, for_update=True)
        if run is None or run.cancel_requested_at is not None or run.status in FINISHED:
            raise RunCancelled
        run.step = node
        try:
            yield db, run
        except Exception as exc:
            if isinstance(exc, RunCancelled):
                raise
            db.rollback()
            _record_step(ctx, node, started, clock, StepStatus.error, type(exc).__name__)
            raise
        db.add(
            AgentStep(
                agency_id=ctx.agency_id,
                run_id=ctx.run_id,
                seq=repository.next_step_seq(db, ctx.run_id),
                node=node,
                status=StepStatus.ok.value,
                started_at=started,
                duration_ms=int((time.monotonic() - clock) * 1000),
            )
        )
        db.commit()
        publish(run)


def _record_step(
    ctx: RunContext,
    node: str,
    started: datetime,
    clock: float,
    status: StepStatus,
    error: str | None = None,
) -> None:
    """A step that did not finish (its node's writes rolled back): its row, and the run's step
    names the node that failed."""
    with ctx.session() as db:
        run = repository.get_run_sync(db, ctx.run_id, for_update=True)
        if run is not None:
            run.step = node
        db.add(
            AgentStep(
                agency_id=ctx.agency_id,
                run_id=ctx.run_id,
                seq=repository.next_step_seq(db, ctx.run_id),
                node=node,
                status=status.value,
                started_at=started,
                duration_ms=int((time.monotonic() - clock) * 1000),
                detail={"error": error} if error else {},
            )
        )
        db.commit()


def graph(saver: PostgresSaver, ctx: RunContext) -> CompiledStateGraph[Any, Any, Any, Any]:
    """The run's graph on ``saver``, its nodes bound to ``ctx``."""

    def find(state: RediscoveryState) -> RediscoveryState:
        with _step(ctx, FIND) as (db, run):
            found = find_candidates(run)
            repository.replace_pending_suggestions(
                db,
                ctx.run_id,
                [
                    AgentSuggestion(
                        agency_id=ctx.agency_id,
                        run_id=ctx.run_id,
                        person_id=c.person_id,
                        rank=rank,
                        status=SuggestionStatus.pending.value,
                        verdicts=list(c.verdicts),
                        met_count=c.met_count,
                        must_have_count=c.must_have_count,
                        must_have_score=c.must_have_score,
                        rrf=c.rrf,
                        outreach_line=c.outreach_line,
                    )
                    for rank, c in enumerate(found, start=1)
                ],
            )
            run.suggestion_count = len(found)
        return {"decided_through": 0}

    def wait(state: RediscoveryState) -> RediscoveryState:
        with _step(ctx, WAIT) as (db, _):
            pending = repository.pending_count(db, ctx.run_id)
        if pending:
            # Resumed by resume(): the value carries nothing; apply reads the decisions.
            interrupt({"pending": pending})
        return {}

    def apply(state: RediscoveryState) -> RediscoveryState:
        through = state.get("decided_through", 0)
        with _step(ctx, APPLY) as (db, run):
            for decision in repository.decisions_after(db, ctx.run_id, through):
                # E8-05 applies an approval here (the Sourced application, spec §7.6).
                through = decision.seq
        return {"decided_through": through}

    def after_apply(state: RediscoveryState) -> str:
        with ctx.session() as db:
            return WAIT if repository.pending_count(db, ctx.run_id) else END

    builder = StateGraph(RediscoveryState)
    builder.add_node(FIND, find)
    builder.add_node(WAIT, wait)
    builder.add_node(APPLY, apply)
    builder.add_edge(START, FIND)
    builder.add_edge(FIND, WAIT)
    builder.add_edge(WAIT, APPLY)
    builder.add_conditional_edges(APPLY, after_apply, [WAIT, END])
    return builder.compile(checkpointer=saver)


# ── Run and resume ────────────────────────────────────────────
@contextmanager
def _locked(ctx: RunContext) -> Iterator[PostgresSaver]:
    """The run's checkpointer with its advisory lock held for the block (released when the
    connection closes). :class:`Busy` when another task holds it."""
    with checkpointer.open_for(ctx.agency_id) as saver:
        conn = saver.conn
        assert isinstance(conn, psycopg.Connection)  # open_for's own connection, never a pool
        row = conn.execute(
            "SELECT pg_try_advisory_lock(hashtextextended(%s, 0)) AS locked", (ctx.thread_id,)
        ).fetchone()
        if not row or not row["locked"]:
            raise Busy
        yield saver


def _move(ctx: RunContext, **values: Any) -> AgentRun:
    """Move the executing run on (its columns set to ``values``) and publish it, checked and
    changed under its row lock: a run cancelled, deleted or ended meanwhile (the API cancels a
    run waiting for decisions in its own transaction) raises :class:`RunCancelled` instead, so
    a worker never writes over the API's change."""
    with ctx.session() as db:
        run = repository.get_run_sync(db, ctx.run_id, for_update=True)
        if run is None or run.cancel_requested_at is not None or run.status in FINISHED:
            raise RunCancelled
        for name, value in values.items():
            setattr(run, name, value)
        db.commit()
        publish(run)
        return run


def run(ctx: RunContext) -> Outcome:
    """The run task's body: claim the queued run (at most ``AGENT_MAX_RUNNING_PER_AGENCY`` of
    the agency's runs execute at once; ``"queued"`` when it must wait), then run the graph until
    it waits for decisions or ends."""
    with ctx.session() as db:
        repository.lock_agency_runs_sync(db)
        current = repository.get_run_sync(db, ctx.run_id, for_update=True)
        if current is None or current.status in FINISHED:
            return "nothing"
        if current.status not in (S.queued.value, S.running.value, S.waiting_quota.value):
            return "nothing"  # waiting for decisions, or applying them: resume's business
        if current.status == S.queued.value and (
            repository.running_count(db, [S.running.value]) >= settings.AGENT_MAX_RUNNING_PER_AGENCY
        ):
            return "queued"
        current.status = S.running.value
        current.started_at = current.started_at or _now()
        current.retry_at = None
        db.commit()
        publish(current)

    try:
        with _locked(ctx) as saver:
            compiled = graph(saver, ctx)
            config = ctx.config()
            snapshot = compiled.get_state(config)
            if not snapshot.interrupts:
                # A new thread starts from its input; a started one continues from its checkpoint.
                compiled.invoke({} if not snapshot.values else None, config, durability="sync")
            return _settle(ctx, saver, compiled)
    except RunCancelled:
        return _cancelled(ctx)
    except Busy:
        raise
    except Exception as exc:
        return _failed(ctx, exc)


def resume(ctx: RunContext) -> Outcome:
    """The resume task's body: apply the decisions made since the last time, then wait again or
    end. A run that is not waiting for decisions, or whose thread is not, is left as it is."""
    try:
        with _locked(ctx) as saver:
            with ctx.session() as db:
                current = repository.get_run_sync(db, ctx.run_id)
                if current is None or current.status not in (
                    S.awaiting_approval.value,
                    S.applying.value,
                ):
                    return "nothing"
            compiled = graph(saver, ctx)
            config = ctx.config()
            if not compiled.get_state(config).interrupts:
                return _settle(ctx, saver, compiled)
            _move(ctx, status=S.applying.value)
            compiled.invoke(Command(resume=True), config, durability="sync")
            return _settle(ctx, saver, compiled)
    except RunCancelled:
        return _cancelled(ctx)
    except Busy:
        raise
    except Exception as exc:
        return _failed(ctx, exc)


def _settle(
    ctx: RunContext, saver: PostgresSaver, compiled: CompiledStateGraph[Any, Any, Any, Any]
) -> Outcome:
    """After the graph stopped: waiting for decisions, or finished (its thread deleted)."""
    if compiled.get_state(ctx.config()).interrupts:
        expires = _now() + timedelta(days=settings.AGENT_APPROVAL_DAYS)
        _move(ctx, status=S.awaiting_approval.value, step=WAIT, expires_at=expires)
        return "waiting"
    _move(ctx, status=S.completed.value, step=None, expires_at=None, finished_at=_now())
    saver.delete_thread(ctx.thread_id)
    logger.info("agent_run_completed", run_id=str(ctx.run_id))
    return "completed"


def _cancelled(ctx: RunContext) -> Outcome:
    """Stop the run as cancelled: undecided suggestions cancelled, its thread deleted."""
    with ctx.session() as db:
        current = repository.get_run_sync(db, ctx.run_id, for_update=True)
        if current is not None and current.status not in FINISHED:
            repository.cancel_undecided_sync(db, ctx.run_id)
            current.status = S.cancelled.value
            current.finished_at = _now()
            current.expires_at = None
            db.commit()
            publish(current)
    with checkpointer.open_for(ctx.agency_id) as saver:
        saver.delete_thread(ctx.thread_id)
    logger.info("agent_run_cancelled", run_id=str(ctx.run_id))
    return "cancelled"


def _failed(ctx: RunContext, exc: Exception) -> Outcome:
    """Stop the run as failed, with a safe message (the thread is kept, so trying again does not
    repeat finished steps). A run that ended meanwhile (cancelled) stays as it is."""
    logger.error("agent_run_failed", run_id=str(ctx.run_id), error=type(exc).__name__)
    with ctx.session() as db:
        current = repository.get_run_sync(db, ctx.run_id, for_update=True)
        if current is None or current.status in FINISHED:
            return "failed"
        current.status = S.failed.value
        current.error_code = AgentErrorCode.internal.value
        current.error_detail = SAFE_FAILURE
        current.finished_at = _now()
        current.expires_at = None
        db.commit()
        publish(current)
    return "failed"
