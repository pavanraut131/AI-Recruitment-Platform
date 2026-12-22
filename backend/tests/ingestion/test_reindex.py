"""``python -m app.modules.ingestion.reindex`` (E6-03, spec EPIC-06-08 §6.7): who it queues, with
which agency, at what pace, and what it refuses.

The command runs as the owner role in production; here its session is the test's (bound to the
default agency, under row-level security), which shows the same People of that agency.
"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import text, update
from sqlalchemy.orm import Session

from app.modules.ai.fake import FakeAIService
from app.modules.identity.models import Agency
from app.modules.ingestion import reindex
from app.platform.config import settings
from tests.default_agency import DEFAULT_AGENCY_ID
from tests.ingestion.test_indexing import _flag, _index, _person


class Recorder:
    def __init__(self) -> None:
        self.queued: list[tuple[uuid.UUID, uuid.UUID]] = []
        self.slept: list[float] = []

    def enqueue(self, person_id: uuid.UUID, agency_id: uuid.UUID) -> None:
        self.queued.append((person_id, agency_id))

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)


def _run(db: Session, *argv: str) -> tuple[int, Recorder]:
    recorder = Recorder()
    code = reindex.main(
        list(argv),
        session_factory=lambda: _same(db),
        enqueue=recorder.enqueue,
        sleep=recorder.sleep,
    )
    return code, recorder


class _same:
    """The test's session as a context manager the command can close (it is not closed)."""

    def __init__(self, db: Session) -> None:
        self.db = db

    def __enter__(self) -> Session:
        return self.db

    def __exit__(self, *_: object) -> None:
        return None


def test_queues_every_person_with_a_profile_with_its_agency(
    sync_db: Session, fake_ai: FakeAIService, capsys: pytest.CaptureFixture[str]
) -> None:
    _flag(sync_db, "semantic_search")
    people = sorted((_person(sync_db).id for _ in range(3)), key=str)
    _person(sync_db, work=[], skills=[], education=[])  # nothing to index

    code, run = _run(sync_db, "--rate", "120")
    assert code == 0
    assert run.queued == [(p, DEFAULT_AGENCY_ID) for p in people]
    out = capsys.readouterr().out
    assert (
        f"reindex: 3 People to index with fake-hash@{settings.EMBEDDING_DIMENSIONS} (default: 3)"
        in out
    )
    assert "reindex: queued 3 index_person tasks in" in out


def test_only_missing_and_model_filters(sync_db: Session, fake_ai: FakeAIService) -> None:
    _flag(sync_db, "semantic_search")
    fresh, indexed, old = (_person(sync_db) for _ in range(3))
    _index(sync_db, indexed)
    _index(sync_db, old)
    sync_db.execute(
        text("UPDATE profile_chunks SET embedding_model = 'old@768' WHERE person_id = :p"),
        {"p": old.id},
    )
    sync_db.commit()

    _, run = _run(sync_db, "--only-missing")
    assert {p for p, _ in run.queued} == {fresh.id, old.id}
    _, run = _run(sync_db, "--model", "old@768")
    assert [p for p, _ in run.queued] == [old.id]
    _, run = _run(sync_db, "--dry-run")
    assert run.queued == []


def test_paced_at_the_rate() -> None:
    now = [0.0]
    slept: list[float] = []

    def sleep(seconds: float) -> None:
        slept.append(round(seconds, 3))
        now[0] += seconds

    queued: list[uuid.UUID] = []
    people = [(uuid.uuid4(), DEFAULT_AGENCY_ID) for _ in range(4)]
    elapsed = reindex.enqueue_paced(
        people, rate=30, enqueue=lambda p, _: queued.append(p), clock=lambda: now[0], sleep=sleep
    )
    assert queued == [p for p, _ in people]
    assert slept == [2.0, 2.0, 2.0]  # 30 a minute: one every two seconds
    assert elapsed == 6.0


def test_refusals(
    sync_db: Session,
    fake_ai: FakeAIService,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _person(sync_db)
    code, run = _run(sync_db, "--agency", "default")
    assert (code, run.queued) == (1, [])
    assert "'default' does not have semantic_search on: turn it on first" in capsys.readouterr().err

    assert _run(sync_db, "--agency", "nope")[0] == 1
    assert "no agency with the slug 'nope'" in capsys.readouterr().err

    _flag(sync_db, "semantic_search")
    monkeypatch.setattr(settings, "EMBEDDING_DIMENSIONS", 1536)
    assert _run(sync_db)[0] == 1
    assert "EMBEDDING_DIMENSIONS is 1536 but profile_chunks.embedding holds 768" in (
        capsys.readouterr().err
    )
    monkeypatch.setattr(settings, "EMBEDDING_DIMENSIONS", 768)
    assert _run(sync_db, "--rate", "0")[0] == 2


def test_agencies_without_the_flag_are_left_out(
    sync_db: Session, fake_ai: FakeAIService, capsys: pytest.CaptureFixture[str]
) -> None:
    _person(sync_db)
    sync_db.execute(update(Agency).values(features=[]))
    sync_db.commit()
    code, run = _run(sync_db)
    assert (code, run.queued) == (0, [])
    assert "no agency has semantic_search on" in capsys.readouterr().out
