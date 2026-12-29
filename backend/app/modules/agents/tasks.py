"""The agents' Celery tasks (spec EPIC-06-08 §7.8), on ``agent_queue`` and its own worker
(``worker_agent``, E8-02).

- ``agents.run_rediscovery(run_id, agency_id=…)`` runs a queued run until it waits for decisions
  or ends; ``agents.resume_rediscovery(run_id, agency_id=…)`` applies the decisions made since
  and runs it on (:mod:`app.modules.agents.rediscovery`). Each is idempotent. A run that must
  wait (its agency already runs the most it may, or another task holds the run) is queued again
  with a countdown, as a new message. So is a run whose provider quota is used up
  (``waiting_quota``: at its ``retry_at``, at most ``MAX_RETRY_COUNTDOWN`` away), and, once, a
  run the soft time limit stopped (``continuation=1``: it continues from its last checkpoint; a
  second time it fails with ``timeout``, spec §7.7).
- ``agents.expire_runs`` (beat, daily): ends the runs that have waited for decisions longer than
  ``AGENT_APPROVAL_DAYS`` (status ``expired``, spec §7.7), agency by agency.
- ``agents.delete_unneeded_threads`` and ``agents.purge_old_runs`` (beat, daily; E8-08, spec
  §10.5): delete the checkpoints no run needs (a failed run's after ``AGENT_FAILED_THREAD_DAYS``),
  and the runs that ended more than ``AGENT_RETENTION_DAYS`` ago with their records.
- ``agents.toy_start`` and ``agents.toy_resume``: E8-01's toy graph (:mod:`app.modules.agents.toy`),
  kept as the runtime's own test.

Tenant tasks: the agency is the ``agency_id`` keyword (``TenantTask``). Each opens its database
sessions and its checkpointer connection inside the task, never at import, so no connection
crosses the worker's fork (the engine below connects lazily).
"""

from __future__ import annotations

import functools
import uuid
from datetime import timedelta
from typing import Final

import structlog
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from app.modules.agents import rediscovery, repository, toy
from app.modules.identity import service as identity_service
from app.modules.identity.schemas import AgencySummary
from app.platform.celery_app import AGENCY_ID_ARG, MAX_RETRY_COUNTDOWN, TenantTask, celery_app
from app.platform.config import settings
from app.platform.tenancy import bind, guard_in_development

logger = structlog.get_logger()

RUN_TASK: Final = "agents.run_rediscovery"
RESUME_TASK: Final = "agents.resume_rediscovery"
EXPIRE_TASK: Final = "agents.expire_runs"
THREADS_TASK: Final = "agents.delete_unneeded_threads"
PURGE_TASK: Final = "agents.purge_old_runs"

QUEUED_RETRY_SECONDS: Final = 15
"""When a run waits for a free slot in its agency, the task looks again after this long."""
BUSY_RETRY_SECONDS: Final = 5
"""When another task holds the run (spec §7.7: concurrent resumes), it tries again after this."""

# The application role, like the API and the other workers (EPIC-02 §6.2).
sync_engine = create_engine(
    settings.SYNC_DATABASE_URL,
    pool_pre_ping=True,
    pool_size=settings.WORKER_DB_POOL_SIZE,
    max_overflow=settings.WORKER_DB_MAX_OVERFLOW,
)
guard_in_development(sync_engine, settings.APP_ENV)
SyncSession = sessionmaker(bind=sync_engine)


class AgentTask(TenantTask):
    """An agent task: a :class:`TenantTask` whose sessions come from :data:`SyncSession` (its
    checkpointer connection is its own: ``checkpointer.open_for``)."""

    abstract = True

    def session_factory(self) -> Session:
        return SyncSession()

    def context(self, run_id: str, agency_id: str) -> rediscovery.RunContext:
        agency = self.agency_from(agency_id)
        return rediscovery.RunContext(
            agency_id=agency, run_id=uuid.UUID(run_id), session=lambda: self.tenant_session(agency)
        )


# ── Dispatch ──────────────────────────────────────────────────
def enqueue_run(
    run_id: uuid.UUID, agency_id: uuid.UUID, countdown: int | None = None, continuation: int = 0
) -> None:
    kwargs: dict[str, object] = {AGENCY_ID_ARG: str(agency_id)}
    if continuation:
        kwargs["continuation"] = continuation
    run_rediscovery.apply_async(args=(str(run_id),), kwargs=kwargs, countdown=countdown or 0)


def enqueue_resume(run_id: uuid.UUID, agency_id: uuid.UUID, countdown: int | None = None) -> None:
    resume_rediscovery.apply_async(
        args=(str(run_id),), kwargs={AGENCY_ID_ARG: str(agency_id)}, countdown=countdown or 0
    )


