"""agents data access: the ``agent_*`` tables, and deleting checkpoint threads in SQL (E8-02).

Async functions serve the API (``service``), sync ones the worker (``rediscovery``). The session
is bound to an agency (``app.platform.tenancy``): row-level security filters every statement, and
the explicit ``agency_id`` predicates say so where an index needs it.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import datetime

from sqlalchemy import Select, Update, delete, func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from app.modules.agents.models import AgentDecision, AgentRun, AgentStep, AgentSuggestion
from app.modules.agents.schemas_v2 import ACTIVE_RUN_STATUSES, SuggestionStatus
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


def replace_pending_suggestions(
    db: Session, run_id: uuid.UUID, suggestions: Sequence[AgentSuggestion]
) -> None:
    """The run's suggestions become ``suggestions``: a node that runs again (after a crash)
    replaces what it wrote the first time instead of adding to it."""
    db.execute(
        delete(AgentSuggestion).where(
            AgentSuggestion.agency_id == agency_id_of(db), AgentSuggestion.run_id == run_id
        )
    )
    db.add_all(suggestions)


def next_step_seq(db: Session, run_id: uuid.UUID) -> int:
    query = select(func.coalesce(func.max(AgentStep.seq), 0)).where(
        AgentStep.agency_id == agency_id_of(db), AgentStep.run_id == run_id
    )
    return int(db.scalar(query) or 0) + 1
