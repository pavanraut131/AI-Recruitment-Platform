"""Scoring from verified verdicts (E7-03, spec EPIC-07 §5.2, §6), with ``AI_PROVIDER=fake``.

- An upload into a campaign with no brief reads it first and scores against it; a campaign whose
  last reading failed scores against its newest version; when reading fails with nothing
  stored, the fallback brief is stored and used: no upload fails because of the brief.
- What the model reads (the scoring prompt) holds no name, email, phone, link or graduation
  year; every quote shown is in the resume's text.
- Scoring calls are metered in ``ai_usage_daily``.
- The rescore task stores a new assessment, as the user who asked, and points the application
  at it; the old one stays. A deleted application is skipped; quota errors retry, then give up.

Database and eager-task fixtures: ``tests/ingestion/conftest.py``.
"""

from __future__ import annotations

import re
import uuid
from typing import Any

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.devtools.demo_data import build_plan
from app.devtools.demo_data import resume_text as demo_resume_text
from app.modules.ai.fake import FakeAIService
from app.modules.ai.service import AIInvalidOutput, AIQuotaExceeded
from app.modules.hiring import service as hiring
from app.modules.hiring.models import Application, ApplicationAssessment, Campaign, CampaignBrief
from app.modules.ingestion import briefs, scoring, tasks
from app.modules.ingestion.models import AiUsageDaily, Resume
from tests.ingestion.test_pipeline import (
    ASHA_EMAIL,
    DEFAULT_AGENCY,
    analyse,
    application_of,
    make_campaign,
    make_resume,
    reload,
    resume_text,
)

GITHUB = "https://github.com/asharao"
LINKEDIN = "https://www.linkedin.com/in/asha-rao"
FULL_RESUME = (
    "Asha Rao\n"
    f"{ASHA_EMAIL} | +91 98765 43210 | {GITHUB} | {LINKEDIN}\n"
    "Address: 14 Elm Road, Pune\n"
    "Senior Backend Engineer at Acme, 6 years of experience\n"
    "Skills: Python, Go, FastAPI, PostgreSQL\n"
    "B.Tech in Computer Science, Pune University, 2014\n"
    "Project: Resume parser built with Python and Redis\n"
)


@pytest.fixture
def ai(fake_ai: FakeAIService, monkeypatch: pytest.MonkeyPatch) -> FakeAIService:
    for module in (tasks, scoring, briefs):
        monkeypatch.setattr(module, "get_ai_service", lambda: fake_ai)
    return fake_ai


def _calls(ai: FakeAIService, name: str) -> list[Any]:
    return [c for c in ai.calls if c.name == name]


def _assessments(db: Session) -> list[ApplicationAssessment]:
    db.expire_all()
    return list(
        db.scalars(select(ApplicationAssessment).order_by(ApplicationAssessment.created_at))
    )


def _versions(db: Session, campaign: Campaign) -> list[CampaignBrief]:
    db.expire_all()
    query = select(CampaignBrief).where(CampaignBrief.campaign_id == campaign.id)
    return list(db.scalars(query.order_by(CampaignBrief.version)))


# ── The brief (spec §5.2) ─────────────────────────────────────
def test_an_upload_into_a_campaign_without_a_brief_reads_it_first(
    sync_db: Session, ai: FakeAIService
) -> None:
    campaign = make_campaign(sync_db)
    resume = make_resume(sync_db, campaign, resume_text())

    analyse(resume)

    [version] = _versions(sync_db, campaign)
    [assessment] = _assessments(sync_db)
    application = application_of(sync_db, campaign, reload(sync_db, resume).person_id)
    assert assessment.brief_id == version.id
    assert application.assessment_id == assessment.id
    assert sync_db.get_one(Campaign, campaign.id).brief_status == "ready"
    assert len(_calls(ai, "brief_job")) == 1


def test_a_second_upload_reuses_the_brief(sync_db: Session, ai: FakeAIService) -> None:
    campaign = make_campaign(sync_db)
    analyse(make_resume(sync_db, campaign, resume_text()))
    analyse(make_resume(sync_db, campaign, resume_text("Ravi Kumar", email="r@example.com")))

    assert len(_versions(sync_db, campaign)) == 1
    assert len(_calls(ai, "brief_job")) == 1
    assert len({a.brief_id for a in _assessments(sync_db)}) == 1


