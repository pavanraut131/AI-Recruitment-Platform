"""Contract: blind review (E7-08, spec EPIC-07 §4.6, §9.5).

In a blind campaign every response of §9.5's list shows a candidate as "Candidate " and the
first four characters of the application's id, with no email (nor phone and links in the
export), until the user asking reveals the application (``POST .../reveal``, one
``identity_revealed`` event per user): the applications list, its export, search and sort, an
application and an update's answer, Home's items, the uploads list and its live events, and the
agent's suggestions. A campaign that isn't blind shows everyone. The agency's default and its
permission are ``tests/identity/test_me_and_agency.py``'s; the reveal's permission is
``tests/identity/test_permissions.py``'s.
"""

from __future__ import annotations

import csv
import io
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from fakeredis import FakeRedis
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.agents import checkpointer
from app.modules.agents.models import AgentRun, AgentSuggestion
from app.modules.hiring.models import Application, ApplicationEvent, Campaign
from app.modules.ingestion.events import publish_resume_event
from tests.contract_v2.data import V2, counting_statements
from tests.contract_v2.test_uploads import publish_once_connected
from tests.default_agency import DEFAULT_AGENCY_ID
from tests.factories import make_campaign, make_candidate, make_resume
from tests.principals import STAND_IN_USER_ID, acting_as, signed_in_principal
from tests.sse import read_sse

OTHER_USER_ID = uuid.UUID("00000000-0000-4000-8000-00000000b0b0")


def label(application: Application) -> str:
    return f"Candidate {application.id.hex[:4].upper()}"


async def _blind(db: AsyncSession, **fields: Any) -> tuple[Campaign, Application]:
    campaign = await make_campaign(db, title="Blind backend", blind_review=True)
    application = await make_candidate(db, campaign, name="Ada Lovelace", **fields)
    return campaign, application


async def _get(client: AsyncClient, url: str, **params: Any) -> Any:
    resp = await client.get(url, params=params)
    assert resp.status_code == 200, resp.text
    return resp.json()


async def _reveal(client: AsyncClient, application: Application) -> Any:
    resp = await client.post(f"{V2}/applications/{application.id}/reveal")
    assert resp.status_code == 200, resp.text
    return resp.json()


def _hidden(application: Application) -> dict[str, Any]:
    return {
        "id": str(application.person_id),
        "name": label(application),
        "email": None,
        "current_role": "Backend Engineer at Acme Corp",
        "identity_hidden": True,
    }


def _shown(application: Application, name: str = "Ada Lovelace") -> dict[str, Any]:
    return {
        "id": str(application.person_id),
        "name": name,
        "email": "jane.doe@example.com",
        "current_role": "Backend Engineer at Acme Corp",
        "identity_hidden": False,
    }


