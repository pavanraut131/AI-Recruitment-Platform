"""Reading a campaign's brief (E7-02, spec EPIC-07 §5), with ``AI_PROVIDER=fake``.

- ``ingestion.read_campaign_brief`` stores a version, marks the brief ``ready`` and meters the
  call in ``ai_usage_daily``; run again for the same role, description and skills it makes no
  model call and no version. A change makes the next version.
- Quota errors retry after the provider's delay; after the last retry the brief is ``failed``
  and, when the campaign has no version, the fallback brief built from its skills is stored.
- The backfill command queues a reading for each campaign without a current brief.

Database and eager-task fixtures: ``tests/ingestion/conftest.py``.
"""

from __future__ import annotations

import uuid
from typing import Any

import pytest
import structlog
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.ai.fake import FakeAIService
from app.modules.ai.schemas import JobBrief
from app.modules.ai.service import AIQuotaExceeded
from app.modules.hiring import service as hiring
from app.modules.hiring.models import Campaign, CampaignBrief
from app.modules.ingestion import backfill_briefs, briefs, tasks
from app.modules.ingestion.models import AiUsageDaily
from app.platform.celery_app import BRIEF_TASK
from app.platform.tenancy import bind
from tests.default_agency import DEFAULT_AGENCY_ID, DEFAULT_CLIENT_ID
from tests.fakes import CeleryRecorder
from tests.ingestion.test_tasks import DEFAULT_AGENCY


def _campaign(db: Session, **fields: Any) -> Campaign:
    values: dict[str, Any] = {
        "title": "Backend Q1",
        "role": "Backend Engineer",
        "description": "Build Python services; 5+ years.",
        "required_skills": ["Python", "PostgreSQL"],
        "agency_id": DEFAULT_AGENCY_ID,
        "client_id": DEFAULT_CLIENT_ID,
        "brief_status": "reading",
    } | fields
    campaign = Campaign(**values)
    db.add(campaign)
    db.flush()
    return campaign


def _bound(agency_id: uuid.UUID = DEFAULT_AGENCY_ID) -> Session:
    session = tasks.SyncSession()
    bind(session, agency_id)
    return session


def _versions(db: Session, campaign: Campaign) -> list[CampaignBrief]:
    query = select(CampaignBrief).where(CampaignBrief.campaign_id == campaign.id)
    return list(db.execute(query.order_by(CampaignBrief.version)).scalars())


def _read(campaign: Campaign) -> Any:
    return tasks.read_campaign_brief.apply(args=(str(campaign.id),), kwargs=DEFAULT_AGENCY)


@pytest.fixture
def ai(fake_ai: FakeAIService, monkeypatch: pytest.MonkeyPatch) -> FakeAIService:
    monkeypatch.setattr(briefs, "get_ai_service", lambda: fake_ai)
    return fake_ai


def _brief_calls(ai: FakeAIService) -> int:
    return sum(1 for c in ai.calls if c.name == "brief_job")


def test_the_task_stores_a_version_and_meters_the_call(sync_db: Session, ai: FakeAIService) -> None:
    campaign = _campaign(sync_db)

    result = _read(campaign)

    assert result.successful() and result.result == {"outcome": "read", "version": 1}
    [v1] = _versions(sync_db, campaign)
    assert v1.model == "fake" and v1.prompt_version.startswith("brief_job/")
    assert v1.source_hash == hiring.brief_source_hash(
        "Backend Engineer", "Build Python services; 5+ years.", ["Python", "PostgreSQL"]
    )
    assert JobBrief.model_validate(v1.brief).role == "Backend Engineer"
    sync_db.refresh(campaign)
    assert campaign.brief_status == "ready"
    [usage] = sync_db.execute(select(AiUsageDaily)).scalars()
    assert (usage.model, usage.requests) == ("fake", 1)


def test_a_second_run_for_the_same_source_makes_no_call(
    sync_db: Session, ai: FakeAIService
) -> None:
    campaign = _campaign(sync_db)
    _read(campaign)

    result = _read(campaign)

    assert result.result == {"outcome": "unchanged", "version": 1}
    assert _brief_calls(ai) == 1 and len(_versions(sync_db, campaign)) == 1


def test_a_changed_description_makes_the_next_version(sync_db: Session, ai: FakeAIService) -> None:
    campaign = _campaign(sync_db)
    _read(campaign)
    campaign.description = "Build Go services."
    sync_db.flush()

    _read(campaign)

    v1, v2 = _versions(sync_db, campaign)
    assert (v1.version, v2.version) == (1, 2) and v1.source_hash != v2.source_hash
    assert hiring.current_brief(sync_db, campaign.id).id == v2.id  # type: ignore[union-attr]


def test_a_campaign_without_a_description_gets_a_brief(sync_db: Session, ai: FakeAIService) -> None:
    campaign = _campaign(sync_db, description=None)

    assert _read(campaign).result["outcome"] == "read"
    assert len(_versions(sync_db, campaign)) == 1


def _quota(*args: Any, **kwargs: Any) -> JobBrief:
    raise AIQuotaExceeded("quota", retry_after=7.0)


def _recording_retries(monkeypatch: pytest.MonkeyPatch) -> list[float | None]:
    countdowns: list[float | None] = []
    original = tasks.read_campaign_brief.retry

    def retry(*args: Any, **kwargs: Any) -> Any:
        countdowns.append(kwargs.get("countdown"))
        return original(*args, **kwargs)

    monkeypatch.setattr(tasks.read_campaign_brief, "retry", retry)
    return countdowns


