"""The rediscovery run's tasks with the search stubbed (spec EPIC-06-08 §7.7–7.8; E8-02).

``agents.run_rediscovery`` and ``agents.resume_rediscovery`` run eagerly (``.apply``) on the
real checkpointer; the ``agent_*`` rows go through ``agent_db``'s rolled-back connection. The
state machine: ``queued → running → awaiting_approval ⇄ applying → completed``; a run with no
suggestions completes at once; cancellation and failure; at most N runs executing per agency; a
run another task holds waits; redelivered tasks change nothing. Each node is a step and an
``agent_run_update`` event (counts only).
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.agents import checkpointer, rediscovery, tasks
from app.modules.agents.models import AgentDecision, AgentRun, AgentStep, AgentSuggestion
from tests.agents.helpers import raw_rows
from tests.default_agency import DEFAULT_AGENCY_ID
from tests.fakes import CeleryRecorder

AGENCY = DEFAULT_AGENCY_ID
Threads = list[tuple[uuid.UUID, uuid.UUID]]


def _run(db: Session, threads: Threads, status: str = "queued", **values: Any) -> AgentRun:
    run_id = uuid.uuid4()
    run = AgentRun(
        id=run_id,
        agency_id=AGENCY,
        campaign_id=values.pop("campaign_id", uuid.uuid4()),
        kind="rediscovery",
        status=status,
        thread_id=checkpointer.thread_id(AGENCY, run_id),
        started_by_user_id=uuid.uuid4(),
        **values,
    )
    db.add(run)
    db.commit()
    threads.append((AGENCY, run_id))
    return run


def _start(run: AgentRun) -> str:
    result: str = tasks.run_rediscovery.apply(
        args=(str(run.id),), kwargs={"agency_id": str(AGENCY)}
    ).get()
    return result


def _resume(run: AgentRun) -> str:
    result: str = tasks.resume_rediscovery.apply(
        args=(str(run.id),), kwargs={"agency_id": str(AGENCY)}
    ).get()
    return result


def _reload(db: Session, run: AgentRun) -> AgentRun:
    db.expire_all()
    fresh = db.get(AgentRun, run.id)
    assert fresh is not None
    return fresh


def _suggestions(db: Session, run: AgentRun) -> dict[uuid.UUID, str]:
    db.expire_all()
    rows = db.scalars(select(AgentSuggestion).where(AgentSuggestion.run_id == run.id))
    return {s.person_id: s.status for s in rows}


def _steps(db: Session, run: AgentRun) -> list[tuple[str, str]]:
    rows = db.scalars(select(AgentStep).where(AgentStep.run_id == run.id).order_by(AgentStep.seq))
    return [(s.node, s.status) for s in rows]


def _checkpoints(run: AgentRun) -> int:
    rows = raw_rows(
        AGENCY, "SELECT count(*) AS n FROM checkpoints WHERE thread_id = %s", run.thread_id
    )
    return int(rows[0]["n"])


def _decide(db: Session, run: AgentRun, person: uuid.UUID, decision: str) -> None:
    """What the decisions endpoint writes: a decision row and the suggestion's status."""
    suggestion = db.scalar(
        select(AgentSuggestion).where(
            AgentSuggestion.run_id == run.id, AgentSuggestion.person_id == person
        )
    )
    assert suggestion is not None
    db.add(
        AgentDecision(
            agency_id=AGENCY,
            run_id=run.id,
            suggestion_id=suggestion.id,
            decision=decision,
            decided_by_user_id=uuid.uuid4(),
        )
    )
    suggestion.status = "approved" if decision == "approve" else "skipped"
    db.commit()


@pytest.fixture
def found(monkeypatch: pytest.MonkeyPatch) -> list[uuid.UUID]:
    """The People the stubbed search finds (empty unless a test adds some)."""
    people: list[uuid.UUID] = []
    monkeypatch.setattr(
        rediscovery,
        "find_candidates",
        lambda run: [rediscovery.Candidate(person_id=p, outreach_line="Hi") for p in people],
    )
    return people


