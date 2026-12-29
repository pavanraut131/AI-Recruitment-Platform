"""agents data access: the ``agent_*`` tables, and deleting checkpoint threads in SQL (E8-02).

Async functions serve the API (``service``), sync ones the worker (``rediscovery``). The session
is bound to an agency (``app.platform.tenancy``): row-level security filters every statement, and
the explicit ``agency_id`` predicates say so where an index needs it.
"""

from __future__ import annotations

import uuid
from collections.abc import Collection, Sequence
from datetime import datetime
from typing import Any

from sqlalchemy import Select, Update, delete, func, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from app.modules.agents.models import AgentDecision, AgentRun, AgentStep, AgentSuggestion
from app.modules.agents.schemas_v2 import (
    ACTIVE_RUN_STATUSES,
    FINISHED_RUN_STATUSES,
    AgentRunStatus,
    DecisionKind,
    SuggestionStatus,
)
from app.modules.agents.tables import CHECKPOINT_DATA_TABLES
from app.platform.tenancy import AnySession, agency_id_of

ACTIVE = [s.value for s in ACTIVE_RUN_STATUSES]


def _runs(db: AnySession) -> Select[tuple[AgentRun]]:
    return select(AgentRun).where(AgentRun.agency_id == agency_id_of(db))


# ── Locks ─────────────────────────────────────────────────────
_AGENCY_LOCK = text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))")


async def lock_agency_runs(db: AsyncSession) -> None:
    """Serialise run starts in the agency until the transaction ends (the active-run check, the
    daily cap and the idempotency key are read and written under it)."""
    await db.execute(_AGENCY_LOCK, {"key": f"agent_runs:{agency_id_of(db)}"})


def lock_agency_runs_sync(db: Session) -> None:
    """The same lock for the worker's claim (at most N runs executing per agency)."""
    db.execute(_AGENCY_LOCK, {"key": f"agent_runs:{agency_id_of(db)}"})


# ── Runs (API) ────────────────────────────────────────────────
async def get_run(
    db: AsyncSession, run_id: uuid.UUID, *, for_update: bool = False
) -> AgentRun | None:
    query = _runs(db).where(AgentRun.id == run_id)
    if for_update:
        query = query.with_for_update()
    return (await db.execute(query)).scalar_one_or_none()


async def run_by_idempotency_key(db: AsyncSession, key: str) -> AgentRun | None:
    query = _runs(db).where(AgentRun.idempotency_key == key)
    return (await db.execute(query)).scalar_one_or_none()


async def active_run(db: AsyncSession, campaign_id: uuid.UUID) -> AgentRun | None:
    query = _runs(db).where(AgentRun.campaign_id == campaign_id, AgentRun.status.in_(ACTIVE))
    return (await db.execute(query)).scalar_one_or_none()


async def runs_started_since(db: AsyncSession, since: datetime) -> int:
    query = select(func.count(AgentRun.id)).where(
        AgentRun.agency_id == agency_id_of(db), AgentRun.created_at >= since
    )
    return await db.scalar(query) or 0


async def campaign_runs(db: AsyncSession, campaign_id: uuid.UUID, limit: int) -> list[AgentRun]:
    query = (
        _runs(db)
        .where(AgentRun.campaign_id == campaign_id)
        .order_by(AgentRun.created_at.desc(), AgentRun.id.desc())
        .limit(limit)
    )
    return list((await db.execute(query)).scalars())


async def runs_awaiting_decisions(db: AsyncSession) -> list[tuple[uuid.UUID, uuid.UUID, int]]:
    """``(run id, campaign id, pending suggestions)`` of the agency's runs awaiting approval
    that still have a pending suggestion, in one grouped query (Home, E8-07). At most one run
    per campaign is active, so this is bounded by the number of campaigns; the partial index
    ``uq_agent_runs_active_campaign`` serves the status filter."""
    agency_id = agency_id_of(db)
    query = (
        select(AgentRun.id, AgentRun.campaign_id, func.count(AgentSuggestion.id))
        .join(
            AgentSuggestion,
            (AgentSuggestion.agency_id == AgentRun.agency_id)
            & (AgentSuggestion.run_id == AgentRun.id),
        )
        .where(
            AgentRun.agency_id == agency_id,
            AgentRun.status == AgentRunStatus.awaiting_approval.value,
            AgentSuggestion.status == SuggestionStatus.pending.value,
        )
        .group_by(AgentRun.id, AgentRun.campaign_id)
    )
    return [(run_id, campaign_id, n) for run_id, campaign_id, n in await db.execute(query)]