def test_quota_errors_retry_then_the_fallback_brief_is_stored(
    sync_db: Session, ai: FakeAIService, monkeypatch: pytest.MonkeyPatch
) -> None:
    campaign = _campaign(sync_db, required_skills=["Python", "python ", "Go", *"ABCDEF"])
    monkeypatch.setattr(ai, "brief_job", _quota)
    countdowns = _recording_retries(monkeypatch)

    with structlog.testing.capture_logs() as logs:
        result = _read(campaign)

    assert result.successful() and result.result is None
    assert countdowns == [7.0, 7.0, 7.0]
    [failed] = [e for e in logs if e["event"] == "brief_failed"]
    assert failed["reason"] == "quota_exceeded" and failed["fallback"] is True
    [fallback] = _versions(sync_db, campaign)
    brief = JobBrief.model_validate(fallback.brief)
    assert fallback.model == "fallback"
    assert [r.text for r in brief.must_haves] == ["Python", "python", "Go", "A", "B", "C"]
    assert brief.nice_to_haves == [] and brief.min_years is None
    sync_db.refresh(campaign)
    assert campaign.brief_status == "failed"
    assert sync_db.execute(select(AiUsageDaily)).first() is None


def test_a_failure_after_a_good_version_keeps_it(
    sync_db: Session, ai: FakeAIService, monkeypatch: pytest.MonkeyPatch
) -> None:
    campaign = _campaign(sync_db)
    _read(campaign)
    campaign.description = "Build Go services."
    sync_db.flush()
    monkeypatch.setattr(ai, "brief_job", _quota)
    _recording_retries(monkeypatch)

    _read(campaign)

    [v1] = _versions(sync_db, campaign)  # no fallback: scoring keeps the last good version
    assert v1.model == "fake"
    sync_db.refresh(campaign)
    assert campaign.brief_status == "failed"


def test_a_current_fallback_is_read_again(sync_db: Session, ai: FakeAIService) -> None:
    campaign = _campaign(sync_db)
    briefs.give_up(_bound, campaign.id)

    assert _read(campaign).result == {"outcome": "read", "version": 2}
    assert [v.model for v in _versions(sync_db, campaign)] == ["fallback", "fake"]


def test_a_deleted_campaign_is_left_alone(sync_db: Session, ai: FakeAIService) -> None:
    assert _read(Campaign(id=uuid.uuid4())).result == {"outcome": "gone", "version": None}
    assert _brief_calls(ai) == 0


def test_the_fallback_brief_caps_must_haves_and_skips_blanks() -> None:
    source = hiring.CampaignSource("Data Engineer", None, [" ", "SQL", *"abcdefg"])
    brief = hiring.fallback_brief(source)
    assert [r.id for r in brief.must_haves] == ["m1", "m2", "m3", "m4", "m5", "m6"]
    assert brief.must_haves[0].text == "SQL" and {r.kind for r in brief.must_haves} == {"skill"}


# ── The backfill command ──────────────────────────────────────
def _backfill(sync_db: Session, *argv: str) -> int:
    return backfill_briefs.main(
        list(argv),
        owner_session=tasks.SyncSession,
        open_session=_bound,
        sleep=lambda seconds: None,
    )


def test_the_backfill_queues_campaigns_without_a_current_brief(
    sync_db: Session,
    ai: FakeAIService,
    celery_calls: CeleryRecorder,
    capsys: pytest.CaptureFixture[str],
) -> None:
    current = _campaign(sync_db, title="Current")
    _read(current)
    old = _campaign(sync_db, title="Old", brief_status=None)
    _campaign(sync_db, title="Being read")  # status reading: a task is on it
    sync_db.commit()

    assert _backfill(sync_db, "--dry-run") == 0
    assert "1 campaigns need a brief" in capsys.readouterr().out
    assert celery_calls.for_task(BRIEF_TASK) == []

    assert _backfill(sync_db) == 0
    [call] = celery_calls.for_task(BRIEF_TASK)
    assert call.kwargs == {"campaign_id": str(old.id), "agency_id": str(DEFAULT_AGENCY_ID)}
    sync_db.refresh(old)
    assert old.brief_status == "reading"


def test_the_backfill_refuses_an_unknown_agency(
    sync_db: Session, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _backfill(sync_db, "--agency", "nope") == 1
    assert "no agency with the slug 'nope'" in capsys.readouterr().err


def test_the_brief_lock_holds_a_second_reader_of_the_same_campaign() -> None:
    from sqlalchemy import create_engine, text
    from sqlalchemy.pool import NullPool

    from app.platform.config import settings

    engine = create_engine(settings.SYNC_DATABASE_URL, poolclass=NullPool)
    campaign_id, other_id = uuid.uuid4(), uuid.uuid4()
    try_lock = text("SELECT pg_try_advisory_xact_lock(hashtextextended(:key, 0))")
    try:
        with Session(engine) as first, Session(engine) as second:
            bind(first, DEFAULT_AGENCY_ID)
            hiring.lock_campaign_briefs(first, campaign_id)
            taken = second.execute(try_lock, {"key": f"campaign_brief:{campaign_id}"}).scalar()
            free = second.execute(try_lock, {"key": f"campaign_brief:{other_id}"}).scalar()
            assert (taken, free) == (False, True)
            first.rollback()
            again = second.execute(try_lock, {"key": f"campaign_brief:{campaign_id}"}).scalar()
            assert again is True
            second.rollback()
    finally:
        engine.dispose()