def test_after_a_failed_reading_scoring_uses_the_newest_version(
    sync_db: Session, ai: FakeAIService
) -> None:
    campaign = make_campaign(sync_db)
    analyse(make_resume(sync_db, campaign, resume_text()))
    [first] = _versions(sync_db, campaign)
    # The description changed and its reading failed: the old version is all there is.
    campaign = sync_db.get_one(Campaign, campaign.id)
    campaign.description, campaign.brief_status = "Now also Kubernetes.", "failed"
    sync_db.commit()

    analyse(make_resume(sync_db, campaign, resume_text("Ravi Kumar", email="r@example.com")))

    assert _versions(sync_db, campaign) == [first]
    assert {a.brief_id for a in _assessments(sync_db)} == {first.id}
    assert len(_calls(ai, "brief_job")) == 1


def test_when_reading_fails_with_nothing_stored_the_fallback_brief_is_used(
    sync_db: Session, ai: FakeAIService, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*args: Any, **kwargs: Any) -> Any:
        raise AIInvalidOutput("brief_job: still invalid after a repair")

    monkeypatch.setattr(ai, "brief_job", broken)
    campaign = make_campaign(sync_db)
    resume = make_resume(sync_db, campaign, resume_text())

    analyse(resume)

    [version] = _versions(sync_db, campaign)
    assert version.model == hiring.FALLBACK_MODEL
    assert [r["text"] for r in version.brief["must_haves"]] == ["Python", "Go"]
    assert reload(sync_db, resume).status == "done"
    assert _assessments(sync_db)[0].brief_id == version.id


