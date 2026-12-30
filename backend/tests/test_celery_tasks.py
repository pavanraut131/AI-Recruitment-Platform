"""The Celery app and task names the worker containers and queued messages depend on.

E0-10 moved the tasks from ``workers/`` to ``app/modules/ingestion/tasks.py`` and the Celery
CLI target from ``workers.celery_app`` to ``app.platform.celery_app``. The registered task names
and routes must stay exactly as they were, or messages already in Redis (and Flower's history)
would point at tasks no worker knows. New tasks (E6-03's indexing) are added, never renamed.
"""

from celery.app.utils import find_app

from app.modules.ingestion import tasks
from app.platform import celery_app as platform_celery_app

TASK_NAMES = [
    "agents.delete_unneeded_threads",  # E8-08: the daily sweep of checkpoints
    "agents.expire_runs",  # E8-05: the daily expiry of runs waiting for decisions
    "agents.purge_old_runs",  # E8-08: the daily purge after the retention period
    "agents.resume_rediscovery",  # E8-02
    "agents.run_rediscovery",  # E8-02
    "agents.toy_resume",  # E8-01: the toy graph, the runtime's own test
    "agents.toy_start",  # E8-01
    "identity.purge_expired",  # E2-07
    "identity.send_email",  # E2-07
    "ingestion.backfill_agency",  # E6-03
    "ingestion.check_unindexed",  # E6-03
    "ingestion.index_person",  # E6-03
    "ingestion.read_campaign_brief",  # E7-02
    "ingestion.rescore_application",  # E7-03
    "workers.ai_task.process_candidate_ai",
    "workers.extract_task.extract_resume",
]
ROUTES = {
    "workers.extract_task.extract_resume": {"queue": "extract_queue"},
    "workers.ai_task.process_candidate_ai": {"queue": "ai_queue"},
    "ingestion.index_person": {"queue": "ai_queue"},  # E6-03: embedding calls, like the AI step
    "ingestion.backfill_agency": {"queue": "default"},  # E6-03: only queues index_person
    "ingestion.check_unindexed": {"queue": "default"},  # E6-03: the daily check
    "ingestion.read_campaign_brief": {"queue": "ai_queue"},  # E7-02: a model call
    "ingestion.rescore_application": {"queue": "ai_queue"},  # E7-03: a model call
    "identity.*": {"queue": "default"},  # E2-07: the worker_default service
    "agents.*": {"queue": "agent_queue"},  # E8-02: their own queue and worker
}


def test_celery_cli_target_registers_the_tasks_under_their_original_names() -> None:
    app = find_app("app.platform.celery_app")  # what `celery -A app.platform.celery_app` resolves
    assert app is platform_celery_app.celery_app

    app.loader.import_default_modules()  # the `include` list, as a worker does at startup
    registered = sorted(name for name in app.tasks if not name.startswith("celery."))
    assert registered == TASK_NAMES
    assert app.conf.task_routes == ROUTES


def test_identity_tasks_run_on_the_default_queue_and_the_purge_daily() -> None:
    from celery.schedules import crontab

    from app.modules.identity import tasks as identity_tasks

    app = platform_celery_app.celery_app
    assert app.conf.task_default_queue == "default"
    assert identity_tasks.send_email.name == identity_tasks.SEND_EMAIL_TASK == "identity.send_email"
    assert identity_tasks.purge_expired.name == identity_tasks.PURGE_EXPIRED_TASK
    assert {identity_tasks.SEND_EMAIL_TASK, identity_tasks.PURGE_EXPIRED_TASK} <= set(TASK_NAMES)
    assert identity_tasks.send_email.queue == identity_tasks.purge_expired.queue == "default"
    # The first beat schedule (spec §4.3): the purge, once a day; then (E6-03) the daily check
    # for People left out of the talent-search index; then (E8-05) the agent runs' expiry, and
    # (E8-08) the sweep of checkpoints no run needs and the purge of old runs.
    assert app.conf.beat_schedule == {
        "identity.purge_expired": {
            "task": "identity.purge_expired",
            "schedule": crontab(hour=3, minute=17),
        },
        "ingestion.check_unindexed": {
            "task": "ingestion.check_unindexed",
            "schedule": crontab(hour=3, minute=47),
        },
        "agents.expire_runs": {"task": "agents.expire_runs", "schedule": crontab(hour=4, minute=7)},
        "agents.delete_unneeded_threads": {
            "task": "agents.delete_unneeded_threads",
            "schedule": crontab(hour=4, minute=27),
        },
        "agents.purge_old_runs": {
            "task": "agents.purge_old_runs",
            "schedule": crontab(hour=4, minute=47),
        },
    }


