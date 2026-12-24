"""Fixtures of the agents' tests (E8-01).

The checkpointer writes through its own psycopg connection in autocommit, outside the test's
rolled-back SQLAlchemy transaction, so these tests commit real rows. Each test uses fresh agency
ids (the checkpoint tables have no foreign key to ``agencies``) and :func:`threads` deletes the
threads it was given afterwards.

``app`` is imported inside the fixtures, never at the top: pytest may load this file before the
session hooks have set the database settings (``tests/conftest.py``).
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Iterator

import pytest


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