# ── The state machine ─────────────────────────────────────────
def test_a_run_without_suggestions_completes_at_once(
    agent_db: Session, run_threads: Threads, run_events: Callable[[], list[dict[str, Any]]]
) -> None:
    run = _run(agent_db, run_threads)
    assert _start(run) == "completed"

    done = _reload(agent_db, run)
    assert (done.status, done.step, done.suggestion_count) == ("completed", None, 0)
    assert done.started_at is not None and done.finished_at is not None
    assert _steps(agent_db, run) == [("find", "ok"), ("wait", "ok"), ("apply", "ok")]
    assert _checkpoints(run) == 0  # the thread is deleted when the run ends
    statuses = [e["status"] for e in run_events()]
    assert statuses[0] == "running" and statuses[-1] == "completed"
    assert all(set(e) <= {"event", "run_id", "status", "step", "round", "checked", "of",
                          "suggestions"} for e in run_events())  # fmt: skip


def test_suggestions_wait_for_decisions_and_each_batch_is_applied(
    agent_db: Session, run_threads: Threads, found: list[uuid.UUID]
) -> None:
    ana, bo = uuid.uuid4(), uuid.uuid4()
    found.extend([ana, bo])
    run = _run(agent_db, run_threads)

    assert _start(run) == "waiting"
    waiting = _reload(agent_db, run)
    assert (waiting.status, waiting.step, waiting.suggestion_count) == (
        "awaiting_approval",
        "wait",
        2,
    )
    assert waiting.expires_at is not None and waiting.expires_at > datetime.now(UTC)
    assert _suggestions(agent_db, run) == {ana: "pending", bo: "pending"}
    assert _checkpoints(run) > 0

    _decide(agent_db, run, ana, "approve")
    assert _resume(run) == "waiting"  # Bo is still pending
    assert _reload(agent_db, run).status == "awaiting_approval"

    _decide(agent_db, run, bo, "skip")
    assert _resume(run) == "completed"
    done = _reload(agent_db, run)
    assert done.status == "completed" and done.expires_at is None
    # E8-05 applies approvals; until then an approved suggestion stays approved.
    assert _suggestions(agent_db, run) == {ana: "approved", bo: "skipped"}
    assert _checkpoints(run) == 0
    nodes = [node for node, _ in _steps(agent_db, run)]
    assert nodes == ["find", "wait", "wait", "apply", "wait", "wait", "apply"]


def test_redelivered_tasks_change_nothing(
    agent_db: Session, run_threads: Threads, found: list[uuid.UUID]
) -> None:
    found.append(uuid.uuid4())
    run = _run(agent_db, run_threads)
    assert _start(run) == "waiting"
    steps = len(_steps(agent_db, run))

    assert _start(run) == "nothing"  # the run task again: waiting is resume's business
    assert _resume(run) == "waiting"  # a resume without a decision waits again
    assert _reload(agent_db, run).status == "awaiting_approval"
    assert _suggestions(agent_db, run) == {found[0]: "pending"}
    # The resumed wait runs again from its start, apply finds no decision, and wait waits again.
    assert [node for node, _ in _steps(agent_db, run)][steps:] == ["wait", "apply", "wait"]


def test_a_finished_run_is_left_alone(agent_db: Session, run_threads: Threads) -> None:
    run = _run(agent_db, run_threads, status="completed")
    assert _start(run) == "nothing"
    assert _resume(run) == "nothing"
    assert _steps(agent_db, run) == []


# ── Cancellation, failure, deletion ───────────────────────────
def test_a_cancel_request_stops_the_run_at_its_next_node(
    agent_db: Session, run_threads: Threads, found: list[uuid.UUID]
) -> None:
    ana, bo, cy = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    found.extend([ana, bo, cy])
    run = _run(agent_db, run_threads)
    assert _start(run) == "waiting"
    _decide(agent_db, run, ana, "approve")
    _decide(agent_db, run, bo, "skip")
    waiting = _reload(agent_db, run)
    waiting.cancel_requested_at = datetime.now(UTC)
    agent_db.commit()

    assert _resume(run) == "cancelled"
    cancelled = _reload(agent_db, run)
    assert cancelled.status == "cancelled" and cancelled.finished_at is not None
    # Undecided and approved-but-not-applied are cancelled; a skip stays a skip.
    assert _suggestions(agent_db, run) == {ana: "cancelled", bo: "skipped", cy: "cancelled"}
    assert _checkpoints(run) == 0


