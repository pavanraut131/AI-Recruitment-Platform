"""Contract: a campaign's brief, what its candidates are judged on (E7-02, spec EPIC-07 §4.1,
§5): ``GET`` / ``POST /campaigns/{id}/brief``, and the reading that creating or editing a
campaign queues (``ingestion.read_campaign_brief``, recorded by ``celery_calls``)."""

from __future__ import annotations

from typing import Any

from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.hiring import service as hiring
from app.modules.hiring.models import Campaign, CampaignBrief
from app.platform.celery_app import BRIEF_TASK
from tests.contract_v2.data import UNKNOWN_ID, V2
from tests.default_agency import DEFAULT_AGENCY_ID
from tests.factories import BASE_TIME, make_campaign
from tests.fakes import CeleryRecorder

BRIEF = {
    "role": "Backend Engineer",
    "must_haves": [
        {"id": "m1", "text": "Python", "kind": "skill"},
        {
            "id": "m2",
            "text": "Eligible to work in the UK",
            "kind": "credential",
            "searchable": False,
        },
    ],  # fmt: skip
    "nice_to_haves": [{"id": "n1", "text": "Kafka", "kind": "skill"}],
    "min_years": 5,
    "ignored": [{"text": "Under 30", "attribute": "age"}],
}


async def _store(
    db: AsyncSession, campaign: Campaign, *, model: str = "fake", **fields: Any
) -> None:
    source = hiring.brief_source_hash(campaign.role, campaign.description, campaign.required_skills)
    values = {
        "agency_id": campaign.agency_id,
        "campaign_id": campaign.id,
        "version": 1,
        "brief": BRIEF,
        "source_hash": source,
        "model": model,
        "created_at": BASE_TIME,
    } | fields
    db.add(CampaignBrief(**values))
    await db.flush()


def _queued(celery_calls: CeleryRecorder) -> list[str]:
    return [c.kwargs["campaign_id"] for c in celery_calls.for_task(BRIEF_TASK)]


# ── Creating and editing a campaign ───────────────────────────
async def test_creating_a_campaign_queues_its_brief(
    client: AsyncClient, celery_calls: CeleryRecorder
) -> None:
    created = (await client.post(f"{V2}/campaigns", json={"title": "T", "role": "Dev"})).json()

    [call] = celery_calls.for_task(BRIEF_TASK)
    assert call.kwargs == {"campaign_id": created["id"], "agency_id": str(DEFAULT_AGENCY_ID)}
    brief = (await client.get(f"{V2}/campaigns/{created['id']}/brief")).json()
    assert brief == {
        "status": "reading", "version": None, "updated_at": None, "current": False,
        "fallback": False, "must_haves": [], "nice_to_haves": [], "min_years": None,
        "set_aside": [],
    }  # fmt: skip


async def test_an_edit_of_the_source_queues_a_new_version(
    client: AsyncClient, db_session: AsyncSession, celery_calls: CeleryRecorder
) -> None:
    campaign = await make_campaign(db_session, brief_status="ready")
    await _store(db_session, campaign)

    await client.patch(
        f"{V2}/campaigns/{campaign.id}", json={"title": "Renamed", "status": "closed"}
    )
    assert _queued(celery_calls) == []  # neither role, description nor skills

    await client.patch(f"{V2}/campaigns/{campaign.id}", json={"description": "Go services."})
    assert _queued(celery_calls) == [str(campaign.id)]
    brief = (await client.get(f"{V2}/campaigns/{campaign.id}/brief")).json()
    assert (brief["status"], brief["version"], brief["current"]) == ("reading", 1, False)


async def test_an_edit_back_to_the_read_source_makes_no_version(
    client: AsyncClient, db_session: AsyncSession, celery_calls: CeleryRecorder
) -> None:
    campaign = await make_campaign(db_session, brief_status="ready")
    await _store(db_session, campaign)
    same = {"role": campaign.role, "description": campaign.description,
            "required_skills": list(campaign.required_skills)}  # fmt: skip

    resp = await client.patch(f"{V2}/campaigns/{campaign.id}", json=same)

    assert resp.status_code == 200 and _queued(celery_calls) == []


# ── GET /campaigns/{id}/brief ─────────────────────────────────
async def test_get_brief(client: AsyncClient, db_session: AsyncSession) -> None:
    campaign = await make_campaign(db_session, brief_status="ready")
    await _store(db_session, campaign)

    resp = await client.get(f"{V2}/campaigns/{campaign.id}/brief")

    assert resp.status_code == 200
    assert resp.json() == {
        "status": "ready",
        "version": 1,
        "updated_at": "2025-01-06T09:00:00Z",
        "current": True,
        "fallback": False,
        "must_haves": [
            {"id": "m1", "text": "Python", "kind": "skill", "judged": True},
            {
                "id": "m2",
                "text": "Eligible to work in the UK",
                "kind": "credential",
                "judged": False,
            },
        ],  # fmt: skip
        "nice_to_haves": [{"id": "n1", "text": "Kafka", "kind": "skill", "judged": True}],
        "min_years": 5,
        "set_aside": [{"text": "Under 30", "attribute": "age"}],
    }


async def test_get_brief_of_a_campaign_made_before_briefs(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    campaign = await make_campaign(db_session)
    brief = (await client.get(f"{V2}/campaigns/{campaign.id}/brief")).json()
    assert (brief["status"], brief["version"]) == ("none", None)


async def test_get_brief_of_an_unknown_campaign(client: AsyncClient) -> None:
    resp = await client.get(f"{V2}/campaigns/{UNKNOWN_ID}/brief")
    assert resp.status_code == 404


# ── POST /campaigns/{id}/brief (Retry) ────────────────────────
async def test_retry_after_a_failure_queues_a_reading(
    client: AsyncClient, db_session: AsyncSession, celery_calls: CeleryRecorder
) -> None:
    campaign = await make_campaign(db_session, brief_status="failed")
    await _store(db_session, campaign, model="fallback")

    resp = await client.post(f"{V2}/campaigns/{campaign.id}/brief")

    assert resp.status_code == 202
    body = resp.json()
    assert (body["status"], body["fallback"]) == ("reading", True)
    assert _queued(celery_calls) == [str(campaign.id)]


async def test_retry_of_a_current_brief_changes_nothing(
    client: AsyncClient, db_session: AsyncSession, celery_calls: CeleryRecorder
) -> None:
    campaign = await make_campaign(db_session, brief_status="ready")
    await _store(db_session, campaign)

    resp = await client.post(f"{V2}/campaigns/{campaign.id}/brief")

    assert (resp.status_code, resp.json()["status"]) == (202, "ready")
    assert _queued(celery_calls) == []


async def test_retry_of_a_campaign_made_before_briefs_reads_one(
    client: AsyncClient, db_session: AsyncSession, celery_calls: CeleryRecorder
) -> None:
    campaign = await make_campaign(db_session)
    resp = await client.post(f"{V2}/campaigns/{campaign.id}/brief")
    assert resp.json()["status"] == "reading" and _queued(celery_calls) == [str(campaign.id)]
