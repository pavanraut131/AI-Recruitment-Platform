"""Contract: scores from verified verdicts (E7-03, spec EPIC-07 §6.5, §6.6, §8): the
``assessment`` of ``GET /applications/{id}``, and rescoring one application or a campaign's
(``POST /applications/{id}/rescore``, ``POST /campaigns/{id}/applications/rescore``), which
records a ``rescore_requested`` event per application and queues
``ingestion.rescore_application`` (recorded by ``celery_calls``)."""

from __future__ import annotations

import uuid
from typing import Any

from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.hiring.models import (
    Application,
    ApplicationAssessment,
    ApplicationEvent,
    Campaign,
    CampaignBrief,
)
from app.platform.celery_app import RESCORE_TASK
from tests.contract_v2.data import UNKNOWN_ID, V2
from tests.default_agency import DEFAULT_AGENCY_ID
from tests.factories import BASE_TIME, make_campaign, make_candidate
from tests.fakes import CeleryRecorder
from tests.principals import STAND_IN_USER_ID

BRIEF = {
    "role": "Backend Engineer",
    "must_haves": [
        {"id": "m1", "text": "Python", "kind": "skill"},
        {"id": "m2", "text": "Kubernetes", "kind": "skill"},
    ],
    "nice_to_haves": [{"id": "n1", "text": "Kafka", "kind": "skill"}],
    "min_years": 5,
}
VERDICTS = [
    {"id": "n1", "text": "Kafka", "kind": "skill", "must_have": False, "verdict": "missing",
     "evidence": []},
    {"id": "m1", "text": "Python", "kind": "skill", "must_have": True, "verdict": "met",
     "evidence": [{"quote": "Built payment APIs in Python.", "label": "Experience · Finch Pay",
                   "section": "experience"}]},
    {"id": "m2", "text": "Kubernetes", "kind": "skill", "must_have": True,
     "verdict": "unverified", "evidence": []},
]  # fmt: skip


async def _brief(db: AsyncSession, campaign: Campaign, version: int = 1) -> CampaignBrief:
    brief = CampaignBrief(
        agency_id=campaign.agency_id,
        campaign_id=campaign.id,
        version=version,
        brief=BRIEF,
        source_hash=f"hash-{version}",
        model="fake",
        created_at=BASE_TIME,
    )
    db.add(brief)
    await db.flush()
    return brief


async def _assess(
    db: AsyncSession, application: Application, brief: CampaignBrief, **fields: Any
) -> ApplicationAssessment:
    """An assessment of the application against ``brief``, made its current one."""
    values = {
        "agency_id": application.agency_id,
        "application_id": application.id,
        "resume_id": application.resume_id,
        "brief_id": brief.id,
        "score": 50.8,
        "category": "moderate_match",
        "must_score": 0.5,
        "nice_score": 0.0,
        "years_score": 1.0,
        "years_of_experience": 6.0,
        "verdicts": VERDICTS,
        "quotes": 2,
        "quotes_dropped": 1,
        "model": "fake",
        "prompt_version": "assess_candidate/1",
        "created_at": BASE_TIME,
    } | fields
    assessment = ApplicationAssessment(**values)
    db.add(assessment)
    await db.flush()
    application.assessment_id = assessment.id
    application.score, application.category = assessment.score, assessment.category
    await db.flush()
    return assessment


async def _events(db: AsyncSession) -> list[tuple[uuid.UUID, str, uuid.UUID, str | None]]:
    rows = await db.scalars(select(ApplicationEvent).order_by(ApplicationEvent.id))
    return [(e.application_id, e.kind, e.actor_user_id, e.ai_category) for e in rows]


def _queued(celery_calls: CeleryRecorder) -> list[str]:
    calls = celery_calls.for_task(RESCORE_TASK)
    assert all(c.kwargs["requested_by"] == str(STAND_IN_USER_ID) for c in calls)
    assert all(c.kwargs["agency_id"] == str(DEFAULT_AGENCY_ID) for c in calls)
    return [c.kwargs["application_id"] for c in calls]


