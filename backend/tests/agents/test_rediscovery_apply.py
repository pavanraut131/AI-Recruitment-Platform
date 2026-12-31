"""Approve and apply (spec EPIC-06-08 §7.6–7.7; E8-05).

An approved suggestion lands in the campaign's ``sourced`` stage exactly once: the Person's
latest resume copied into the campaign (row and PDF), the application on that copy, its scoring
queued. The run's tasks run eagerly on the real checkpointer and graph, with the fake AI on
``tests.agents.runs``'s pool, whose People each have a processed resume in an earlier campaign.

Idempotency: a crash after the copy, after the commit and before the enqueue, and after the
whole batch, each repaired by running again; two decision batches racing for the run. Then
expiry. (Deleting a sourced application, or the source's campaign, is
``tests/ingestion/test_people_applications.py``'s: it needs real commits and the API.)
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import delete, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.modules.agents import checkpointer, rediscovery, tasks
from app.modules.agents.models import AgentDecision, AgentRun
from app.modules.hiring.models import Application, ApplicationEvent
from app.modules.ingestion import service as ingestion_service
from app.modules.ingestion import tasks as ingestion_tasks
from app.modules.ingestion.models import Resume, ResumeIntegrity
from app.modules.talent.models import Person, PersonResume
from app.platform.tenancy import bind
from tests.agents.runs import (
    AGENCY,
    Threads,
    apply_to,
    checkpoints,
    decide,
    make_run,
    pdf_of,
    reload,
    resume,
    start,
    statuses,
    steps,
    suggestions,
)
from tests.fakes import CeleryRecorder, InMemoryStorage

SCORING = ingestion_tasks.AI_TASK_NAME
UTC_MAX = datetime.max.replace(tzinfo=UTC)


class Crash(BaseException):
    """A worker lost mid-step: not an ``Exception``, so nothing in the run catches it, and
    nothing after it is written (like a killed process)."""


@pytest.fixture
def waiting(
    agent_db: Session,
    run_threads: Threads,
    ai: Callable[..., Any],
    campaign: uuid.UUID,
    pool: dict[str, uuid.UUID],
) -> AgentRun:
    """A run waiting for decisions on Ana and Bo."""
    run = make_run(agent_db, run_threads, campaign)
    assert start(run) == "waiting"
    return run


def _scorings(celery_calls: CeleryRecorder) -> list[str]:
    return [call.args[0] for call in celery_calls.for_task(SCORING)]


def _source(db: Session, person_id: uuid.UUID) -> Resume:
    person = db.get(Person, person_id)
    assert person is not None and person.latest_resume_id is not None
    source = db.get(Resume, person.latest_resume_id)
    assert source is not None
    return source


def _applications(db: Session, campaign_id: uuid.UUID) -> list[Application]:
    db.expire_all()
    return list(db.scalars(select(Application).where(Application.campaign_id == campaign_id)))


def _copies(db: Session, campaign_id: uuid.UUID) -> list[Resume]:
    db.expire_all()
    return list(db.scalars(select(Resume).where(Resume.campaign_id == campaign_id)))


def _context(run: AgentRun) -> rediscovery.RunContext:
    def session() -> Session:
        db = tasks.SyncSession()
        bind(db, AGENCY)
        return db

    return rediscovery.RunContext(agency_id=AGENCY, run_id=run.id, session=session)


@contextmanager
def _crash_once(monkeypatch: pytest.MonkeyPatch, target: Any, name: str) -> Iterator[None]:
    """``target.name`` raises :class:`Crash` on its first call, then works as before."""
    original = getattr(target, name)
    calls = {"n": 0}

    def crashing(*args: Any, **kwargs: Any) -> Any:
        calls["n"] += 1
        if calls["n"] == 1:
            raise Crash
        return original(*args, **kwargs)

    monkeypatch.setattr(target, name, crashing)
    yield
    monkeypatch.setattr(target, name, original)


def _stage_events(db: Session) -> list[ApplicationEvent]:
    db.expire_all()
    return list(
        db.scalars(
            select(ApplicationEvent)
            .where(ApplicationEvent.kind == "stage_changed")
            .order_by(ApplicationEvent.id)
        )
    )


# ── Applying an approval ──────────────────────────────────────
def test_an_approval_adds_the_person_to_the_sourced_stage_on_a_copy_of_their_resume(
    agent_db: Session,
    waiting: AgentRun,
    campaign: uuid.UUID,
    pool: dict[str, uuid.UUID],
    fake_storage: InMemoryStorage,
    celery_calls: CeleryRecorder,
    run_events: Callable[[], list[dict[str, Any]]],
) -> None:
    ana, bo = pool["ana"], pool["bo"]
    source = _source(agent_db, ana)
    decide(agent_db, waiting, ana, "approve")
    decide(agent_db, waiting, bo, "skip")
    run_events()  # only what applying publishes from here

    assert resume(waiting) == "completed"

    assert statuses(agent_db, waiting) == {ana: "applied", bo: "skipped"}
    (application,) = _applications(agent_db, campaign)
    (copy,) = _copies(agent_db, campaign)
    # The application: Sourced, created by this run, on the copy, not scored yet.
    assert (application.person_id, application.resume_id) == (ana, copy.id)
    assert application.pipeline_stage == "sourced"
    assert application.stage_changed_at is not None
    assert application.sourced_by_run_id == waiting.id
    assert application.resume_uploaded_at == source.uploaded_at
    assert (application.score, application.category) == (None, None)
    # The stage change is the approving person's, recorded (spec EPIC-07 §9.1).
    approver = agent_db.scalar(
        select(AgentDecision.decided_by_user_id).where(AgentDecision.decision == "approve")
    )
    assert [
        (e.application_id, e.kind, e.actor_user_id, e.from_value, e.to_value, e.ai_category)
        for e in _stage_events(agent_db)
    ] == [(application.id, "stage_changed", approver, None, "sourced", None)]
    # The copy: the campaign's own resume, with the source's text, extraction and Person.
    assert copy.id == rediscovery.copied_resume_id(suggestions(agent_db, waiting)[0].id)
    assert (copy.origin, copy.source_resume_id, copy.status) == (
        "talent_pool",
        source.id,
        "pending",
    )
    assert (copy.raw_text, copy.extracted, copy.person_id) == (
        source.raw_text,
        source.extracted,
        ana,
    )
    assert (copy.uploaded_at, copy.original_filename, copy.file_hash) == (
        source.uploaded_at,
        source.original_filename,
        source.file_hash,
    )
    # And the source's integrity check (E7-04), so it is not checked again before scoring.
    checks = {r.resume_id: r for r in agent_db.scalars(select(ResumeIntegrity))}
    assert (checks[copy.id].checked, checks[copy.id].flags) == (
        checks[source.id].checked,
        checks[source.id].flags,
    )
    approval = agent_db.scalar(
        select(AgentDecision).where(AgentDecision.decision == "approve",
                                    AgentDecision.run_id == waiting.id)
    )  # fmt: skip
    assert approval is not None and copy.uploaded_by_user_id == approval.decided_by_user_id
    # Its own PDF under the campaign; the source's is untouched.
    assert copy.storage_path == ingestion_service.resume_storage_key(AGENCY, campaign, copy.id)
    assert fake_storage.objects[copy.storage_path].body == pdf_of(source.id)
    assert fake_storage.objects[source.storage_path].body == pdf_of(source.id)
    # Resolved to Ana without touching her profile: the copy never becomes its source.
    link = agent_db.get(PersonResume, copy.id)
    assert link is not None and (link.person_id, link.matched_existing) == (ana, True)
    assert _source(agent_db, ana).id == source.id
    # Scored like an upload, once; the suggestion knows its application.
    assert _scorings(celery_calls) == [str(copy.id)]
    assert copy.celery_task_id == celery_calls.for_task(SCORING)[0].id
    (applied,) = [s for s in suggestions(agent_db, waiting) if s.person_id == ana]
    assert applied.application_id == application.id and applied.applied_at is not None
    # Progress: counts only, with no names or ids of people.
    events = run_events()
    assert any(e["status"] == "applying" for e in events)
    assert all(set(e) <= {"event", "run_id", "status", "step", "round", "checked", "of",
                          "suggestions"} for e in events)  # fmt: skip


def test_the_copy_is_scored_against_the_campaign_and_keeps_its_sourced_stage(
    agent_db: Session,
    waiting: AgentRun,
    campaign: uuid.UUID,
    pool: dict[str, uuid.UUID],
    celery_calls: CeleryRecorder,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The queued scoring is the upload pipeline's own task: extraction and resolution are
    skipped (both stored), the score is the campaign's, and the recruiter's stage stays."""
    from app.modules.ai.fake import FakeAIService

    ana = pool["ana"]
    source = _source(agent_db, ana)
    decide(agent_db, waiting, ana, "approve")
    assert resume(waiting) == "waiting"
    monkeypatch.setattr(ingestion_tasks, "SyncSession", tasks.SyncSession)  # the test connection
    fake = FakeAIService()

    def no_extraction(text: str) -> Any:
        raise AssertionError("a copy's extraction is stored: it is never extracted again")

    monkeypatch.setattr(fake, "extract_profile", no_extraction)
    monkeypatch.setattr(ingestion_tasks, "get_ai_service", lambda: fake)

    (call,) = celery_calls.for_task(SCORING)
    ingestion_tasks.process_candidate_ai.apply(args=call.args, kwargs=call.kwargs).get()

    (application,) = _applications(agent_db, campaign)
    (copy,) = _copies(agent_db, campaign)
    assert application.pipeline_stage == "sourced"
    assert application.score is not None and application.category is not None
    assert (copy.status, copy.processing_step) == ("done", None)
    assert _source(agent_db, ana).id == source.id  # her profile still comes from the source