# ── Applications ──────────────────────────────────────────────
async def test_a_blind_campaigns_list_detail_and_update_hide_who_it_is(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    campaign, application = await _blind(db_session)
    open_campaign = await make_campaign(db_session, title="Open backend")
    named = await make_candidate(db_session, open_campaign, name="Grace Hopper")

    page = await _get(client, f"{V2}/campaigns/{campaign.id}/applications")
    assert [a["person"] for a in page["items"]] == [_hidden(application)]
    detail = await _get(client, f"{V2}/applications/{application.id}")
    assert detail["person"] == _hidden(application)
    resp = await client.patch(
        f"{V2}/applications/{application.id}", json={"notes": "Strong systems answers."}
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["person"] == _hidden(application)

    # A campaign that isn't blind shows everyone.
    page = await _get(client, f"{V2}/campaigns/{open_campaign.id}/applications")
    assert [a["person"] for a in page["items"]] == [_shown(named, "Grace Hopper")]


async def test_the_export_of_a_blind_campaign_has_labels_and_no_contact_details(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    campaign, application = await _blind(db_session)
    resp = await client.get(f"{V2}/campaigns/{campaign.id}/applications/export")
    assert resp.status_code == 200, resp.text
    [row] = list(csv.DictReader(io.StringIO(resp.text)))
    assert (row["Name"], row["Email"], row["Phone"], row["LinkedIn URL"], row["GitHub URL"]) == (
        label(application),
        "",
        "",
        "",
        "",
    )
    assert "Ada" not in resp.text and "janedoe" not in resp.text

    await _reveal(client, application)
    resp = await client.get(f"{V2}/campaigns/{campaign.id}/applications/export")
    [row] = list(csv.DictReader(io.StringIO(resp.text)))
    assert (row["Name"], row["Email"]) == ("Ada Lovelace", "jane.doe@example.com")


async def test_search_and_sort_in_a_blind_campaign_use_labels_not_names(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    campaign = await make_campaign(db_session, blind_review=True)
    ids = [
        uuid.UUID("4f2a0000-0000-4000-8000-000000000001"),
        uuid.UUID("0b770000-0000-4000-8000-000000000002"),
    ]
    ada = await make_candidate(db_session, campaign, id=ids[0], name="Ada Lovelace")
    zed = await make_candidate(db_session, campaign, id=ids[1], name="Zed Adams")
    url = f"{V2}/campaigns/{campaign.id}/applications"

    async def found(**params: Any) -> list[str]:
        return [a["id"] for a in (await _get(client, url, **params))["items"]]

    for q in ("Candidate 4F2A", "candidate 4f2a", "4f2a", "4F"):
        assert await found(q=q) == [str(ada.id)], q
    assert await found(q="Ada") == []  # a name finds nobody: searching must not tell
    assert await found(q="jane.doe@example.com") == []
    assert sorted(await found(q="candidate")) == sorted([str(ada.id), str(zed.id)])  # everyone
    # By label (0B77 before 4F2A), not by name (Ada before Zed).
    assert await found(sort="name") == [str(zed.id), str(ada.id)]


# ── Revealing ─────────────────────────────────────────────────
async def test_show_identity_reveals_to_that_user_once(
    app: FastAPI, client: AsyncClient, db_session: AsyncSession
) -> None:
    campaign, application = await _blind(db_session)

    detail = await _reveal(client, application)
    assert detail["person"] == _shown(application)
    assert "integrity" in detail
    await _reveal(client, application)  # again: already revealed, nothing more recorded
    events = (
        await db_session.scalars(
            select(ApplicationEvent).where(ApplicationEvent.kind == "identity_revealed")
        )
    ).all()
    assert [(e.application_id, e.actor_user_id, e.detail) for e in events] == [
        (application.id, STAND_IN_USER_ID, {})
    ]
    page = await _get(client, f"{V2}/campaigns/{campaign.id}/applications")
    assert [a["person"] for a in page["items"]] == [_shown(application)]
    assert (await _get(client, f"{V2}/applications/{application.id}"))["person"] == _shown(
        application
    )

    # Someone else still sees the label until they reveal it themselves.
    with acting_as(app, signed_in_principal(user_id=OTHER_USER_ID)):
        detail = await _get(client, f"{V2}/applications/{application.id}")
        assert detail["person"] == _hidden(application)


async def test_revealing_needs_a_blind_campaign_in_your_scope(
    app: FastAPI, client: AsyncClient, db_session: AsyncSession
) -> None:
    named = await make_candidate(db_session, await make_campaign(db_session))
    resp = await client.post(f"{V2}/applications/{named.id}/reveal")
    assert resp.status_code == 422
    assert resp.json()["detail"] == "This campaign doesn't use blind review"

    resp = await client.post(f"{V2}/applications/{uuid.uuid4()}/reveal")
    assert resp.status_code == 404

    _, application = await _blind(db_session)
    elsewhere = signed_in_principal(client_ids=frozenset({uuid.uuid4()}))
    with acting_as(app, elsewhere):  # a client they don't have: the same 404
        resp = await client.post(f"{V2}/applications/{application.id}/reveal")
    assert resp.status_code == 404
    assert (
        await db_session.scalar(
            select(ApplicationEvent.id).where(ApplicationEvent.kind == "identity_revealed")
        )
    ) is None


# ── Campaigns ─────────────────────────────────────────────────
async def test_a_campaign_is_blind_as_made_or_as_changed(
    app: FastAPI, client: AsyncClient, db_session: AsyncSession
) -> None:
    body = {"title": "Backend Engineer", "role": "Backend Engineer"}
    resp = await client.post(f"{V2}/campaigns", json=body)
    assert resp.status_code == 201, resp.text
    campaign_id = resp.json()["id"]
    assert resp.json()["blind_review"] is False  # the agency's default: not blind

    resp = await client.patch(f"{V2}/campaigns/{campaign_id}", json={"blind_review": True})
    assert resp.status_code == 200, resp.text
    assert resp.json()["blind_review"] is True
    resp = await client.patch(f"{V2}/campaigns/{campaign_id}", json={"blind_review": None})
    assert resp.status_code == 422

    with acting_as(app, signed_in_principal(blind_review_default=True)):
        resp = await client.post(f"{V2}/campaigns", json=body)
        assert resp.status_code == 201, resp.text
        assert resp.json()["blind_review"] is True
        resp = await client.post(f"{V2}/campaigns", json={**body, "blind_review": False})
        assert resp.json()["blind_review"] is False


# ── Home ──────────────────────────────────────────────────────
def _people(value: Any) -> list[dict[str, Any]]:
    """Every PersonRef anywhere in ``value``."""
    if isinstance(value, dict):
        found = [value] if "identity_hidden" in value else []
        return found + [p for v in value.values() for p in _people(v)]
    if isinstance(value, list):
        return [p for v in value for p in _people(v)]
    return []


async def test_homes_items_of_a_blind_campaign_hide_who_they_are(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    now = datetime.now(UTC)
    campaign, application = await _blind(db_session, created_at=now, updated_at=now)
    offer = await make_candidate(
        db_session,
        campaign,
        name="Asha Rao",
        pipeline_stage="offer",
        stage_changed_at=now - timedelta(days=9),
        created_at=now,
        updated_at=now,
    )
    await make_resume(
        db_session, campaign, status="extracting", original_filename="Grace_Hopper_CV.pdf"
    )

    home = await _get(client, f"{V2}/home")
    people = _people(home)
    assert {p["name"] for p in people} == {label(application), label(offer)}
    assert all(p["identity_hidden"] and p["email"] is None for p in people)
    assert [i["filename"] for i in home["processing"]["items"]] == ["Resume.pdf"]
    assert "Ada" not in str(home) and "Asha" not in str(home) and "Grace" not in str(home)

    await _reveal(client, application)
    names = {p["name"] for p in _people(await _get(client, f"{V2}/home"))}
    assert names == {"Ada Lovelace", label(offer)}


# ── Uploads ───────────────────────────────────────────────────
async def test_a_blind_campaigns_uploads_are_named_resume_pdf(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    campaign = await make_campaign(db_session, blind_review=True)
    resume = await make_resume(db_session, campaign, original_filename="Ada_Lovelace_CV.pdf")
    application = await make_candidate(db_session, campaign, resume, name="Ada Lovelace")
    await make_resume(
        db_session, campaign, status="extracting", original_filename="Grace_Hopper_CV.pdf"
    )
    url = f"{V2}/campaigns/{campaign.id}/resumes"

    items = (await _get(client, url))["items"]
    assert sorted(i["filename"] for i in items) == ["Resume.pdf", "Resume.pdf"]

    await _reveal(client, application)
    items = (await _get(client, url))["items"]
    by_application = {i["application_id"]: i["filename"] for i in items}
    assert by_application == {str(application.id): "Ada_Lovelace_CV.pdf", None: "Resume.pdf"}


async def test_the_uploads_list_costs_one_more_query_only_when_blind(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    named = await make_campaign(db_session)
    blind = await make_campaign(db_session, blind_review=True)
    for campaign in (named, blind):
        await make_candidate(db_session, campaign)
    counts = []
    for campaign in (named, blind):
        with counting_statements(db_session) as statements:
            await _get(client, f"{V2}/campaigns/{campaign.id}/resumes")
        counts.append(len(statements))
    assert counts[1] == counts[0] + 1


async def test_a_blind_campaigns_live_events_carry_no_names(
    app: FastAPI, client: AsyncClient, db_session: AsyncSession, fake_redis: FakeRedis
) -> None:
    campaign = await make_campaign(db_session, blind_review=True)
    rid, application_id = str(uuid.uuid4()), uuid.uuid4()
    publishers: list[Callable[[], None]] = [
        lambda: publish_resume_event(
            rid,
            "extracting",
            {"filename": "Ada_Lovelace_CV.pdf"},
            agency_id=DEFAULT_AGENCY_ID,
            campaign_id=campaign.id,
        ),
        lambda: publish_resume_event(
            rid,
            "done",
            {
                "candidate_name": "Ada Lovelace",
                "score": 82.0,
                "category": "strong_match",
                "filename": "Ada_Lovelace_CV.pdf",
                "person_id": str(uuid.uuid4()),
                "matched_existing": False,
                "application_id": str(application_id),
            },
            agency_id=DEFAULT_AGENCY_ID,
            campaign_id=campaign.id,
        ),
        lambda: publish_resume_event(
            rid,
            "failed",
            {"error": "unreadable"},
            agency_id=DEFAULT_AGENCY_ID,
            campaign_id=campaign.id,
        ),
    ]
    result = await read_sse(
        app,
        f"{V2}/campaigns/{campaign.id}/events",
        count=4,
        on_event=publish_once_connected(publishers),
    )
    data = [e["data"] for e in result.events[1:]]
    assert [(d["status"], d["filename"], d["candidate_name"]) for d in data] == [
        ("extracting", "Resume.pdf", None),
        ("done", "Resume.pdf", f"Candidate {application_id.hex[:4].upper()}"),
        ("failed", None, None),
    ]
    assert data[1]["score"] == 82.0 and data[1]["application_id"] == str(application_id)


# ── The agent's suggestions ───────────────────────────────────
async def _run_with(
    db: AsyncSession, campaign: Campaign, *people: tuple[Application | None, uuid.UUID]
) -> AgentRun:
    run_id = uuid.uuid4()
    run = AgentRun(
        id=run_id,
        agency_id=DEFAULT_AGENCY_ID,
        campaign_id=campaign.id,
        kind="rediscovery",
        status="awaiting_approval",
        thread_id=checkpointer.thread_id(DEFAULT_AGENCY_ID, run_id),
        started_by_user_id=STAND_IN_USER_ID,
    )
    db.add(run)
    await db.flush()
    for rank, (application, person_id) in enumerate(people, start=1):
        db.add(
            AgentSuggestion(
                agency_id=DEFAULT_AGENCY_ID,
                run_id=run.id,
                person_id=person_id,
                rank=rank,
                status="applied" if application else "pending",
                application_id=application.id if application else None,
                verdicts=[],
                met_count=0,
                must_have_count=0,
                outreach_line="Hi Ada, your Go work fits.",
            )
        )
    await db.flush()
    return run


async def test_a_blind_campaigns_suggestions_hide_who_they_are(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    campaign, applied = await _blind(db_session)
    elsewhere = await make_candidate(
        db_session, await make_campaign(db_session), name="Grace Hopper"
    )
    assert applied.person_id is not None and elsewhere.person_id is not None
    run = await _run_with(
        db_session, campaign, (applied, applied.person_id), (None, elsewhere.person_id)
    )

    first, second = (await _get(client, f"{V2}/agent-runs/{run.id}"))["suggestions"]
    assert (first["person"]["name"], first["person"]["identity_hidden"]) == (label(applied), True)
    assert second["person"]["name"] == f"Candidate {elsewhere.person_id.hex[:4].upper()}"
    assert second["person"]["identity_hidden"] is True
    assert first["outreach_line"] is None and second["outreach_line"] is None

    await _reveal(client, applied)
    first, second = (await _get(client, f"{V2}/agent-runs/{run.id}"))["suggestions"]
    assert (first["person"]["name"], first["outreach_line"]) == (
        "Ada Lovelace",
        "Hi Ada, your Go work fits.",
    )
    assert second["person"]["identity_hidden"] is True