# ── The rediscovery run ───────────────────────────────────────
@celery_app.task(name=RUN_TASK, base=AgentTask, bind=True)
def run_rediscovery(self: AgentTask, run_id: str, agency_id: str, continuation: int = 0) -> str:
    ctx = self.context(run_id, agency_id)
    try:
        outcome = rediscovery.run(ctx, continuation=continuation)
    except rediscovery.Busy:
        enqueue_run(ctx.run_id, ctx.agency_id, BUSY_RETRY_SECONDS, continuation)
        return "busy"
    if outcome == "queued":
        enqueue_run(ctx.run_id, ctx.agency_id, QUEUED_RETRY_SECONDS, continuation)
    elif outcome == "quota":
        delay = min(rediscovery.seconds_until_retry(ctx), MAX_RETRY_COUNTDOWN)
        enqueue_run(ctx.run_id, ctx.agency_id, delay, continuation)
    elif outcome == "continue":
        enqueue_run(ctx.run_id, ctx.agency_id, None, continuation + 1)
    return outcome


@celery_app.task(name=RESUME_TASK, base=AgentTask, bind=True)
def resume_rediscovery(self: AgentTask, run_id: str, agency_id: str) -> str:
    ctx = self.context(run_id, agency_id)
    try:
        return rediscovery.resume(ctx)
    except rediscovery.Busy:
        enqueue_resume(ctx.run_id, ctx.agency_id, BUSY_RETRY_SECONDS)
        return "busy"


def _bound_session(agency_id: uuid.UUID) -> Session:
    db = SyncSession()
    bind(db, agency_id)
    return db


@celery_app.task(name=EXPIRE_TASK)
def expire_runs() -> dict[str, int]:
    """The daily sweep (beat): every agency's runs waiting for decisions past ``expires_at``
    are expired (:func:`rediscovery.expire`), each in sessions bound to its agency. Returns the
    number expired by agency slug; a run a resume task holds is left for the next sweep."""
    report: dict[str, int] = {}
    for agency in _agencies():
        with _bound_session(agency.id) as db:
            due = repository.runs_to_expire_sync(db, rediscovery.now())
        expired = 0
        for run_id in due:
            ctx = rediscovery.RunContext(
                agency_id=agency.id,
                run_id=run_id,
                session=functools.partial(_bound_session, agency.id),
            )
            expired += rediscovery.expire(ctx)
        if due:
            report[agency.slug] = expired
            logger.info("agent_runs_expired", agency=agency.slug, due=len(due), expired=expired)
    return report


@celery_app.task(name=THREADS_TASK)
def delete_unneeded_threads() -> dict[str, int]:
    """The daily sweep (beat) of checkpoints (spec §10.5): in every agency, the threads no run
    needs (:func:`repository.unneeded_threads_sync`) are deleted, a failed run's once it has
    been failed ``AGENT_FAILED_THREAD_DAYS``. Returns the number deleted by agency slug."""
    before = rediscovery.now() - timedelta(days=settings.AGENT_FAILED_THREAD_DAYS)
    report: dict[str, int] = {}
    for agency in _agencies():
        with _bound_session(agency.id) as db:
            threads = repository.unneeded_threads_sync(db, before)
            repository.delete_threads_sync(db, threads)
            db.commit()
        if threads:
            report[agency.slug] = len(threads)
            logger.info("agent_threads_deleted", agency=agency.slug, threads=len(threads))
    return report


@celery_app.task(name=PURGE_TASK)
def purge_old_runs() -> dict[str, int]:
    """The daily purge (beat) of agent records (spec §10.5): in every agency, the runs that
    ended more than ``AGENT_RETENTION_DAYS`` ago are deleted with their suggestions, decisions
    and steps (and any checkpoints left). Waiting and running runs are never touched. Returns
    the number purged by agency slug."""
    before = rediscovery.now() - timedelta(days=settings.AGENT_RETENTION_DAYS)
    report: dict[str, int] = {}
    for agency in _agencies():
        with _bound_session(agency.id) as db:
            purged = repository.purge_finished_runs_sync(db, before)
            db.commit()
        if purged:
            report[agency.slug] = len(purged)
            logger.info("agent_runs_purged", agency=agency.slug, runs=len(purged))
    return report


def _agencies() -> list[AgencySummary]:
    """Every agency, for a sweep that goes through them one by one."""
    with SyncSession() as db:
        return identity_service.all_agencies_sync(db)


# ── E8-01's toy graph ─────────────────────────────────────────
@celery_app.task(name="agents.toy_start", base=AgentTask, bind=True)
def toy_start(self: AgentTask, run_id: str, agency_id: str) -> str:
    return toy.start(self.agency_from(agency_id), uuid.UUID(run_id))


@celery_app.task(name="agents.toy_resume", base=AgentTask, bind=True)
def toy_resume(self: AgentTask, run_id: str, agency_id: str, approval: str) -> str:
    return toy.resume(self.agency_from(agency_id), uuid.UUID(run_id), approval)