def test_task_objects_use_the_original_names_and_queues() -> None:
    assert tasks.extract_resume.name == tasks.EXTRACT_TASK_NAME == TASK_NAMES[-1]
    assert tasks.process_candidate_ai.name == tasks.AI_TASK_NAME == TASK_NAMES[-2]
    assert tasks.extract_resume.queue == "extract_queue"
    assert tasks.process_candidate_ai.queue == "ai_queue"
    assert (tasks.extract_resume.max_retries, tasks.extract_resume.default_retry_delay) == (3, 30)
    assert (
        tasks.process_candidate_ai.max_retries,
        tasks.process_candidate_ai.default_retry_delay,
    ) == (
        3,
        60,
    )


def test_workers_log_their_own_lines_at_their_own_level() -> None:
    """structlog's lines go straight to stdout (JSON outside DEBUG), not through Celery's stdout
    redirect, which logged every one of them again at WARNING (found on the release stack)."""
    assert platform_celery_app.celery_app.conf.worker_redirect_stdouts is False


def test_celery_keeps_the_json_logging_outside_debug() -> None:
    """E5-01: a ``setup_logging`` receiver keeps Celery from installing its plain-text format,
    so its own lines (worker start, task received / succeeded) are JSON with ``severity``."""
    from celery.signals import setup_logging

    receivers = [r for _, r in setup_logging.receivers]
    assert platform_celery_app._keep_our_logging in receivers  # the suite runs DEBUG=false


def test_the_visibility_timeout_outlasts_every_countdown_and_task() -> None:
    """E5-01, EPIC-05 §4.2: a message stays unacknowledged for a retry's countdown and then the
    task's run; a visibility timeout shorter than that delivers it a second time."""
    from app.modules.ai.service import AIQuotaExceeded
    from app.modules.identity import tasks as identity_tasks

    c = platform_celery_app
    conf = c.celery_app.conf
    assert conf.broker_transport_options["visibility_timeout"] == c.VISIBILITY_TIMEOUT
    assert (conf.task_soft_time_limit, conf.task_time_limit) == (
        c.TASK_SOFT_TIME_LIMIT,
        c.TASK_TIME_LIMIT,
    )
    assert c.TASK_SOFT_TIME_LIMIT < c.TASK_TIME_LIMIT
    assert c.VISIBILITY_TIMEOUT >= c.MAX_RETRY_COUNTDOWN + c.TASK_TIME_LIMIT
    assert conf.task_acks_late is True

    # Every countdown in the code is within MAX_RETRY_COUNTDOWN.
    countdowns = [
        tasks.extract_resume.default_retry_delay,
        tasks.AI_RETRY_DELAY,
        tasks.QUOTA_RETRY_FALLBACK_DELAY,
        identity_tasks.SEND_RETRY_BACKOFF_MAX,
        # A provider asking for an hour is capped.
        tasks.quota_retry_delay(AIQuotaExceeded("quota", retry_after=3600)),
    ]
    assert max(countdowns) <= c.MAX_RETRY_COUNTDOWN
    assert tasks.quota_retry_delay(AIQuotaExceeded("quota", retry_after=3600)) == (
        c.MAX_RETRY_COUNTDOWN
    )