# ── GET /applications/{id}: the assessment ─────────────────────
async def test_an_application_shows_its_assessment(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    campaign = await make_campaign(db_session)
    application = await make_candidate(db_session, campaign)
    assessment = await _assess(db_session, application, await _brief(db_session, campaign))

    body = (await client.get(f"{V2}/applications/{application.id}")).json()

    assert (body["score"], body["category"]) == (50.8, "moderate_match")
    assert body["assessment"] == {
        "id": str(assessment.id),
        "score": 50.8,
        "category": "moderate_match",
        "must_score": 0.5,
        "nice_score": 0.0,
        "years_score": 1.0,
        "years_of_experience": 6.0,
        "min_years": 5,
        # Must-haves first, in the brief's order; then the nice-to-haves.
        "requirements": [VERDICTS[1], VERDICTS[2], VERDICTS[0]],
        "quotes": 2,
        "quotes_dropped": 1,
        "brief_version": 1,
        "stale": False,
        "model": "fake",
        "prompt_version": "assess_candidate/1",
        "created_at": "2025-01-06T09:00:00Z",
    }


async def test_an_assessment_of_an_earlier_brief_version_is_stale(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    campaign = await make_campaign(db_session)
    application = await make_candidate(db_session, campaign)
    await _assess(db_session, application, await _brief(db_session, campaign))
    await _brief(db_session, campaign, version=2)

    body = (await client.get(f"{V2}/applications/{application.id}")).json()

    assert (body["assessment"]["brief_version"], body["assessment"]["stale"]) == (1, True)


async def test_a_score_from_before_e7_03_has_no_assessment(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    application = await make_candidate(db_session, await make_campaign(db_session))

    body = (await client.get(f"{V2}/applications/{application.id}")).json()

    assert body["score"] is not None and body["assessment"] is None


# ── POST /applications/{id}/rescore ────────────────────────────
async def test_rescoring_an_application_records_and_queues_it(
    client: AsyncClient, db_session: AsyncSession, celery_calls: CeleryRecorder
) -> None:
    application = await make_candidate(db_session, await make_campaign(db_session))

    resp = await client.post(f"{V2}/applications/{application.id}/rescore")

    assert resp.status_code == 202 and resp.json() == {"count": 1}
    assert _queued(celery_calls) == [str(application.id)]
    assert await _events(db_session) == [
        (application.id, "rescore_requested", STAND_IN_USER_ID, application.category)
    ]


async def test_rescoring_an_unknown_application_is_not_found(
    client: AsyncClient, db_session: AsyncSession, celery_calls: CeleryRecorder
) -> None:
    resp = await client.post(f"{V2}/applications/{UNKNOWN_ID}/rescore")

    assert resp.status_code == 404
    assert _queued(celery_calls) == [] and await _events(db_session) == []


# ── POST /campaigns/{id}/applications/rescore ──────────────────
async def test_rescoring_a_campaign_takes_the_older_and_stale_scores(
    client: AsyncClient, db_session: AsyncSession, celery_calls: CeleryRecorder
) -> None:
    campaign = await make_campaign(db_session)
    v1 = await _brief(db_session, campaign)
    older = await make_candidate(db_session, campaign, email="older@example.com")
    stale = await make_candidate(db_session, campaign, email="stale@example.com")
    current = await make_candidate(db_session, campaign, email="current@example.com")
    await _assess(db_session, stale, v1)
    v2 = await _brief(db_session, campaign, version=2)
    await _assess(db_session, current, v2)
    other = await make_candidate(db_session, await make_campaign(db_session))

    resp = await client.post(f"{V2}/campaigns/{campaign.id}/applications/rescore")

    assert resp.status_code == 202 and resp.json() == {"count": 2}
    assert sorted(_queued(celery_calls)) == sorted([str(older.id), str(stale.id)])
    assert {e[0] for e in await _events(db_session)} == {older.id, stale.id}
    assert other.id not in {e[0] for e in await _events(db_session)}


async def test_rescoring_given_applications_skips_other_campaigns(
    client: AsyncClient, db_session: AsyncSession, celery_calls: CeleryRecorder
) -> None:
    campaign = await make_campaign(db_session)
    v1 = await _brief(db_session, campaign)
    chosen = await make_candidate(db_session, campaign)
    await _assess(db_session, chosen, v1)  # current, but asked for by id
    elsewhere = await make_candidate(db_session, await make_campaign(db_session))

    resp = await client.post(
        f"{V2}/campaigns/{campaign.id}/applications/rescore",
        json={"ids": [str(chosen.id), str(elsewhere.id), str(UNKNOWN_ID)]},
    )

    assert resp.status_code == 202 and resp.json() == {"count": 1}
    assert _queued(celery_calls) == [str(chosen.id)]


async def test_rescoring_an_unknown_campaign_is_not_found(
    client: AsyncClient, celery_calls: CeleryRecorder
) -> None:
    resp = await client.post(f"{V2}/campaigns/{UNKNOWN_ID}/applications/rescore")

    assert resp.status_code == 404 and _queued(celery_calls) == []