async def campaign_run_threads(db: AsyncSession, campaign_id: uuid.UUID) -> list[str]:
    query = select(AgentRun.thread_id).where(
        AgentRun.agency_id == agency_id_of(db), AgentRun.campaign_id == campaign_id
    )
    return list((await db.execute(query)).scalars())


async def delete_campaign_runs(db: AsyncSession, campaign_id: uuid.UUID) -> None:
    """Delete the campaign's runs; their suggestions, decisions and steps go with them
    (``ON DELETE CASCADE``)."""
    await db.execute(
        delete(AgentRun).where(
            AgentRun.agency_id == agency_id_of(db), AgentRun.campaign_id == campaign_id
        )
    )


async def suggestions_of(db: AsyncSession, run_id: uuid.UUID) -> list[AgentSuggestion]:
    query = (
        select(AgentSuggestion)
        .where(AgentSuggestion.agency_id == agency_id_of(db), AgentSuggestion.run_id == run_id)
        .order_by(AgentSuggestion.rank, AgentSuggestion.id)
    )
    return list((await db.execute(query)).scalars())


async def suggestions_for_update(
    db: AsyncSession, run_id: uuid.UUID, ids: Sequence[uuid.UUID]
) -> dict[uuid.UUID, AgentSuggestion]:
    query = (
        select(AgentSuggestion)
        .where(
            AgentSuggestion.agency_id == agency_id_of(db),
            AgentSuggestion.run_id == run_id,
            AgentSuggestion.id.in_(list(ids)),
        )
        .with_for_update()
    )
    return {s.id: s for s in (await db.execute(query)).scalars()}


async def decisions_of(db: AsyncSession, run_id: uuid.UUID) -> list[AgentDecision]:
    query = (
        select(AgentDecision)
        .where(AgentDecision.agency_id == agency_id_of(db), AgentDecision.run_id == run_id)
        .order_by(AgentDecision.seq)
    )
    return list((await db.execute(query)).scalars())


async def steps_of(db: AsyncSession, run_id: uuid.UUID) -> list[AgentStep]:
    query = (
        select(AgentStep)
        .where(AgentStep.agency_id == agency_id_of(db), AgentStep.run_id == run_id)
        .order_by(AgentStep.seq)
    )
    return list((await db.execute(query)).scalars())


UNDECIDED = [SuggestionStatus.pending.value, SuggestionStatus.approved.value]
"""What a cancelled run's suggestions in these statuses become: ``cancelled`` (an approval not
applied yet will never be; skips and applied ones stay as they are)."""


def _cancel_undecided(run_id: uuid.UUID, agency_id: uuid.UUID) -> Update:
    return (
        update(AgentSuggestion)
        .where(
            AgentSuggestion.agency_id == agency_id,
            AgentSuggestion.run_id == run_id,
            AgentSuggestion.status.in_(UNDECIDED),
        )
        .values(status=SuggestionStatus.cancelled.value)
    )


async def cancel_undecided(db: AsyncSession, run_id: uuid.UUID) -> None:
    await db.execute(_cancel_undecided(run_id, agency_id_of(db)))


def cancel_undecided_sync(db: Session, run_id: uuid.UUID) -> None:
    db.execute(_cancel_undecided(run_id, agency_id_of(db)))


# ── Checkpoint threads ────────────────────────────────────────
async def delete_threads(db: AsyncSession, thread_ids: Sequence[str]) -> None:
    """Delete the threads' checkpoints, blobs and writes in the session's transaction: what the
    saver's ``delete_thread`` does, atomically with the change that ends the runs (row-level
    security keeps it to the agency)."""
    if not thread_ids:
        return
    for table in CHECKPOINT_DATA_TABLES:
        await db.execute(
            text(f"DELETE FROM {table} WHERE thread_id = ANY(:ids)"), {"ids": list(thread_ids)}
        )


