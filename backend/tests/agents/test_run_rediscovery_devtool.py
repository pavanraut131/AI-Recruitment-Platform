"""The owner's real-model run (``app.devtools.run_rediscovery``, E8-04), with the fake provider
on ``tests.agents.runs``'s pool: it makes a run, reports it and removes what it made."""

from __future__ import annotations

import datetime as dt
import uuid
from collections.abc import Callable
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.devtools import run_rediscovery
from app.modules.agents import rediscovery, tasks
from app.modules.agents.models import AgentRun
from app.modules.hiring.models import Campaign
from app.platform.tenancy import bind
from tests.agents.runs import AGENCY, Threads
from tests.talent.indexing import index_sync, profile


def _opener() -> Callable[[], Session]:
    def open_session() -> Session:
        session = tasks.SyncSession()
        bind(session, AGENCY)
        return session

    return open_session


def test_the_run_is_reported_and_removed(
    agent_db: Session, run_threads: Threads, ai: Callable[..., Any], pool: dict[str, uuid.UUID]
) -> None:
    index_sync(agent_db, AGENCY, profile("Di Kafka", ["Go", "Kafka"], "Ran Kafka streams in Go."))
    agent_db.commit()

    outcome = run_rediscovery.run(_opener(), AGENCY, max_candidates=3, today=dt.date(2026, 12, 28))

    assert outcome.ok, outcome.report
    report = outcome.report
    assert report.startswith("# Rediscovery run on the golden set, 2026-12-28")
    assert "| outcome | waiting (status `awaiting_approval`) |" in report
    assert "| candidates checked | 3 |" in report
    assert "### 1. Di Kafka" in report and "(in its chunk)" in report
    assert "NOT FOUND" not in report
    assert "## Outreach template" in report
    assert rediscovery.SHORTLIST == 15  # put back
    agent_db.expire_all()
    assert agent_db.scalars(select(AgentRun)).all() == []
    assert (
        agent_db.scalars(
            select(Campaign).where(Campaign.title == run_rediscovery.CAMPAIGN_TITLE)
        ).all()
        == []
    )


def test_an_agency_without_people_is_refused(agent_db: Session, ai: Callable[..., Any]) -> None:
    with pytest.raises(run_rediscovery.RunRefused, match="no People"):
        run_rediscovery.run(_opener(), AGENCY)


def test_people_indexed_with_another_model_are_refused(
    agent_db: Session,
    ai: Callable[..., Any],
    pool: dict[str, uuid.UUID],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.modules.ai.fake import FakeAIService

    monkeypatch.setattr(FakeAIService, "embedding_model", property(lambda self: "other@768"))
    with pytest.raises(run_rediscovery.RunRefused, match="not indexed with other@768"):
        run_rediscovery.run(_opener(), AGENCY)