def test_an_approval_decided_again_as_a_skip_before_it_is_applied_adds_no_one(
    agent_db: Session,
    waiting: AgentRun,
    campaign: uuid.UUID,
    pool: dict[str, uuid.UUID],
    celery_calls: CeleryRecorder,
) -> None:
    decide(agent_db, waiting, pool["ana"], "approve")
    decide(agent_db, waiting, pool["ana"], "skip")
    assert resume(waiting) == "waiting"  # Bo is still pending

    assert statuses(agent_db, waiting)[pool["ana"]] == "skipped"
    assert _applications(agent_db, campaign) == [] and _copies(agent_db, campaign) == []
    assert _scorings(celery_calls) == []


def test_someone_already_in_the_campaign_is_not_added_twice(
    agent_db: Session,
    waiting: AgentRun,
    campaign: uuid.UUID,
    pool: dict[str, uuid.UUID],
    fake_storage: InMemoryStorage,
    celery_calls: CeleryRecorder,
) -> None:
    apply_to(agent_db, campaign, pool["ana"])  # uploaded while the run waited
    stored = set(fake_storage.objects)
    decide(agent_db, waiting, pool["ana"], "approve")

    assert resume(waiting) == "waiting"

    assert statuses(agent_db, waiting)[pool["ana"]] == "already_in_campaign"
    (application,) = _applications(agent_db, campaign)
    assert application.pipeline_stage is None  # the upload's, untouched
    assert _copies(agent_db, campaign) == [] and set(fake_storage.objects) == stored
    assert _scorings(celery_calls) == []