def delete_threads_sync(db: Session, thread_ids: Sequence[str]) -> None:
    """:func:`delete_threads` for the worker's sessions."""
    if not thread_ids:
        return
    for table in CHECKPOINT_DATA_TABLES:
        db.execute(
            text(f"DELETE FROM {table} WHERE thread_id = ANY(:ids)"), {"ids": list(thread_ids)}
        )


def unneeded_threads_sync(db: Session, failed_before: datetime) -> list[str]:
    """The agency's checkpoint threads that no run needs (E8-08, spec §10.5): every thread
    except those of active runs and of runs that failed after ``failed_before``. So a finished
    run's thread its ending left behind (a crash between the two), a failed run's once its days
    are over, and a thread with no run at all (a run deleted by a devtool; E8-01's toy graph)."""
    tables = " UNION ".join(f"SELECT thread_id FROM {t}" for t in CHECKPOINT_DATA_TABLES)
    query = text(
        f"SELECT t.thread_id FROM ({tables}) AS t "
        "WHERE NOT EXISTS ("
        "  SELECT 1 FROM agent_runs r"
        "  WHERE r.agency_id = :agency AND r.thread_id = t.thread_id"
        "  AND (r.status = ANY(:active)"
        "       OR (r.status = :failed AND COALESCE(r.finished_at, r.created_at) > :before))"
        ") ORDER BY t.thread_id"
    )
    params = {
        "agency": agency_id_of(db),
        "active": ACTIVE,
        "failed": AgentRunStatus.failed.value,
        "before": failed_before,
    }
    return list(db.execute(query, params).scalars())


def purge_finished_runs_sync(db: Session, ended_before: datetime) -> list[str]:
    """Delete the agency's runs that ended before ``ended_before`` (their suggestions,
    decisions and steps go with them, ``ON DELETE CASCADE``), and any checkpoints left of them;
    the deleted runs' thread ids. A run without ``finished_at`` counts from its creation."""
    deleted = db.execute(
        delete(AgentRun)
        .where(
            AgentRun.agency_id == agency_id_of(db),
            AgentRun.status.in_([s.value for s in FINISHED_RUN_STATUSES]),
            func.coalesce(AgentRun.finished_at, AgentRun.created_at) < ended_before,
        )
        .returning(AgentRun.thread_id)
    )
    threads = list(deleted.scalars())
    delete_threads_sync(db, threads)
    return threads


# ── Runs (worker) ─────────────────────────────────────────────
def get_run_sync(db: Session, run_id: uuid.UUID, *, for_update: bool = False) -> AgentRun | None:
    query = _runs(db).where(AgentRun.id == run_id)
    if for_update:
        query = query.with_for_update()
    return db.execute(query).scalar_one_or_none()


def running_count(db: Session, statuses: Sequence[str]) -> int:
    query = select(func.count(AgentRun.id)).where(
        AgentRun.agency_id == agency_id_of(db), AgentRun.status.in_(list(statuses))
    )
    return db.scalar(query) or 0


def pending_count(db: Session, run_id: uuid.UUID) -> int:
    query = select(func.count(AgentSuggestion.id)).where(
        AgentSuggestion.agency_id == agency_id_of(db),
        AgentSuggestion.run_id == run_id,
        AgentSuggestion.status == SuggestionStatus.pending.value,
    )
    return db.scalar(query) or 0


def decisions_after(db: Session, run_id: uuid.UUID, seq: int) -> list[AgentDecision]:
    query = (
        select(AgentDecision)
        .where(
            AgentDecision.agency_id == agency_id_of(db),
            AgentDecision.run_id == run_id,
            AgentDecision.seq > seq,
        )
        .order_by(AgentDecision.seq)
    )
    return list(db.execute(query).scalars())


def runs_to_expire_sync(db: Session, now: datetime) -> list[uuid.UUID]:
    """The agency's runs waiting for decisions past their ``expires_at``."""
    return list(
        db.execute(
            select(AgentRun.id).where(
                AgentRun.agency_id == agency_id_of(db),
                AgentRun.status == AgentRunStatus.awaiting_approval.value,
                AgentRun.expires_at <= now,
            )
        ).scalars()
    )


