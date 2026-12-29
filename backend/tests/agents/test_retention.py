"""The agents' retention sweeps (E8-08, spec §10.5): ``agents.delete_unneeded_threads`` and
``agents.purge_old_runs``.

The runs and checkpoint rows are arranged in ``agent_db``'s rolled-back transaction, on the
connection the tasks' sessions use, so the sweeps see them and nothing persists. Another agency's
rows show that each agency's sweep stays in it (row-level security, sessions bound per agency).
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app.modules.agents import checkpointer, tasks
from app.modules.agents.models import AgentDecision, AgentRun, AgentStep, AgentSuggestion
from app.modules.hiring.models import Campaign
from app.platform.config import settings
from app.platform.tenancy import bind
from tests.default_agency import DEFAULT_AGENCY_ID, DEFAULT_CLIENT_ID

NOW = datetime.now(UTC)
DAY = timedelta(days=1)


def _campaign(db: Session) -> uuid.UUID:
    campaign = Campaign(id=uuid.uuid4(), agency_id=DEFAULT_AGENCY_ID, client_id=DEFAULT_CLIENT_ID,
                        title="Retention", role="Engineer", status="active")  # fmt: skip
    db.add(campaign)
    db.flush()
    return campaign.id


def _run(
    db: Session, campaign_id: uuid.UUID, status: str, *, ended: datetime | None = None
) -> AgentRun:
    """A run of the default agency in ``status``, ended at ``ended``, with a checkpoint."""
    run_id = uuid.uuid4()
    run = AgentRun(
        id=run_id, agency_id=DEFAULT_AGENCY_ID, campaign_id=campaign_id, kind="rediscovery",
        status=status, thread_id=checkpointer.thread_id(DEFAULT_AGENCY_ID, run_id),
        started_by_user_id=uuid.uuid4(), finished_at=ended,
        created_at=(ended or NOW) - timedelta(minutes=5),
    )  # fmt: skip
    db.add(run)
    db.flush()
    _checkpoint(db, run.thread_id)
    return run


def _checkpoint(db: Session, thread: str) -> None:
    """A checkpoint row and a pending write of ``thread`` (as the saver writes, under RLS)."""
    db.execute(
        text(
            "INSERT INTO checkpoints (thread_id, checkpoint_id, checkpoint) "
            "VALUES (:thread, '1', '{}')"
        ),
        {"thread": thread},
    )
    db.execute(
        text(
            "INSERT INTO checkpoint_writes "
            "(thread_id, checkpoint_id, task_id, idx, channel, type, blob) "
            "VALUES (:thread, '1', 't', 0, 'c', 'empty', '')"
        ),
        {"thread": thread},
    )


def _threads(db: Session) -> set[str]:
    rows = db.execute(
        text("SELECT thread_id FROM checkpoints UNION SELECT thread_id FROM checkpoint_writes")
    )
    return set(rows.scalars())


def _other_agency_thread(db: Session, other: uuid.UUID) -> str:
    """A thread of another agency with no run (its sweep's business, never this one's)."""
    thread = checkpointer.thread_id(other, uuid.uuid4())
    with _session_of(other) as theirs:
        _checkpoint(theirs, thread)
        theirs.commit()
    return thread


def _session_of(agency_id: uuid.UUID) -> Session:
    """Another session on the test's connection (``tasks.SyncSession``), bound to ``agency_id``:
    a session stays bound to one agency."""
    session = tasks.SyncSession()
    bind(session, agency_id)
    return session


@pytest.fixture
def other_agency_row(agent_db: Session) -> uuid.UUID:
    """A second agency the sweeps go through."""
    from app.modules.identity.models import Agency

    agency = Agency(id=uuid.uuid4(), name="Retention Two", slug=f"r2-{uuid.uuid4().hex[:8]}")
    agent_db.add(agency)
    agent_db.flush()
    return agency.id


def _report(task: Any) -> dict[str, int]:
    result: dict[str, int] = task.apply().get()
    return result


def test_threads_no_run_needs_are_deleted(agent_db: Session) -> None:
    campaign = _campaign(agent_db)
    waiting = _run(agent_db, campaign, "awaiting_approval")
    running = _run(agent_db, _campaign(agent_db), "running")
    failed_recently = _run(agent_db, _campaign(agent_db), "failed", ended=NOW - 2 * DAY)
    failed_long_ago = _run(agent_db, _campaign(agent_db), "failed", ended=NOW - 8 * DAY)
    left_behind = _run(agent_db, _campaign(agent_db), "completed", ended=NOW - DAY)
    orphan = checkpointer.thread_id(DEFAULT_AGENCY_ID, uuid.uuid4())  # its run deleted
    _checkpoint(agent_db, orphan)
    agent_db.commit()
    before = _threads(agent_db)

    report = _report(tasks.delete_unneeded_threads)

    after = _threads(agent_db)
    assert {waiting.thread_id, running.thread_id, failed_recently.thread_id} <= after
    gone = {failed_long_ago.thread_id, left_behind.thread_id, orphan}
    assert not gone & after
    assert report["default"] == len(before - after) >= 3
    # The runs themselves stay: only their checkpoints go.
    assert agent_db.scalar(select(func.count()).where(AgentRun.id == left_behind.id)) == 1


def test_the_failed_threads_days_are_a_setting(
    agent_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    failed = _run(agent_db, _campaign(agent_db), "failed", ended=NOW - 2 * DAY)
    agent_db.commit()
    monkeypatch.setattr(settings, "AGENT_FAILED_THREAD_DAYS", 1)

    _report(tasks.delete_unneeded_threads)

    assert failed.thread_id not in _threads(agent_db)


def test_each_agencys_sweep_stays_in_it(agent_db: Session, other_agency_row: uuid.UUID) -> None:
    mine = checkpointer.thread_id(DEFAULT_AGENCY_ID, uuid.uuid4())
    _checkpoint(agent_db, mine)
    theirs = _other_agency_thread(agent_db, other_agency_row)
    agent_db.commit()

    report = _report(tasks.delete_unneeded_threads)

    assert report["default"] >= 1
    assert sum(report.values()) >= 2  # the other agency's own sweep deleted its thread
    with _session_of(other_agency_row) as other:
        assert theirs not in _threads(other)
    assert mine not in _threads(agent_db)


def _records(db: Session, run: AgentRun) -> tuple[int, ...]:
    """How many rows of the run, its suggestions, decisions and steps there are."""
    columns = (AgentRun.id, AgentSuggestion.run_id, AgentDecision.run_id, AgentStep.run_id)
    return tuple(db.scalar(select(func.count()).where(c == run.id)) or 0 for c in columns)


def _with_records(db: Session, run: AgentRun) -> AgentRun:
    """A suggestion, its decision and a step for ``run``."""
    suggestion = AgentSuggestion(agency_id=DEFAULT_AGENCY_ID, run_id=run.id,
                                 person_id=uuid.uuid4(), rank=1, status="applied", verdicts=[],
                                 met_count=0, must_have_count=0)  # fmt: skip
    db.add(suggestion)
    db.flush()
    db.add(
        AgentDecision(agency_id=DEFAULT_AGENCY_ID, run_id=run.id, suggestion_id=suggestion.id,
                      decision="approve", decided_by_user_id=uuid.uuid4())
    )  # fmt: skip
    db.add(AgentStep(agency_id=DEFAULT_AGENCY_ID, run_id=run.id, seq=1, node="understand",
                     attempt=1, status="ok", started_at=NOW))  # fmt: skip
    db.flush()
    return run


def test_runs_that_ended_past_the_retention_period_are_purged_with_their_records(
    agent_db: Session,
) -> None:
    retention = settings.AGENT_RETENTION_DAYS * DAY
    old = _with_records(agent_db, _run(agent_db, _campaign(agent_db), "completed",
                                       ended=NOW - retention - DAY))  # fmt: skip
    recent = _with_records(agent_db, _run(agent_db, _campaign(agent_db), "completed",
                                          ended=NOW - retention + DAY))  # fmt: skip
    old_failed = _run(agent_db, _campaign(agent_db), "failed", ended=NOW - retention - DAY)
    waiting = _run(agent_db, _campaign(agent_db), "awaiting_approval")
    agent_db.commit()

    report = _report(tasks.purge_old_runs)

    assert report == {"default": 2}
    assert _records(agent_db, old) == (0, 0, 0, 0)
    assert _records(agent_db, old_failed)[0] == 0
    assert _records(agent_db, recent) == (1, 1, 1, 1)
    assert _records(agent_db, waiting)[0] == 1
    assert not {old.thread_id, old_failed.thread_id} & _threads(agent_db)


def test_the_retention_period_is_at_least_six_months() -> None:
    from pydantic import ValidationError

    from app.platform.config import Settings

    with pytest.raises(ValidationError):
        Settings(AGENT_RETENTION_DAYS=182)
    assert Settings(AGENT_RETENTION_DAYS=183).AGENT_RETENTION_DAYS == 183
    assert Settings().AGENT_RETENTION_DAYS == 365