def test_someone_uploaded_between_the_check_and_the_insert_is_not_added_twice(
    agent_db: Session,
    waiting: AgentRun,
    campaign: uuid.UUID,
    pool: dict[str, uuid.UUID],
    fake_storage: InMemoryStorage,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``UNIQUE(campaign_id, person_id)`` is the last guard: the copy is rolled back and its
    PDF deleted."""
    stored = set(fake_storage.objects)
    apply_to(agent_db, campaign, pool["ana"])
    monkeypatch.setattr(rediscovery.hiring, "campaign_person_ids", lambda db, campaign_id: set())
    decide(agent_db, waiting, pool["ana"], "approve")

    assert resume(waiting) == "waiting"

    assert statuses(agent_db, waiting)[pool["ana"]] == "already_in_campaign"
    assert [a.pipeline_stage for a in _applications(agent_db, campaign)] == [None]
    assert _copies(agent_db, campaign) == [] and set(fake_storage.objects) == stored


def test_a_person_with_no_resume_left_fails_alone(
    agent_db: Session,
    waiting: AgentRun,
    campaign: uuid.UUID,
    pool: dict[str, uuid.UUID],
) -> None:
    ana, bo = pool["ana"], pool["bo"]
    agent_db.execute(delete(Resume).where(Resume.person_id == ana))  # her campaign was deleted
    agent_db.commit()
    decide(agent_db, waiting, ana, "approve")
    decide(agent_db, waiting, bo, "approve")

    assert resume(waiting) == "completed"

    assert statuses(agent_db, waiting) == {ana: "failed", bo: "applied"}
    assert [a.person_id for a in _applications(agent_db, campaign)] == [bo]


def test_a_resume_whose_pdf_is_not_stored_fails_alone(
    agent_db: Session,
    waiting: AgentRun,
    campaign: uuid.UUID,
    pool: dict[str, uuid.UUID],
    fake_storage: InMemoryStorage,
) -> None:
    ana, bo = pool["ana"], pool["bo"]
    del fake_storage.objects[_source(agent_db, ana).storage_path]
    decide(agent_db, waiting, ana, "approve")
    decide(agent_db, waiting, bo, "approve")

    assert resume(waiting) == "completed"

    assert statuses(agent_db, waiting) == {ana: "failed", bo: "applied"}
    assert [c.person_id for c in _copies(agent_db, campaign)] == [bo]


def test_a_storage_outage_is_tried_three_times_then_fails_only_that_person(
    agent_db: Session,
    waiting: AgentRun,
    campaign: uuid.UUID,
    pool: dict[str, uuid.UUID],
    fake_storage: InMemoryStorage,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ana, bo = pool["ana"], pool["bo"]
    ana_pdf = _source(agent_db, ana).storage_path
    copy = fake_storage.copy_file

    def flaky(source_key: str, object_key: str) -> str:
        if source_key == ana_pdf:
            raise ConnectionError("storage is down")
        return copy(source_key, object_key)

    monkeypatch.setattr(rediscovery.ingestion.storage, "copy_file", flaky)
    decide(agent_db, waiting, ana, "approve")
    decide(agent_db, waiting, bo, "approve")

    assert resume(waiting) == "completed"

    assert statuses(agent_db, waiting) == {ana: "failed", bo: "applied"}
    applies = [(s.attempt, s.status) for s in _apply_steps(agent_db, waiting)]
    assert applies[-3:] == [(1, "retry"), (2, "retry"), (3, "ok")]


def _apply_steps(db: Session, run: AgentRun) -> list[Any]:
    from tests.agents.runs import step_rows

    return [s for s in step_rows(db, run) if s.node == "apply"]


# ── Idempotency (spec §7.6) ───────────────────────────────────
def test_a_crash_after_the_copy_is_repaired_by_running_again(
    agent_db: Session,
    waiting: AgentRun,
    campaign: uuid.UUID,
    pool: dict[str, uuid.UUID],
    fake_storage: InMemoryStorage,
    celery_calls: CeleryRecorder,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    decide(agent_db, waiting, pool["ana"], "approve")
    with _crash_once(monkeypatch, rediscovery.ingestion, "copy_resume_to_campaign"):
        with pytest.raises(Crash):
            rediscovery.resume(_context(waiting))
        # The PDF was copied, nothing was written; the run is left applying.
        assert _copies(agent_db, campaign) == [] and _applications(agent_db, campaign) == []
        assert reload(agent_db, waiting).status == "applying"

        assert resume(waiting) == "waiting"  # the redelivered task continues from its checkpoint

    (copy,) = _copies(agent_db, campaign)
    (application,) = _applications(agent_db, campaign)
    assert application.resume_id == copy.id and copy.storage_path in fake_storage.objects
    assert statuses(agent_db, waiting)[pool["ana"]] == "applied"
    assert _scorings(celery_calls) == [str(copy.id)]


def test_a_crash_after_the_commit_and_before_the_enqueue_still_scores_it_once(
    agent_db: Session,
    waiting: AgentRun,
    campaign: uuid.UUID,
    pool: dict[str, uuid.UUID],
    celery_calls: CeleryRecorder,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    decide(agent_db, waiting, pool["ana"], "approve")
    with _crash_once(monkeypatch, rediscovery.ingestion, "queue_copied_resume_scoring"):
        with pytest.raises(Crash):
            rediscovery.resume(_context(waiting))
        assert statuses(agent_db, waiting)[pool["ana"]] == "applied"  # committed
        assert _scorings(celery_calls) == []  # but never queued

        assert resume(waiting) == "waiting"

    (copy,) = _copies(agent_db, campaign)
    assert len(_applications(agent_db, campaign)) == 1
    assert _scorings(celery_calls) == [str(copy.id)]


def test_the_same_decisions_applied_twice_change_nothing(
    agent_db: Session,
    waiting: AgentRun,
    campaign: uuid.UUID,
    pool: dict[str, uuid.UUID],
    fake_storage: InMemoryStorage,
    celery_calls: CeleryRecorder,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A crash after the whole batch, before its step is saved: the redelivered task applies the
    same decisions again, and finds everything done."""
    ana, bo = pool["ana"], pool["bo"]
    decide(agent_db, waiting, ana, "approve")
    decide(agent_db, waiting, bo, "approve")
    original = rediscovery._write_step

    def crash_on_apply(db: Session, ctx: Any, node: str, *args: Any, **kwargs: Any) -> Any:
        if node == "apply":
            monkeypatch.setattr(rediscovery, "_write_step", original)
            raise Crash
        return original(db, ctx, node, *args, **kwargs)

    monkeypatch.setattr(rediscovery, "_write_step", crash_on_apply)
    with pytest.raises(Crash):
        rediscovery.resume(_context(waiting))
    assert statuses(agent_db, waiting) == {ana: "applied", bo: "applied"}
    before = (
        sorted((a.id, a.resume_id) for a in _applications(agent_db, campaign)),
        sorted(c.id for c in _copies(agent_db, campaign)),
        dict(fake_storage.objects),
        _scorings(celery_calls),
    )

    assert resume(waiting) == "completed"

    after = (
        sorted((a.id, a.resume_id) for a in _applications(agent_db, campaign)),
        sorted(c.id for c in _copies(agent_db, campaign)),
        dict(fake_storage.objects),
        _scorings(celery_calls),
    )
    assert after == before and len(before[0]) == 2 and len(before[3]) == 2
    assert [s for s in steps(agent_db, waiting) if s[0] == "apply"] == [("apply", "ok")]
    assert len(_stage_events(agent_db)) == 2  # one per application, not one per attempt


def test_two_decision_batches_racing_are_both_applied_in_order(
    agent_db: Session,
    waiting: AgentRun,
    campaign: uuid.UUID,
    pool: dict[str, uuid.UUID],
    celery_calls: CeleryRecorder,
) -> None:
    """Two people decide at once: the second batch's task finds the run held (the first is
    applying) and comes back in 5 s; whichever task runs applies every decision made so far."""
    ana, bo = pool["ana"], pool["bo"]
    decide(agent_db, waiting, ana, "approve")
    holder = checkpointer.connect(AGENCY)  # the first batch's task, mid-apply
    try:
        holder.execute("SELECT pg_advisory_lock(hashtextextended(%s, 0))", (waiting.thread_id,))
        decide(agent_db, waiting, bo, "approve")
        assert resume(waiting) == "busy"
    finally:
        holder.close()
    (again,) = celery_calls.for_task(tasks.RESUME_TASK)
    assert again.options["countdown"] == tasks.BUSY_RETRY_SECONDS

    assert resume(waiting) == "completed"

    assert statuses(agent_db, waiting) == {ana: "applied", bo: "applied"}
    applied = sorted(suggestions(agent_db, waiting), key=lambda s: s.applied_at or UTC_MAX)
    assert [s.person_id for s in applied] == [ana, bo]  # in the decisions' order
    assert len(_applications(agent_db, campaign)) == 2
    assert resume(waiting) == "nothing"  # the first batch's own task, late: nothing left


def test_a_failed_attempt_in_one_batch_is_retried_without_applying_anyone_twice(
    agent_db: Session,
    waiting: AgentRun,
    campaign: uuid.UUID,
    pool: dict[str, uuid.UUID],
    celery_calls: CeleryRecorder,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A dropped connection after Ana is applied: the node's retry applies Bo and finds Ana
    done."""
    ana, bo = pool["ana"], pool["bo"]
    decide(agent_db, waiting, ana, "approve")
    decide(agent_db, waiting, bo, "approve")
    original = rediscovery.ingestion.sourcing_resume
    calls = {"n": 0}

    def dropped_once(db: Session, person_id: uuid.UUID) -> Any:
        calls["n"] += 1
        if calls["n"] == 2:  # Bo's, after Ana was applied
            raise OperationalError("SELECT 1", {}, Exception("server closed the connection"))
        return original(db, person_id)

    monkeypatch.setattr(rediscovery.ingestion, "sourcing_resume", dropped_once)

    assert resume(waiting) == "completed"

    assert statuses(agent_db, waiting) == {ana: "applied", bo: "applied"}
    assert len(_applications(agent_db, campaign)) == 2
    assert len(_scorings(celery_calls)) == 2


# ── Expiry (spec §7.7) ────────────────────────────────────────
def _due(db: Session, run: AgentRun) -> None:
    fresh = reload(db, run)
    fresh.expires_at = datetime.now(UTC) - timedelta(minutes=1)
    db.commit()


def test_a_run_waiting_past_its_deadline_expires(
    agent_db: Session, waiting: AgentRun, campaign: uuid.UUID, pool: dict[str, uuid.UUID]
) -> None:
    decide(agent_db, waiting, pool["ana"], "approve")
    assert resume(waiting) == "waiting"  # Ana added, Bo still pending
    _due(agent_db, waiting)

    report = tasks.expire_runs.apply().get()

    assert report == {"default": 1}
    expired = reload(agent_db, waiting)
    assert (expired.status, expired.expires_at, expired.step) == ("expired", None, None)
    assert expired.finished_at is not None
    assert statuses(agent_db, waiting) == {pool["ana"]: "applied", pool["bo"]: "cancelled"}
    assert [a.pipeline_stage for a in _applications(agent_db, campaign)] == ["sourced"]
    assert checkpoints(waiting) == 0


def test_a_run_not_due_or_with_approvals_to_apply_does_not_expire(
    agent_db: Session, waiting: AgentRun, pool: dict[str, uuid.UUID]
) -> None:
    assert tasks.expire_runs.apply().get() == {}  # 14 days away
    assert reload(agent_db, waiting).status == "awaiting_approval"

    decide(agent_db, waiting, pool["ana"], "approve")  # its resume task is queued
    _due(agent_db, waiting)
    assert tasks.expire_runs.apply().get() == {"default": 0}
    assert reload(agent_db, waiting).status == "awaiting_approval"

    assert resume(waiting) == "waiting"  # Ana applied; the deadline is renewed
    assert reload(agent_db, waiting).expires_at > datetime.now(UTC)  # type: ignore[operator]
