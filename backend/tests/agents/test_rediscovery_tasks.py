"""The rediscovery run's tasks and state machine (spec EPIC-06-08 §7.7–7.8; E8-02, E8-04).

``agents.run_rediscovery`` and ``agents.resume_rediscovery`` run eagerly (``.apply``) on the
real checkpointer and the whole graph, with the fake AI on ``tests.agents.runs``'s small pool;
the ``agent_*`` rows go through ``agent_db``'s rolled-back connection. The state machine:
``queued → running → awaiting_approval ⇄ applying → completed``; a run with no suggestion
completes at once; cancellation and failure; at most N runs executing per agency; a run another
task holds waits; redelivered tasks change nothing. What each node does, and the failures of a
run (retries, quota, budgets, the time limit), are ``test_rediscovery_graph.py``'s.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.orm import Session

from app.modules.agents import checkpointer, tasks
from app.modules.agents.rediscovery import SAFE_FAILURE
from tests.agents.runs import (
    AGENCY,
    Threads,
    checkpoints,
    decide,
    make_campaign,
    make_run,
    reload,
    resume,
    start,
    statuses,
    step_rows,
    steps,
)
from tests.fakes import CeleryRecorder

SEARCH = ["understand", "plan_search", "retrieve", "evaluate", "plan_search", "retrieve",
          "evaluate", "plan_search"]  # fmt: skip
"""The search on the pool: round 1, round 2 (two weak must-haves), round 3 finds no new query."""


def _nodes(db: Session, run: Any) -> list[str]:
    return [node for node, _ in steps(db, run)]


# ── The state machine ─────────────────────────────────────────
def test_a_run_without_suggestions_completes_at_once(
    agent_db: Session,
    run_threads: Threads,
    ai: Callable[..., Any],
    pool: dict[str, uuid.UUID],
    run_events: Callable[[], list[dict[str, Any]]],
) -> None:
    campaign = make_campaign(agent_db, required_skills=["Haskell"], description="Functional work.")
    run = make_run(agent_db, run_threads, campaign)
    assert start(run) == "completed"

    done = reload(agent_db, run)
    assert (done.status, done.step, done.suggestion_count) == ("completed", None, 0)
    assert done.started_at is not None and done.finished_at is not None
    assert done.candidates_checked == 3  # checked, but nobody has Haskell
    assert _nodes(agent_db, run)[-4:] == ["check_each", "check_each", "check_each", "select"]
    assert statuses(agent_db, run) == {}
    assert checkpoints(run) == 0  # the thread is deleted when the run ends
    events = run_events()
    assert events[0]["status"] == "running" and events[-1]["status"] == "completed"
    assert all(set(e) <= {"event", "run_id", "status", "step", "round", "checked", "of",
                          "suggestions"} for e in events)  # fmt: skip


def test_suggestions_wait_for_decisions_and_each_batch_is_applied(
    agent_db: Session,
    run_threads: Threads,
    ai: Callable[..., Any],
    campaign: uuid.UUID,
    pool: dict[str, uuid.UUID],
) -> None:
    ana, bo = pool["ana"], pool["bo"]
    run = make_run(agent_db, run_threads, campaign)

    assert start(run) == "waiting"
    waiting = reload(agent_db, run)
    assert (waiting.status, waiting.step, waiting.suggestion_count) == (
        "awaiting_approval",
        "wait",
        2,
    )
    assert waiting.expires_at is not None and waiting.expires_at > datetime.now(UTC)
    assert statuses(agent_db, run) == {ana: "pending", bo: "pending"}
    assert checkpoints(run) > 0

    decide(agent_db, run, ana, "approve")
    assert resume(run) == "waiting"  # Bo is still pending
    assert reload(agent_db, run).status == "awaiting_approval"

    decide(agent_db, run, bo, "skip")
    assert resume(run) == "completed"
    done = reload(agent_db, run)
    assert done.status == "completed" and done.expires_at is None
    # Ana is in the campaign's Sourced stage (test_rediscovery_apply.py: what that writes).
    assert statuses(agent_db, run) == {ana: "applied", bo: "skipped"}
    assert checkpoints(run) == 0
    assert _nodes(agent_db, run) == [
        *SEARCH, "check_each", "check_each", "check_each", "select", "draft",
        "wait", "wait", "apply", "wait", "wait", "apply",
    ]  # fmt: skip


def test_redelivered_tasks_change_nothing(
    agent_db: Session,
    run_threads: Threads,
    ai: Callable[..., Any],
    campaign: uuid.UUID,
    pool: dict[str, uuid.UUID],
) -> None:
    run = make_run(agent_db, run_threads, campaign)
    assert start(run) == "waiting"
    done = len(steps(agent_db, run))

    assert start(run) == "nothing"  # the run task again: waiting is resume's business
    assert resume(run) == "waiting"  # a resume without a decision waits again
    assert reload(agent_db, run).status == "awaiting_approval"
    assert statuses(agent_db, run) == {pool["ana"]: "pending", pool["bo"]: "pending"}
    # The resumed wait runs again from its start, apply finds no decision, and wait waits again.
    assert _nodes(agent_db, run)[done:] == ["wait", "apply", "wait"]


def test_a_finished_run_is_left_alone(
    agent_db: Session, run_threads: Threads, campaign: uuid.UUID
) -> None:
    run = make_run(agent_db, run_threads, campaign, status="completed")
    assert start(run) == "nothing"
    assert resume(run) == "nothing"
    assert steps(agent_db, run) == []


# ── Cancellation, failure, deletion ───────────────────────────
def test_a_cancel_request_stops_the_run_at_its_next_node(
    agent_db: Session,
    run_threads: Threads,
    ai: Callable[..., Any],
    campaign: uuid.UUID,
    pool: dict[str, uuid.UUID],
) -> None:
    ana, bo = pool["ana"], pool["bo"]
    run = make_run(agent_db, run_threads, campaign)
    assert start(run) == "waiting"
    decide(agent_db, run, ana, "approve")
    waiting = reload(agent_db, run)
    waiting.cancel_requested_at = datetime.now(UTC)
    agent_db.commit()

    assert resume(run) == "cancelled"
    cancelled = reload(agent_db, run)
    assert cancelled.status == "cancelled" and cancelled.finished_at is not None
    # Undecided and approved-but-not-applied are cancelled.
    assert statuses(agent_db, run) == {ana: "cancelled", bo: "cancelled"}
    assert checkpoints(run) == 0


def test_a_cancel_asked_while_applying_is_not_written_over(
    agent_db: Session,
    run_threads: Threads,
    ai: Callable[..., Any],
    campaign: uuid.UUID,
    pool: dict[str, uuid.UUID],
) -> None:
    """The API only asks an executing run to stop; the worker's next move sees it and cancels,
    rather than setting the run back to waiting (check-and-set under the run's row lock)."""
    run = make_run(agent_db, run_threads, campaign)
    assert start(run) == "waiting"
    applying = reload(agent_db, run)
    applying.status = "applying"
    applying.cancel_requested_at = datetime.now(UTC)
    agent_db.commit()

    assert resume(run) == "cancelled"
    assert reload(agent_db, run).status == "cancelled"
    assert checkpoints(run) == 0


def test_a_queued_run_cancelled_before_it_starts_never_runs_a_node(
    agent_db: Session, run_threads: Threads, campaign: uuid.UUID
) -> None:
    run = make_run(agent_db, run_threads, campaign, cancel_requested_at=datetime.now(UTC))
    assert start(run) == "cancelled"
    assert reload(agent_db, run).status == "cancelled"
    assert steps(agent_db, run) == []


def test_a_failing_node_fails_the_run_with_a_safe_message(
    agent_db: Session,
    run_threads: Threads,
    ai: Callable[..., Any],
    campaign: uuid.UUID,
) -> None:
    ai(brief_job=[KeyError("Ana Example's resume says something secret")])  # a bug: no retry
    run = make_run(agent_db, run_threads, campaign)
    assert start(run) == "failed"

    failed = reload(agent_db, run)
    assert (failed.status, failed.step, failed.error_code) == ("failed", "understand", "internal")
    assert failed.error_detail == SAFE_FAILURE
    assert steps(agent_db, run) == [("understand", "error")]
    (step,) = step_rows(agent_db, run)
    assert step.detail == {"error": "KeyError"}  # the class, no text


def test_a_run_whose_campaign_was_deleted_stops(
    agent_db: Session, run_threads: Threads, ai: Callable[..., Any]
) -> None:
    run = make_run(agent_db, run_threads, uuid.uuid4())  # no such campaign
    assert start(run) == "cancelled"
    assert reload(agent_db, run).status == "cancelled"


def test_a_run_deleted_with_its_campaign_stops(
    agent_db: Session,
    run_threads: Threads,
    ai: Callable[..., Any],
    campaign: uuid.UUID,
    pool: dict[str, uuid.UUID],
) -> None:
    run = make_run(agent_db, run_threads, campaign)
    assert start(run) == "waiting"
    agent_db.delete(reload(agent_db, run))
    agent_db.commit()
    assert resume(run) == "nothing"
    assert start(run) == "nothing"


# ── Waiting its turn ──────────────────────────────────────────
def test_an_agency_runs_at_most_its_limit_at_once(
    agent_db: Session, run_threads: Threads, celery_calls: CeleryRecorder
) -> None:
    for _ in range(2):  # AGENT_MAX_RUNNING_PER_AGENCY
        make_run(agent_db, run_threads, make_campaign(agent_db), status="running")
    run = make_run(agent_db, run_threads, make_campaign(agent_db))

    assert start(run) == "queued"
    assert reload(agent_db, run).status == "queued"
    (again,) = celery_calls.for_task(tasks.RUN_TASK)
    assert again.args == (str(run.id),) and again.kwargs == {"agency_id": str(AGENCY)}
    assert again.options["countdown"] == tasks.QUEUED_RETRY_SECONDS


def test_a_run_another_task_holds_waits(
    agent_db: Session, run_threads: Threads, campaign: uuid.UUID, celery_calls: CeleryRecorder
) -> None:
    run = make_run(agent_db, run_threads, campaign, status="awaiting_approval")
    holder = checkpointer.connect(AGENCY)
    try:
        holder.execute("SELECT pg_advisory_lock(hashtextextended(%s, 0))", (run.thread_id,))
        assert resume(run) == "busy"
    finally:
        holder.close()
    (again,) = celery_calls.for_task(tasks.RESUME_TASK)
    assert again.options["countdown"] == tasks.BUSY_RETRY_SECONDS
    assert reload(agent_db, run).status == "awaiting_approval"


def test_the_tasks_route_to_the_agent_queue() -> None:
    from app.platform.celery_app import celery_app

    for name in (tasks.RUN_TASK, tasks.RESUME_TASK):
        assert celery_app.amqp.router.route({}, name)["queue"].name == "agent_queue"
