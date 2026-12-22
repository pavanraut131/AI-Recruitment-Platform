"""Indexing People for talent search (E6-03, spec EPIC-06-08 §6.7), with ``AI_PROVIDER=fake``.

- The pipeline queues ``ingestion.index_person`` after ``process_candidate_ai`` commits, and only
  for an agency with ``semantic_search`` on.
- ``index_person`` stores the Person's chunks, counts the tokens in ``ai_usage_daily``, and a
  second run makes **no** embedding call (the fake's usage counter: ``ai.metered``). A changed
  entry re-embeds only that chunk. Quota errors retry after the provider's delay; any failure
  logs ``index_failed`` and leaves the upload ``done``.
- ``ingestion.backfill_agency`` pages through the missing People at the rate; the daily
  ``ingestion.check_unindexed`` reports the People with a profile and no chunks.

Database and eager-task fixtures: ``tests/ingestion/conftest.py``.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator, Sequence
from datetime import timedelta
from typing import Any

import pytest
import structlog
from sqlalchemy import func, select, text, update
from sqlalchemy.orm import Session

from app.modules.ai.fake import FakeAIService
from app.modules.ai.schemas import Embedding
from app.modules.ai.service import AIQuotaExceeded, metered
from app.modules.identity.models import Agency
from app.modules.ingestion import indexing, tasks
from app.modules.ingestion.models import AiUsageDaily, Resume
from app.modules.talent import service as talent_service
from app.modules.talent.models import Person, ProfileChunk
from app.platform.celery_app import INDEX_BACKFILL_TASK
from app.platform.config import settings
from tests.default_agency import DEFAULT_AGENCY_ID
from tests.fakes import CeleryRecorder, InMemoryStorage
from tests.ingestion.test_tasks import DEFAULT_AGENCY, RESUME_TEXT, _arrange, make_pdf

MODEL = f"fake-hash@{settings.EMBEDDING_DIMENSIONS}"

WORK = [
    {
        "role": "Backend Engineer",
        "company": "Finch Pay",
        "duration": "2019-2023",
        "description": "Built payment services in Go and PostgreSQL.",
    },
    {
        "role": "Developer",
        "company": "Acme",
        "duration": "2016-2019",
        "description": "Maintained the billing system.",
    },
]


def _flag(db: Session, *features: str) -> None:
    db.execute(update(Agency).where(Agency.id == DEFAULT_AGENCY_ID).values(features=list(features)))
    db.commit()


@pytest.fixture
def flagged(sync_db: Session) -> Iterator[Session]:
    _flag(sync_db, "semantic_search")
    yield sync_db


EDUCATION = [{"degree": "B.Tech", "institution": "IIT Delhi", "year": "2016"}]


def _person(
    db: Session,
    *,
    work: Sequence[dict[str, Any]] = WORK,
    skills: Sequence[str] = ("Go",),
    education: Sequence[dict[str, Any]] = EDUCATION,
) -> Person:
    person = Person(
        agency_id=DEFAULT_AGENCY_ID,
        full_name="Asha Rao",
        skills=list(skills),
        work_experience=[dict(w) for w in work],
        education=[dict(e) for e in education],
        projects=[],
        certifications=[],
        latest_resume_id=uuid.uuid4(),  # no such resume: indexed without raw text
    )
    db.add(person)
    db.commit()
    return person


def _index(db: Session, person: Person) -> indexing.IndexOutcome:
    return indexing.index_person(lambda: _bound(db), person.id, agency_id=DEFAULT_AGENCY_ID)


def _bound(db: Session) -> Session:
    from app.platform.tenancy import bind

    session = tasks.SyncSession()
    bind(session, DEFAULT_AGENCY_ID)
    return session


def _chunks(db: Session, person_id: uuid.UUID) -> list[ProfileChunk]:
    db.expire_all()
    return list(
        db.scalars(
            select(ProfileChunk)
            .where(ProfileChunk.person_id == person_id)
            .order_by(ProfileChunk.section, ProfileChunk.ordinal)
        )
    )


def _usage(db: Session) -> list[tuple[str, int, int]]:
    db.expire_all()
    rows = db.execute(
        select(AiUsageDaily.model, AiUsageDaily.embedding_tokens, AiUsageDaily.requests)
    ).all()
    return [tuple(r) for r in rows]  # type: ignore[misc]


# ── After an upload ───────────────────────────────────────────
def test_the_pipeline_queues_indexing_for_flagged_agencies_only(
    sync_db: Session,
    fake_storage: InMemoryStorage,
    celery_calls: CeleryRecorder,
    fake_ai: FakeAIService,
) -> None:
    resume = _arrange(sync_db, fake_storage, make_pdf(RESUME_TEXT))
    tasks.extract_resume.apply(args=(str(resume.id),), kwargs=DEFAULT_AGENCY)
    tasks.process_candidate_ai.apply(args=(str(resume.id),), kwargs=DEFAULT_AGENCY)
    assert celery_calls.for_task(tasks.INDEX_TASK_NAME) == []  # flag off

    _flag(sync_db, "semantic_search")
    other = _arrange(sync_db, fake_storage, make_pdf(RESUME_TEXT.replace("Jane", "Joan")))
    tasks.extract_resume.apply(args=(str(other.id),), kwargs=DEFAULT_AGENCY)
    tasks.process_candidate_ai.apply(args=(str(other.id),), kwargs=DEFAULT_AGENCY)
    sync_db.refresh(other)
    [call] = celery_calls.for_task(tasks.INDEX_TASK_NAME)
    assert (call.args, call.kwargs, call.options) == (
        (str(other.person_id),),
        DEFAULT_AGENCY,
        {"queue": "ai_queue"},
    )
    assert other.status == "done"

    # The queued task indexes that Person from its resume (raw text: verbatim chunks).
    with metered() as meter:
        tasks.index_person.apply(args=call.args, kwargs=call.kwargs)
    chunks = _chunks(sync_db, other.person_id)  # type: ignore[arg-type]
    assert chunks and meter.total.calls == 1
    assert {c.embedding_model for c in chunks} == {MODEL}
    assert any(c.verbatim for c in chunks)
    assert all("Joan" not in c.text for c in chunks)


def test_a_failed_enqueue_does_not_fail_the_upload(
    flagged: Session,
    fake_storage: InMemoryStorage,
    fake_ai: FakeAIService,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def broken(*_: Any, **__: Any) -> None:
        raise ConnectionError("broker down")

    monkeypatch.setattr(tasks, "enqueue_index_person", broken)
    resume = _arrange(flagged, fake_storage, make_pdf(RESUME_TEXT))
    tasks.extract_resume.apply(args=(str(resume.id),), kwargs=DEFAULT_AGENCY)
    with structlog.testing.capture_logs() as logs:
        result = tasks.process_candidate_ai.apply(args=(str(resume.id),), kwargs=DEFAULT_AGENCY)
    assert result.successful()
    flagged.refresh(resume)
    assert resume.status == "done"
    assert [e["event"] for e in logs if e["event"].startswith("index")] == ["index_enqueue_failed"]


# ── index_person ──────────────────────────────────────────────
def test_index_person_stores_chunks_and_a_second_run_embeds_nothing(
    flagged: Session, fake_ai: FakeAIService
) -> None:
    person = _person(flagged)
    with metered() as first:
        outcome = _index(flagged, person)
    chunks = _chunks(flagged, person.id)
    expected = talent_service.build_chunks(
        talent_service.index_source(_bound(flagged), person.id).profile,  # type: ignore[union-attr]
        None,
    )
    assert [(c.section, c.ordinal, c.text) for c in chunks] == sorted(
        (c.section, c.ordinal, c.text) for c in expected
    )
    assert outcome.status == "indexed" and outcome.inserted == len(expected)
    assert first.total.calls == 1 and outcome.requests == 1
    assert outcome.embedding_tokens == first.total.embedding_tokens > 0
    for chunk in chunks:
        assert chunk.content_hash == chunk_hash(chunk.text)
        assert len(chunk.embedding) == settings.EMBEDDING_DIMENSIONS
        assert chunk.source_resume_id == person.latest_resume_id
    assert _usage(flagged) == [("fake-hash", first.total.embedding_tokens, 1)]

    with metered() as second:
        again = _index(flagged, person)
    assert second.total.calls == 0
    assert (again.status, again.embedded, again.kept, again.inserted) == (
        "indexed",
        0,
        len(chunks),
        0,
    )
    assert [(c.id, c.embedding) for c in _chunks(flagged, person.id)] == [
        (c.id, c.embedding) for c in chunks
    ]
    assert _usage(flagged) == [("fake-hash", first.total.embedding_tokens, 1)]  # unchanged


def chunk_hash(text_: str) -> bytes:
    from app.modules.talent.schemas import chunk_content_hash

    return chunk_content_hash(text_, MODEL)


def test_a_changed_entry_re_embeds_only_its_chunk(flagged: Session, fake_ai: FakeAIService) -> None:
    person = _person(flagged)
    _index(flagged, person)
    before = {(c.section, c.ordinal): c.content_hash for c in _chunks(flagged, person.id)}

    work = [dict(WORK[0]), {**WORK[1], "description": "Rebuilt the billing system in Rust."}]
    flagged.execute(update(Person).where(Person.id == person.id).values(work_experience=work))
    flagged.commit()
    with metered() as meter:
        outcome = _index(flagged, person)
    assert meter.total.calls == 1
    assert meter.total.embedding_tokens == len(
        ["Developer,", "Acme", "(2016-2019).", "Rebuilt", "the", "billing", "system", "in", "Rust."]
    )
    assert (outcome.embedded, outcome.updated, outcome.inserted, outcome.deleted) == (1, 1, 0, 0)
    after = {(c.section, c.ordinal): c.content_hash for c in _chunks(flagged, person.id)}
    assert [k for k in after if after[k] != before[k]] == [("experience", 1)]

    # One entry fewer: its chunk is deleted, nothing is embedded.
    flagged.execute(update(Person).where(Person.id == person.id).values(work_experience=work[:1]))
    flagged.commit()
    with metered() as meter:
        outcome = _index(flagged, person)
    assert (meter.total.calls, outcome.deleted) == (0, 1)
    assert ("experience", 1) not in {(c.section, c.ordinal) for c in _chunks(flagged, person.id)}


def test_nothing_is_sent_when_the_flag_is_off(sync_db: Session, fake_ai: FakeAIService) -> None:
    person = _person(sync_db)
    with metered() as meter:
        outcome = _index(sync_db, person)
    assert (outcome.status, meter.total.calls) == ("flag_off", 0)
    assert _chunks(sync_db, person.id) == []


def test_a_profile_changed_meanwhile_is_left_to_its_own_indexing(
    flagged: Session, fake_ai: FakeAIService, monkeypatch: pytest.MonkeyPatch
) -> None:
    person = _person(flagged)
    real_embed = indexing._embed

    def embed_then_refresh(ai: Any, chunks: Any) -> list[Embedding]:
        vectors = real_embed(ai, chunks)
        # A newer upload refreshes the profile while the vectors are being made.
        # (updated_at set by hand: now() is the test transaction's start time.)
        flagged.execute(
            update(Person)
            .where(Person.id == person.id)
            .values(skills=["Rust"], updated_at=Person.updated_at + timedelta(seconds=1))
        )
        flagged.commit()
        return vectors

    monkeypatch.setattr(indexing, "_embed", embed_then_refresh)
    outcome = _index(flagged, person)
    assert outcome.status == "superseded" and outcome.requests == 1
    assert _chunks(flagged, person.id) == []
    assert _usage(flagged)[0][2] == 1  # the call was paid for, and counted


def test_a_wrong_embedding_size_is_refused_before_any_call(
    flagged: Session, fake_ai: FakeAIService, monkeypatch: pytest.MonkeyPatch
) -> None:
    person = _person(flagged)
    monkeypatch.setattr(settings, "EMBEDDING_DIMENSIONS", 1536)
    with metered() as meter, structlog.testing.capture_logs() as logs:
        result = tasks.index_person.apply(args=(str(person.id),), kwargs=DEFAULT_AGENCY)
    assert result.successful() and meter.total.calls == 0
    [failed] = [e for e in logs if e["event"] == "index_failed"]
    assert failed["reason"] == "misconfigured"
    assert "EMBEDDING_DIMENSIONS is 1536 but profile_chunks.embedding holds 768" in failed["error"]


class _QuotaAI(FakeAIService):
    calls = 0

    def embed_documents(self, texts: Any, titles: Any = None) -> list[Embedding]:
        _QuotaAI.calls += 1
        raise AIQuotaExceeded("quota", retry_after=12.5)


def _recording_retries(monkeypatch: pytest.MonkeyPatch) -> list[float | None]:
    countdowns: list[float | None] = []
    original = tasks.index_person.retry

    def retry(*args: Any, **kwargs: Any) -> Any:
        countdowns.append(kwargs.get("countdown"))
        return original(*args, **kwargs)

    monkeypatch.setattr(tasks.index_person, "retry", retry)
    return countdowns


def test_quota_errors_retry_after_the_providers_delay_then_give_up(
    flagged: Session,
    fake_storage: InMemoryStorage,
    fake_ai: FakeAIService,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    resume = _arrange(flagged, fake_storage, make_pdf(RESUME_TEXT))
    tasks.extract_resume.apply(args=(str(resume.id),), kwargs=DEFAULT_AGENCY)
    tasks.process_candidate_ai.apply(args=(str(resume.id),), kwargs=DEFAULT_AGENCY)
    flagged.refresh(resume)
    _QuotaAI.calls = 0
    monkeypatch.setattr(indexing, "get_ai_service", _QuotaAI)
    countdowns = _recording_retries(monkeypatch)

    with structlog.testing.capture_logs() as logs:
        result = tasks.index_person.apply(args=(str(resume.person_id),), kwargs=DEFAULT_AGENCY)

    assert result.successful()
    assert countdowns == [12.5, 12.5, 12.5] and _QuotaAI.calls == 4
    [failed] = [e for e in logs if e["event"] == "index_failed"]
    assert failed["reason"] == "quota_exceeded"
    flagged.refresh(resume)
    assert resume.status == "done"  # the upload is untouched


def test_any_other_failure_retries_then_logs_index_failed(
    flagged: Session, fake_ai: FakeAIService, monkeypatch: pytest.MonkeyPatch
) -> None:
    person = _person(flagged)

    def broken(*_: Any, **__: Any) -> None:
        raise RuntimeError("disk full")

    monkeypatch.setattr(indexing.talent_service, "replace_chunks", broken)
    countdowns = _recording_retries(monkeypatch)
    with structlog.testing.capture_logs() as logs:
        result = tasks.index_person.apply(args=(str(person.id),), kwargs=DEFAULT_AGENCY)
    assert result.successful()
    assert countdowns == [tasks.AI_RETRY_DELAY] * 3
    [failed] = [e for e in logs if e["event"] == "index_failed"]
    assert (failed["reason"], failed["error"]) == ("error", "disk full")


def test_a_deleted_person_is_nothing_to_index(flagged: Session, fake_ai: FakeAIService) -> None:
    outcome = indexing.index_person(
        lambda: _bound(flagged), uuid.uuid4(), agency_id=DEFAULT_AGENCY_ID
    )
    assert outcome.status == "gone"


# ── The backfill and the daily check ─────────────────────────
def test_the_backfill_pages_through_the_missing_people_at_the_rate(
    flagged: Session, fake_ai: FakeAIService, celery_calls: CeleryRecorder
) -> None:
    people = sorted((_person(flagged).id for _ in range(3)), key=str)
    indexed = _person(flagged)
    _index(flagged, indexed)
    _person(flagged, work=[], skills=[], education=[])  # no profile at all: never listed

    total = tasks.backfill_agency.apply(kwargs={**DEFAULT_AGENCY, "rate": 2}).get()
    assert total == 2
    first = celery_calls.for_task(tasks.INDEX_TASK_NAME)
    assert [c.args for c in first] == [(str(p),) for p in people[:2]]
    assert [c.options.get("countdown") for c in first] == [None, 30.0]
    [page] = celery_calls.for_task(INDEX_BACKFILL_TASK)
    assert page.kwargs == {**DEFAULT_AGENCY, "rate": 2, "after": str(people[1]), "queued": 2}
    assert page.options == {"queue": "default", "countdown": 60}

    assert tasks.backfill_agency.apply(kwargs=page.kwargs).get() == 3
    assert [c.args for c in celery_calls.for_task(tasks.INDEX_TASK_NAME)][2:] == [(str(people[2]),)]
    assert len(celery_calls.for_task(INDEX_BACKFILL_TASK)) == 1  # done: no next page

    _flag(flagged)  # turned off meanwhile: the next page stops
    assert tasks.backfill_agency.apply(kwargs=page.kwargs).get() == 2


def test_the_daily_check_reports_people_without_chunks(
    flagged: Session, fake_ai: FakeAIService
) -> None:
    missing = _person(flagged)
    _index(flagged, _person(flagged))
    with structlog.testing.capture_logs() as logs:
        report = tasks.check_unindexed.apply().get()
    assert report == {"default": {"without_chunks": 1, "other_model_only": 0}}
    [line] = [e for e in logs if e["event"] == "unindexed_people"]
    assert (line["agency"], line["without_chunks"], line["sample"]) == (
        "default",
        1,
        [str(missing.id)],
    )

    # Chunks of another model only: reported apart (a reindex after a model change).
    flagged.execute(text("UPDATE profile_chunks SET embedding_model = 'old-model@768'"))
    flagged.commit()
    report = tasks.check_unindexed.apply().get()
    assert report == {"default": {"without_chunks": 1, "other_model_only": 1}}


def test_the_daily_check_skips_agencies_without_the_flag(
    sync_db: Session, fake_ai: FakeAIService
) -> None:
    _person(sync_db)
    assert tasks.check_unindexed.apply().get() == {}


def test_usage_adds_up_per_agency_day_and_model(flagged: Session, fake_ai: FakeAIService) -> None:
    _index(flagged, _person(flagged))
    _index(flagged, _person(flagged, skills=("Rust",)))
    flagged.expire_all()
    rows = flagged.execute(
        select(func.count(), func.sum(AiUsageDaily.requests)).select_from(AiUsageDaily)
    ).one()
    assert tuple(rows) == (1, 2)
    assert flagged.scalar(select(func.count()).select_from(Resume)) == 0