def test_a_cancel_asked_while_applying_is_not_written_over(
    agent_db: Session, run_threads: Threads, found: list[uuid.UUID]
) -> None:
    """The API only asks an executing run to stop; the worker's next move sees it and cancels,
    rather than setting the run back to waiting (check-and-set under the run's row lock)."""
    found.append(uuid.uuid4())
    run = _run(agent_db, run_threads)
    assert _start(run) == "waiting"
    applying = _reload(agent_db, run)
    applying.status = "applying"
    applying.cancel_requested_at = datetime.now(UTC)
    agent_db.commit()

    assert _resume(run) == "cancelled"
    assert _reload(agent_db, run).status == "cancelled"
    assert _checkpoints(run) == 0


def test_a_queued_run_cancelled_before_it_starts_never_runs_a_node(
    agent_db: Session, run_threads: Threads
) -> None:
    run = _run(agent_db, run_threads, cancel_requested_at=datetime.now(UTC))
    assert _start(run) == "cancelled"
    assert _reload(agent_db, run).status == "cancelled"
    assert _steps(agent_db, run) == []


def test_a_failing_node_fails_the_run_with_a_safe_message(
    agent_db: Session, run_threads: Threads, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(run: AgentRun) -> list[rediscovery.Candidate]:
        raise RuntimeError("Ana Example's resume says something secret")

    monkeypatch.setattr(rediscovery, "find_candidates", broken)
    run = _run(agent_db, run_threads)
    assert _start(run) == "failed"

    failed = _reload(agent_db, run)
    assert (failed.status, failed.step, failed.error_code) == ("failed", "find", "internal")
    assert failed.error_detail == rediscovery.SAFE_FAILURE
    assert _steps(agent_db, run) == [("find", "error")]
    step = agent_db.scalar(select(AgentStep).where(AgentStep.run_id == run.id))
    assert step is not None and step.detail == {"error": "RuntimeError"}  # the class, no text


def test_a_run_deleted_with_its_campaign_stops(
    agent_db: Session, run_threads: Threads, found: list[uuid.UUID]
) -> None:
    found.append(uuid.uuid4())
    run = _run(agent_db, run_threads)
    assert _start(run) == "waiting"
    agent_db.delete(_reload(agent_db, run))
    agent_db.commit()
    assert _resume(run) == "nothing"
    assert _start(run) == "nothing"


# ── Waiting its turn ──────────────────────────────────────────
def test_an_agency_runs_at_most_its_limit_at_once(
    agent_db: Session, run_threads: Threads, celery_calls: CeleryRecorder
) -> None:
    for _ in range(2):  # AGENT_MAX_RUNNING_PER_AGENCY
        _run(agent_db, run_threads, status="running")
    run = _run(agent_db, run_threads)

    assert _start(run) == "queued"
    assert _reload(agent_db, run).status == "queued"
    (again,) = celery_calls.for_task(tasks.RUN_TASK)
    assert again.args == (str(run.id),) and again.kwargs == {"agency_id": str(AGENCY)}
    assert again.options["countdown"] == tasks.QUEUED_RETRY_SECONDS


def test_a_run_another_task_holds_waits(
    agent_db: Session, run_threads: Threads, celery_calls: CeleryRecorder
) -> None:
    run = _run(agent_db, run_threads, status="awaiting_approval")
    holder = checkpointer.connect(AGENCY)
    try:
        holder.execute("SELECT pg_advisory_lock(hashtextextended(%s, 0))", (run.thread_id,))
        assert _resume(run) == "busy"
    finally:
        holder.close()
    (again,) = celery_calls.for_task(tasks.RESUME_TASK)
    assert again.options["countdown"] == tasks.BUSY_RETRY_SECONDS
    assert _reload(agent_db, run).status == "awaiting_approval"


def test_the_tasks_route_to_the_agent_queue() -> None:
    from app.platform.celery_app import celery_app

    for name in (tasks.RUN_TASK, tasks.RESUME_TASK):
        assert celery_app.amqp.router.route({}, name)["queue"].name == "agent_queue"
