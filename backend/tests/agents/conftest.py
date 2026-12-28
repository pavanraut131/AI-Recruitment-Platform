"""Fixtures of the agents' tests (E8-01, E8-02, E8-04).

The checkpointer writes through its own psycopg connection in autocommit, outside the test's
rolled-back SQLAlchemy transaction, so these tests commit real rows. Each test uses fresh agency
ids (the checkpoint tables have no foreign key to ``agencies``) and :func:`threads` deletes the
threads it was given afterwards.

``app`` is imported inside the fixtures, never at the top: pytest may load this file before the
session hooks have set the database settings (``tests/conftest.py``).
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Callable, Iterator
from typing import TYPE_CHECKING, Any

import pytest

from tests.fakes import FakeRedis

if TYPE_CHECKING:
    from sqlalchemy.orm import Session


@pytest.fixture
def agency() -> uuid.UUID:
    return uuid.uuid4()


@pytest.fixture
def other_agency() -> uuid.UUID:
    return uuid.uuid4()


@pytest.fixture
def threads() -> Iterator[Callable[[uuid.UUID], uuid.UUID]]:
    """``new_run(agency_id)``: a new run id whose thread is deleted after the test."""
    from app.modules.agents import toy

    made: list[tuple[uuid.UUID, uuid.UUID]] = []

    def new_run(agency_id: uuid.UUID) -> uuid.UUID:
        run_id = uuid.uuid4()
        made.append((agency_id, run_id))
        return run_id

    yield new_run
    for agency_id, run_id in made:
        toy.delete(agency_id, run_id)


@pytest.fixture
def steps(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The toy graph's steps, in the order they ran (``toy.record_step`` replaced)."""
    from app.modules.agents import toy

    ran: list[str] = []
    monkeypatch.setattr(toy, "record_step", ran.append)
    return ran


# ── E8-02: the agent runs' tasks ──────────────────────────────
@pytest.fixture
def agent_db(monkeypatch: pytest.MonkeyPatch) -> Iterator[Session]:
    """The agent tasks' sessions (``tasks.SyncSession``) on one connection inside an outer
    transaction that is rolled back after the test, like ``tests/ingestion``'s ``sync_db``: the
    tasks' commits never persist. Yields a session bound to the default agency on the same
    connection, to arrange runs and read results. (The checkpointer still writes through its own
    connection: :func:`run_threads` deletes those threads afterwards.)"""
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from sqlalchemy.pool import NullPool

    from app.modules.agents import tasks
    from app.platform.config import settings
    from app.platform.tenancy import bind
    from tests.default_agency import DEFAULT_AGENCY_ID

    engine = create_engine(settings.SYNC_DATABASE_URL, poolclass=NullPool)
    with engine.connect() as conn:
        outer = conn.begin()
        factory = sessionmaker(
            bind=conn, join_transaction_mode="create_savepoint", expire_on_commit=False
        )
        monkeypatch.setattr(tasks, "SyncSession", factory)
        try:
            with factory() as session:
                bind(session, DEFAULT_AGENCY_ID)
                yield session
        finally:
            outer.rollback()
    engine.dispose()


@pytest.fixture
def run_threads() -> Iterator[list[tuple[uuid.UUID, uuid.UUID]]]:
    """``(agency_id, run_id)`` pairs whose checkpoint threads are deleted after the test."""
    from app.modules.agents import checkpointer

    made: list[tuple[uuid.UUID, uuid.UUID]] = []
    yield made
    for agency_id, run_id in made:
        with checkpointer.open_for(agency_id) as saver:
            saver.delete_thread(checkpointer.thread_id(agency_id, run_id))


@pytest.fixture
def run_events(fake_redis: FakeRedis) -> Callable[[], list[dict[str, Any]]]:
    """``received()``: the ``agent_run_update`` events published since the fixture started, in
    order (a pattern subscription on every campaign channel)."""
    import redis

    from app.platform.events import campaign_channel

    pubsub = redis.Redis.from_url("redis://fake").pubsub()
    pubsub.psubscribe(campaign_channel("*", "*"))
    received: list[dict[str, Any]] = []

    def drain() -> list[dict[str, Any]]:
        while (message := pubsub.get_message()) is not None:
            if message["type"] == "pmessage":
                data = json.loads(message["data"])
                if data.get("event") == "agent_run_update":
                    received.append(data)
        return received

    return drain


# ── E8-04: the rediscovery graph ──────────────────────────────
@pytest.fixture
def ai(monkeypatch: pytest.MonkeyPatch) -> Callable[..., Any]:
    """The run's AI service: the fake (rules), or ``ai(**script)`` for a fake with a script
    (``FakeAIService(script=...)``), returned to read its ``calls``. Also, for the tests'
    single connection (``agent_db``), one assessment at a time, and retries without waiting."""
    from app.modules.agents import rediscovery
    from app.modules.ai.fake import FakeAIService
    from app.platform.config import settings

    monkeypatch.setattr(settings, "AI_PROVIDER", "fake")
    monkeypatch.setattr(rediscovery, "CHECK_CONCURRENCY", 1)
    monkeypatch.setattr(rediscovery, "RETRY_INTERVAL", 0.0)
    current = {"service": FakeAIService()}
    monkeypatch.setattr(rediscovery, "get_ai_service", lambda: current["service"])

    def scripted(**script: Any) -> FakeAIService:
        current["service"] = FakeAIService(script=script)
        return current["service"]

    scripted()
    return scripted


@pytest.fixture
def campaign(agent_db: Session) -> uuid.UUID:
    """A campaign of the default agency asking for Go and PostgreSQL (``tests.agents.runs``)."""
    from tests.agents.runs import make_campaign

    return make_campaign(agent_db)


@pytest.fixture
def pool(agent_db: Session) -> dict[str, uuid.UUID]:
    """``tests.agents.runs.POOL`` indexed in the default agency: name → Person id."""
    from tests.agents.runs import index_pool

    return index_pool(agent_db)
