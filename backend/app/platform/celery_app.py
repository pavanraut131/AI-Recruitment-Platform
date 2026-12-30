"""The Celery application, and :class:`TenantTask`, the base class of every task that touches
tenant data (EPIC-02 spec §6.3).

Queues: ``extract_queue`` and ``ai_queue`` (the upload pipeline, their own workers) and
``default`` (identity's email and purge tasks, E2-07; the ``worker_default`` Compose service).
The **beat** schedule (the ``celery_beat`` service) runs ``identity.purge_expired`` once a day.

Indexing for talent search (E6-03): ``ingestion.index_person`` runs on ``ai_queue`` (it calls the
embedding model, like the pipeline's AI step); ``ingestion.backfill_agency`` (an agency's paced
backfill) and the daily ``ingestion.check_unindexed`` on ``default``.

Agent runs (E8-02): ``agents.*`` on ``agent_queue``, the ``worker_agent`` service's only queue.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

import structlog
from billiard.einfo import ExceptionInfo
from celery import Celery, Task
from celery.exceptions import Reject
from celery.schedules import crontab
from celery.signals import setup_logging, worker_init
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

from app.platform.config import settings
from app.platform.logging import configure_logging
from app.platform.rls import UnsafeDatabaseRole, check_app_role
from app.platform.tenancy import bind

# The workers log like the API: JSON lines unless DEBUG (development keeps the console format).
# Without this a worker kept structlog's default console renderer under APP_ENV=staging, found by
# the release stack (sprint 9, R1).
configure_logging(debug=settings.DEBUG)
logger = structlog.get_logger()


def _keep_our_logging(**_: Any) -> None:
    """Celery configures logging only when no receiver handles ``setup_logging``: with this one
    its own lines (the worker's start, each task received and done) go through the JSON handler
    of :func:`configure_logging`, with ``severity``, instead of its plain-text format (E5-01).
    Development (``DEBUG``) keeps Celery's format."""
    configure_logging(debug=settings.DEBUG)


if not settings.DEBUG:
    setup_logging.connect(_keep_our_logging, weak=False)

celery_app = Celery(
    "resumeai",
    broker=settings.CELERY_BROKER_URL,
    backend=settings.CELERY_RESULT_BACKEND,
    # Imported by worker processes at startup (strings, so platform imports no module). The
    # pipeline's task names predate the module layout and are kept on purpose; see that module.
    include=[
        "app.modules.ingestion.tasks",
        "app.modules.identity.tasks",
        "app.modules.agents.tasks",
    ],
)

DEFAULT_QUEUE = "default"
AGENT_QUEUE = "agent_queue"
PURGE_SCHEDULE = crontab(hour=3, minute=17)
"""identity.purge_expired: daily, at a quiet time (UTC)."""
INDEX_CHECK_SCHEDULE = crontab(hour=3, minute=47)
"""ingestion.check_unindexed: daily, after the purge (UTC)."""
AGENT_EXPIRY_SCHEDULE = crontab(hour=4, minute=7)
"""agents.expire_runs: daily, after the index check (UTC)."""
AGENT_THREADS_SCHEDULE = crontab(hour=4, minute=27)
"""agents.delete_unneeded_threads: daily, after the expiry (whose runs' threads it would catch)."""
AGENT_PURGE_SCHEDULE = crontab(hour=4, minute=47)
"""agents.purge_old_runs: daily, after the threads (UTC)."""
INDEX_BACKFILL_TASK = "ingestion.backfill_agency"
"""An agency's talent-search backfill (E6-03). Named here because identity's operator command
queues it when ``semantic_search`` is turned on, and identity imports no other module."""
BRIEF_TASK = "ingestion.read_campaign_brief"
"""The reading of a campaign's brief (E7-02). Named here because hiring queues it when a
campaign's role, description or skills change, and hiring may not import ingestion, whose AI
workers run it."""
RESCORE_TASK = "ingestion.rescore_application"
"""The rescore of one application (E7-03). Named here because hiring queues it when a person
asks for a rescore, and hiring may not import ingestion."""

# ── Redelivery: the visibility timeout (EPIC-05 §4.2; E5-01) ──
# With the Redis broker a message a worker has taken stays "unacknowledged" until the worker
# acknowledges it: after the task (task_acks_late, below), and for a retry with a countdown only
# after the countdown has passed and the task has run (the worker holds it meanwhile). One left
# unacknowledged longer than the **visibility timeout** is delivered again, to another worker:
# - too short, and a long countdown or a long task runs twice;
# - too long, and the tasks of a worker that died mid-task (killed after its stop_grace_period,
#   out of memory) wait that long before another worker picks them up. A worker that stops
#   normally finishes its running tasks and hands the ones it holds back at once.
# So it is derived from the longest a message can legitimately stay unacknowledged:
MAX_RETRY_COUNTDOWN = 15 * 60
"""The longest countdown of any retry, in seconds: the email back-off's cap (identity.tasks)
and the cap on a provider's quota delay (ingestion.tasks.quota_retry_delay); the pipeline's own
retries wait 30 s (extract) and 60 s (AI)."""
TASK_SOFT_TIME_LIMIT = 10 * 60
"""Seconds a task may run before ``SoftTimeLimitExceeded`` is raised inside it (its usual
failure handling then retries it or marks the resume failed). Measured on the release stack
(E5-01, fake AI, a busy laptop): extraction 17 s, the AI task 7 s, an email 2 s. With Gemini the
AI task makes two calls (each up to 3 attempts) and a scanned PDF's extraction one call per
page; 10 minutes leaves room for a long scanned PDF on a slow provider."""
TASK_TIME_LIMIT = TASK_SOFT_TIME_LIMIT + 60
"""Seconds after which the worker process running a task is killed (a task stuck in a call that
ignores the soft limit)."""
VISIBILITY_TIMEOUT = 2 * (MAX_RETRY_COUNTDOWN + TASK_TIME_LIMIT)
"""52 minutes: a countdown, then the task, with as much again for waiting behind the tasks
already running on the same worker (prefetch is one task per process, but a worker holds every
countdown retry it has received). A message held longer than this (many retries falling due
at once on one busy worker) may run twice: every task is safe to run again (the pipeline's
steps are idempotent, the purge deletes what is left, an email may arrive twice)."""

celery_app.conf.update(
    # Serialization
    task_serializer="json",
    result_serializer="json",
    accept_content=["json"],
    # Timezone
    timezone="UTC",
    enable_utc=True,
    # Routing
    task_routes={
        "workers.extract_task.extract_resume": {"queue": "extract_queue"},
        "workers.ai_task.process_candidate_ai": {"queue": "ai_queue"},
        "ingestion.index_person": {"queue": "ai_queue"},
        BRIEF_TASK: {"queue": "ai_queue"},
        RESCORE_TASK: {"queue": "ai_queue"},
        INDEX_BACKFILL_TASK: {"queue": DEFAULT_QUEUE},
        "ingestion.check_unindexed": {"queue": DEFAULT_QUEUE},
        "identity.*": {"queue": DEFAULT_QUEUE},
        # Agent runs (E8-02, spec EPIC-06-08 §7.8): their own queue and worker (worker_agent),
        # so a run never waits behind resume processing, nor holds it up.
        "agents.*": {"queue": AGENT_QUEUE},
    },
    task_default_queue=DEFAULT_QUEUE,
    # Periodic tasks (the celery_beat service). Names are strings: platform imports no module.
    beat_schedule={
        "identity.purge_expired": {"task": "identity.purge_expired", "schedule": PURGE_SCHEDULE},
        "ingestion.check_unindexed": {
            "task": "ingestion.check_unindexed",
            "schedule": INDEX_CHECK_SCHEDULE,
        },
        "agents.expire_runs": {"task": "agents.expire_runs", "schedule": AGENT_EXPIRY_SCHEDULE},
        "agents.delete_unneeded_threads": {
            "task": "agents.delete_unneeded_threads",
            "schedule": AGENT_THREADS_SCHEDULE,
        },
        "agents.purge_old_runs": {
            "task": "agents.purge_old_runs",
            "schedule": AGENT_PURGE_SCHEDULE,
        },
    },
    # Retry config
    task_acks_late=True,
    task_reject_on_worker_lost=True,
    task_max_retries=3,
    # Redelivery and time limits (derived above).
    broker_transport_options={"visibility_timeout": VISIBILITY_TIMEOUT},
    task_soft_time_limit=TASK_SOFT_TIME_LIMIT,
    task_time_limit=TASK_TIME_LIMIT,
    # Result expiry
    result_expires=86400,  # 24 hours
    # Worker optimizations
    worker_prefetch_multiplier=1,
    task_always_eager=False,
    # Monitoring
    worker_send_task_events=True,
    task_send_sent_event=True,
    # Logging: structlog writes its lines to stdout itself. Celery's default redirect of stdout
    # would log each of them again through its own logger at WARNING (with a second timestamp
    # and level), so every info line of a task read as a warning.
    worker_redirect_stdouts=False,
)


# ── Start-up check (spec §6.2) ────────────────────────────────
@worker_init.connect
def _refuse_unsafe_database_role(**_: Any) -> None:
    """A worker refuses to start when its database user would bypass row-level security (a
    superuser, ``BYPASSRLS``, or a table owner): it exits before consuming any message."""
    engine = create_engine(settings.SYNC_DATABASE_URL, poolclass=NullPool)
    try:
        with engine.connect() as connection:
            role = check_app_role(connection, "the Celery worker")
    except UnsafeDatabaseRole as exc:
        logger.critical("unsafe_database_role", error=str(exc))
        # SystemExit, not an exception: Celery logs and swallows a signal handler's exceptions.
        raise SystemExit(f"FATAL: {exc}") from exc
    finally:
        engine.dispose()
    logger.info("database_role_checked", role=role)


# ── Tenant tasks ──────────────────────────────────────────────
AGENCY_ID_ARG = "agency_id"
"""The keyword argument that carries a tenant task's agency (a UUID string)."""


class MissingAgency(ValueError):
    """A tenant task's message carries no ``agency_id``."""


# celery-types makes Task generic over (params, return); the runtime class is not subscriptable.
if TYPE_CHECKING:
    _Task = Task[..., Any]
else:
    _Task = Task


class TenantTask(_Task):
    """Base class of the tasks that touch tenant data (spec §6.3).

    Such a task takes its agency **explicitly**, as the keyword argument ``agency_id`` (the
    task names and positional arguments stay as they were: they are a contract). The class

    - validates it in ``before_start`` and binds it to the structlog context, so every log line
      of the task names its agency (unbound again in ``after_return``);
    - opens database sessions bound to it (:meth:`tenant_session`), which the task body and its
      failure handlers use: every query of the task is filtered to that agency, and every
      transaction starts with it in ``app.agency_id``.

    **A message without ``agency_id``** (queued by code older than E2-03) is **rejected**
    (E2-04): logged as ``task_without_agency_id`` and dropped (``Reject``, not re-queued) before
    the task body or its failure handlers run, so it writes nothing. Under row-level security
    it could not run for "the default agency" safely; the RLS runbook drains the queues before
    the deploy. An ``agency_id`` that is not a UUID fails the task, also before it writes.

    Subclasses provide :meth:`session_factory` (the worker's ``sessionmaker``).
    """

    abstract = True

    @staticmethod
    def agency_from(value: object) -> uuid.UUID:
        """The agency a task argument names. Raises :class:`MissingAgency` for ``None`` (a
        message without one) and ``ValueError`` for anything that is not a UUID."""
        if value is None:
            raise MissingAgency("the task message has no agency_id")
        return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))

    def agency_of(self, args: tuple[Any, ...], kwargs: Mapping[str, Any] | None) -> uuid.UUID:
        """The agency of a task call (its ``agency_id`` keyword, or its second positional
        argument)."""
        value = (kwargs or {}).get(AGENCY_ID_ARG)
        if value is None and len(args) > 1:
            value = args[1]
        return self.agency_from(value)

    def before_start(self, task_id: str, args: tuple[Any, ...], kwargs: dict[str, Any]) -> None:
        try:
            agency_id = self.agency_of(args, kwargs)  # an invalid id fails the task here
        except MissingAgency as exc:
            logger.error("task_without_agency_id", task=self.name, task_id=task_id, args=args)
            raise Reject(exc, requeue=False) from exc
        structlog.contextvars.bind_contextvars(agency_id=str(agency_id))

    def after_return(
        self,
        status: str,
        retval: Any,
        task_id: str,
        args: tuple[Any, ...],
        kwargs: dict[str, Any],
        einfo: ExceptionInfo,
    ) -> None:
        structlog.contextvars.unbind_contextvars("agency_id")

    def session_factory(self) -> Session:
        """A new, unbound database session (provided by the subclass)."""
        raise NotImplementedError

    def tenant_session(self, agency_id: uuid.UUID) -> Session:
        """A new database session bound to ``agency_id``."""
        session = self.session_factory()
        bind(session, agency_id)
        return session