def test_a_quota_error_while_reading_the_brief_retries_the_upload(
    sync_db: Session, ai: FakeAIService, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = ai.brief_job
    errors = [AIQuotaExceeded("429 quota", retry_after=5.0)]

    def once(*args: Any, **kwargs: Any) -> Any:
        if errors:
            raise errors.pop()
        return real(*args, **kwargs)

    monkeypatch.setattr(ai, "brief_job", once)
    campaign = make_campaign(sync_db)
    resume = make_resume(sync_db, campaign, resume_text())

    analyse(resume)

    assert reload(sync_db, resume).status == "done"
    [version] = _versions(sync_db, campaign)
    assert version.model == "fake"


# ── What the model reads (spec §6.2, §6.3) ────────────────────
def test_the_scoring_prompt_has_no_identity_in_it(sync_db: Session, ai: FakeAIService) -> None:
    campaign = make_campaign(sync_db)
    analyse(make_resume(sync_db, campaign, FULL_RESUME))

    [call] = _calls(ai, "assess_candidate")
    prompt = call.prompt
    for identity in ("Asha", "Rao", ASHA_EMAIL, "98765", "43210", GITHUB, LINKEDIN, "asharao"):
        assert identity.casefold() not in prompt.casefold(), identity
    for detail in ("2014", "Elm Road"):
        assert detail not in prompt, detail
    assert "Python" in prompt  # the passages are there


@pytest.mark.parametrize("candidate", build_plan().candidates, ids=lambda c: c.key)
def test_no_demo_candidates_passage_names_contacts_or_dates_them(candidate: Any) -> None:
    """Over the 40 demo candidates, through the fake's extraction: no passage scoring sends holds
    the name, email, phone, a link or a year of the education entry (spec EPIC-07 §6.2)."""
    text = demo_resume_text(candidate)
    extraction = FakeAIService().extract_profile(text)
    passages = scoring.passages(tasks.person_profile(extraction), text)
    assert passages
    words = " ".join(p.text for p in passages)
    phone = re.sub(r"\D", "", candidate.phone)[-7:]
    for identity in (candidate.first, candidate.last, candidate.email.split("@")[0]):
        assert not re.search(rf"(?<!\w){re.escape(identity)}(?!\w)", words, re.I), identity
    assert phone not in re.sub(r"\D", "", words)
    for mark in ("@", "http", "www.", "github.com", "linkedin.com"):
        assert mark not in words.casefold(), mark
    # Employment dates stay; an education entry's years go, as does any year in a skills line.
    kept = [p.text for p in passages if p.id.split(":")[0] in ("education", "skills")]
    assert not any(re.search(r"(?:19|20)\d\d", t) for t in kept), kept


def test_every_quote_kept_is_in_the_resumes_text(sync_db: Session, ai: FakeAIService) -> None:
    campaign = make_campaign(sync_db)
    analyse(make_resume(sync_db, campaign, FULL_RESUME))

    [assessment] = _assessments(sync_db)
    quotes = [e["quote"] for v in assessment.verdicts for e in v["evidence"]]
    assert quotes
    resume = " ".join(FULL_RESUME.split()).casefold()
    for quote in quotes:
        assert " ".join(quote.rstrip(".").split()).casefold() in resume, quote
    assert assessment.quotes_dropped == 0


def test_scoring_is_metered(sync_db: Session, ai: FakeAIService) -> None:
    campaign = make_campaign(sync_db)
    analyse(make_resume(sync_db, campaign, resume_text()))

    usage = sync_db.scalars(select(AiUsageDaily)).one()
    [assessment] = _assessments(sync_db)
    assert usage.model == "fake"
    assert usage.requests == 2  # the brief and the score
    assert assessment.input_tokens > 0
    assert assessment.prompt_version.startswith("assess_candidate/")


# ── Rescoring (spec §6.6) ─────────────────────────────────────
USER = uuid.UUID("bbbbbbbb-0000-0000-0000-000000000001")


def _rescore(application: Application) -> Any:
    return tasks.rescore_application.apply(
        args=(str(application.id), str(USER)), kwargs=DEFAULT_AGENCY
    )


def _scored_application(db: Session) -> Application:
    campaign = make_campaign(db)
    resume = make_resume(db, campaign, resume_text())
    analyse(resume)
    return application_of(db, campaign, reload(db, resume).person_id)


def test_a_rescore_stores_a_new_assessment_as_the_user_who_asked(
    sync_db: Session, ai: FakeAIService
) -> None:
    application = _scored_application(sync_db)
    first = application.assessment_id

    result = _rescore(application)

    assert result.successful()
    older, newer = _assessments(sync_db)
    assert older.id == first
    assert (newer.requested_by_user_id, newer.application_id) == (USER, application.id)
    sync_db.expire_all()
    assert sync_db.get_one(Application, application.id).assessment_id == newer.id
    assert result.result["current"] is True


def test_a_rescore_extracts_again_when_the_extraction_is_not_stored(
    sync_db: Session, ai: FakeAIService
) -> None:
    application = _scored_application(sync_db)
    resume = sync_db.get_one(Resume, application.resume_id)
    resume.extracted = None
    sync_db.commit()

    assert _rescore(application).successful()

    assert len(_calls(ai, "assess_candidate")) == 2
    sync_db.expire_all()
    assert sync_db.get_one(Resume, application.resume_id).extracted is not None


def test_a_rescore_of_a_deleted_application_is_skipped(sync_db: Session, ai: FakeAIService) -> None:
    application = _scored_application(sync_db)
    sync_db.delete(application)
    sync_db.commit()

    result = _rescore(application)

    assert result.successful() and result.result is None
    count = select(func.count()).select_from(ApplicationAssessment)
    assert sync_db.execute(count).scalar_one() == 0  # deleted with the application


def test_a_rescore_gives_up_after_its_retries(
    sync_db: Session, ai: FakeAIService, monkeypatch: pytest.MonkeyPatch
) -> None:
    application = _scored_application(sync_db)

    def quota(*args: Any, **kwargs: Any) -> Any:
        raise AIQuotaExceeded("429 quota", retry_after=1.0)

    monkeypatch.setattr(ai, "assess_candidate", quota)

    result = _rescore(application)

    assert result.successful() and result.result is None
    assert len(_assessments(sync_db)) == 1