def approved_count(db: Session, run_id: uuid.UUID) -> int:
    """The run's approvals not applied yet (a resume task is queued for them)."""
    return (
        db.scalar(
            select(func.count())
            .select_from(AgentSuggestion)
            .where(
                AgentSuggestion.agency_id == agency_id_of(db),
                AgentSuggestion.run_id == run_id,
                AgentSuggestion.status == SuggestionStatus.approved.value,
            )
        )
        or 0
    )


def get_suggestion_sync(
    db: Session, suggestion_id: uuid.UUID, *, for_update: bool = False
) -> AgentSuggestion | None:
    query = select(AgentSuggestion).where(
        AgentSuggestion.id == suggestion_id, AgentSuggestion.agency_id == agency_id_of(db)
    )
    if for_update:
        query = query.with_for_update()
    return db.execute(query.execution_options(populate_existing=True)).scalar_one_or_none()


def upsert_suggestion(db: Session, run_id: uuid.UUID, person_id: uuid.UUID, **values: Any) -> None:
    """The run's suggestion of ``person_id`` (``pending``, rank 0 until ``select``), written once
    however often its ``check_each`` runs: ``ON CONFLICT (run_id, person_id) DO UPDATE``."""
    row = {
        "agency_id": agency_id_of(db),
        "run_id": run_id,
        "person_id": person_id,
        "rank": 0,
        "status": SuggestionStatus.pending.value,
        **values,
    }
    statement = pg_insert(AgentSuggestion).values(id=uuid.uuid4(), **row)
    db.execute(
        statement.on_conflict_do_update(
            constraint="uq_agent_suggestions_run_id_person_id",
            set_={name: statement.excluded[name] for name in values},
        )
    )


def pending_suggestions(db: Session, run_id: uuid.UUID) -> list[AgentSuggestion]:
    """The run's pending suggestions, by rank then person (the order ``draft`` labels them)."""
    query = (
        select(AgentSuggestion)
        .where(
            AgentSuggestion.agency_id == agency_id_of(db),
            AgentSuggestion.run_id == run_id,
            AgentSuggestion.status == SuggestionStatus.pending.value,
        )
        .order_by(AgentSuggestion.rank, AgentSuggestion.person_id)
    )
    return list(db.execute(query).scalars())


def delete_pending_suggestions(
    db: Session, run_id: uuid.UUID, except_people: Collection[uuid.UUID] = ()
) -> int:
    """Delete the run's pending suggestions, but those of ``except_people``; how many."""
    query = delete(AgentSuggestion).where(
        AgentSuggestion.agency_id == agency_id_of(db),
        AgentSuggestion.run_id == run_id,
        AgentSuggestion.status == SuggestionStatus.pending.value,
    )
    if except_people:
        query = query.where(AgentSuggestion.person_id.not_in(list(except_people)))
    return db.execute(query).rowcount or 0


def recently_skipped(db: Session, campaign_id: uuid.UUID, since: datetime) -> set[uuid.UUID]:
    """The People skipped for the campaign by a decision since ``since`` and still skipped: a
    new run doesn't suggest them again (spec §7.3)."""
    query = (
        select(AgentSuggestion.person_id)
        .join(
            AgentRun,
            (AgentRun.agency_id == AgentSuggestion.agency_id)
            & (AgentRun.id == AgentSuggestion.run_id),
        )
        .join(
            AgentDecision,
            (AgentDecision.agency_id == AgentSuggestion.agency_id)
            & (AgentDecision.suggestion_id == AgentSuggestion.id),
        )
        .where(
            AgentSuggestion.agency_id == agency_id_of(db),
            AgentRun.campaign_id == campaign_id,
            AgentSuggestion.status == SuggestionStatus.skipped.value,
            AgentDecision.decision == DecisionKind.skip.value,
            AgentDecision.decided_at >= since,
        )
    )
    return set(db.execute(query).scalars())


def next_step_seq(db: Session, run_id: uuid.UUID) -> int:
    query = select(func.coalesce(func.max(AgentStep.seq), 0)).where(
        AgentStep.agency_id == agency_id_of(db), AgentStep.run_id == run_id
    )
    return int(db.scalar(query) or 0) + 1
