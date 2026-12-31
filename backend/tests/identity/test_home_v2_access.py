"""Home v2 (H1) signed in for real: every new part keeps to the caller's clients and agency, and
a new agency's getting-started steps tick off one by one.

The client-limited recruiter and viewer are those of ``test_client_scope.py`` (limited to Acme,
with Globex and General next to it); another agency's rows are in
``tests/tenancy/test_repository_filters.py``. "Now" is frozen at :data:`NOW`.
"""

from __future__ import annotations

import hashlib
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v2 import dashboard
from app.modules.hiring.models import Campaign
from app.modules.identity.models import Invitation, Membership
from app.modules.identity.schemas import Role
from tests.default_agency import DEFAULT_AGENCY_ID
from tests.factories import make_campaign, make_candidate, make_client, make_resume
from tests.identity.conftest import V2, Users, csrf
from tests.identity.test_client_scope import World, _sign_in, _world
from tests.tenancy.conftest import SessionFor, session_for  # noqa: F401

NOW = datetime(2025, 1, 20, 12, 0, tzinfo=UTC)
DAY = timedelta(days=1)


@pytest.fixture
async def world(db_session: AsyncSession) -> World:
    return await _world(db_session)


@pytest.fixture(autouse=True)
def frozen_now(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(dashboard, "utcnow", lambda: NOW)


async def _home(client: AsyncClient, **params: Any) -> dict[str, Any]:
    resp = await client.get(f"{V2}/home", params=params)
    assert resp.status_code == 200, resp.text
    return resp.json()


async def _something_of_everything(db: AsyncSession, campaign: Campaign, tag: str) -> None:
    """For one campaign: an unreviewed possible match, an application stuck in screened, an
    offer waiting, a failed resume, a resume uploaded today; and a quiet campaign of its
    client."""
    await make_candidate(db, campaign, name=f"{tag} possible", score=70.0,
                         category="moderate_match")  # fmt: skip
    await make_candidate(db, campaign, name=f"{tag} stuck", pipeline_stage="screened",
                         stage_changed_at=NOW - 10 * DAY)  # fmt: skip
    await make_candidate(db, campaign, name=f"{tag} offer", pipeline_stage="offer",
                         stage_changed_at=NOW - 6 * DAY)  # fmt: skip
    await make_resume(db, campaign, original_filename=f"{tag}-bad.pdf", status="failed")
    await make_resume(db, campaign, original_filename=f"{tag}-today.pdf", status="pending",
                      uploaded_at=NOW - timedelta(hours=1))  # fmt: skip
    await make_campaign(db, title=f"{tag} quiet", client_id=campaign.client_id,
                        updated_at=NOW - 30 * DAY)  # fmt: skip


def _titles(refs: list[dict[str, Any]]) -> set[str]:
    return {ref["title"] for ref in refs}


@pytest.mark.parametrize("role", [Role.recruiter, Role.viewer], ids=lambda r: r.value)
async def test_home_v2_shows_only_the_scopes_clients(
    users: Users, auth_client: AsyncClient, db_session: AsyncSession, world: World, role: Role
) -> None:
    await _something_of_everything(db_session, world.acme_campaign, "Acme")
    await _something_of_everything(db_session, world.globex_campaign, "Globex")
    await _something_of_everything(db_session, world.general_campaign, "General")
    await _sign_in(users, role, world)

    home = await _home(auth_client)
    names = [item["person"]["name"] for item in home["ready_for_review"]["items"]]
    assert names == ["Jane Doe", "Acme possible"]  # Acme's strong match, then its possible one
    assert home["ready_for_review"]["total"] == 2
    assert all(item["client"]["name"] == "Acme" for item in home["ready_for_review"]["items"])
    attention = home["attention"]
    assert [(f["campaign"]["title"], f["count"]) for f in attention["failed_resumes"]] == [
        ("Acme backend", 1)
    ]
    assert [(s["stage"], s["count"]) for s in attention["stuck"]] == [("screened", 1)]
    assert _titles([c["campaign"] for c in attention["stuck"][0]["campaigns"]]) == {"Acme backend"}
    assert attention["offers_waiting"]["count"] == 1
    assert attention["offers_waiting"]["oldest"]["person"]["name"] == "Acme offer"
    assert _titles(attention["quiet_campaigns"]) == {"Acme quiet"}
    assert home["week"]["days"][-1]["resumes"] == 1  # Acme's upload today
    assert home["processing"]["total"] == 2  # Acme's two pending resumes
    assert home["active_campaigns"][0]["counts"]["by_stage"]["offer"] == 1

    # client_id outside the scope narrows to nothing: never another client's numbers.
    narrowed = await _home(auth_client, client_id=str(world.globex.id))
    assert narrowed["ready_for_review"] == {"total": 0, "items": []}
    assert narrowed["attention"] == {
        "failed_resumes": [],
        "stuck": [],
        "offers_waiting": {"count": 0, "oldest": None},
        "quiet_campaigns": [],
        "pool_suggestions": [],
        "flagged": [],
    }
    assert {d["resumes"] for d in narrowed["week"]["days"]} == {0}
    assert narrowed["processing"]["last_processed_at"] is None
    assert narrowed["onboarding"] == {
        "client": False,
        "campaign": False,
        "resume": False,
        "teammate": False,
    }


async def test_an_owner_sees_every_client_and_client_id_narrows_it(
    users: Users, auth_client: AsyncClient, db_session: AsyncSession, world: World
) -> None:
    for campaign, tag in ((world.acme_campaign, "Acme"), (world.globex_campaign, "Globex")):
        await _something_of_everything(db_session, campaign, tag)
    await _sign_in(users, Role.owner, world, limit=False)

    home = await _home(auth_client)
    assert home["ready_for_review"]["total"] == 3  # Jane at Acme, and the two possible ones
    assert home["attention"]["offers_waiting"]["count"] == 2
    assert _titles(home["attention"]["quiet_campaigns"]) == {
        "Acme quiet",
        "Globex quiet",
        "General ops",  # nothing changed in it since BASE_TIME either
    }
    assert home["week"]["days"][-1]["resumes"] == 2

    globex = await _home(auth_client, client_id=str(world.globex.id))
    assert [i["person"]["name"] for i in globex["ready_for_review"]["items"]] == ["Globex possible"]
    assert globex["attention"]["offers_waiting"]["oldest"]["person"]["name"] == "Globex offer"
    assert [f["campaign"]["title"] for f in globex["attention"]["failed_resumes"]] == [
        "Globex data"
    ]
    assert _titles(globex["attention"]["quiet_campaigns"]) == {"Globex quiet"}
    assert globex["week"]["days"][-1]["resumes"] == 1


# ── Getting started ───────────────────────────────────────────
async def test_a_new_agency_ticks_off_the_getting_started_steps(
    users: Users,
    auth_client: AsyncClient,
    db_session: AsyncSession,
    session_for: SessionFor,  # noqa: F811
) -> None:
    agency = await users.agency("Fresh Talent")
    owner = await users.user("owner@fresh.example", {agency: Role.owner})
    assert (await users.login("owner@fresh.example")).status_code == 200
    steps = {"client": False, "campaign": False, "resume": False, "teammate": False}
    assert (await _home(auth_client))["onboarding"] == steps

    resp = await auth_client.post(f"{V2}/clients", json={"name": "Acme"},
                                  headers=csrf(auth_client))  # fmt: skip
    assert resp.status_code == 201, resp.text
    steps["client"] = True
    assert (await _home(auth_client))["onboarding"] == steps

    resp = await auth_client.post(f"{V2}/campaigns", json={"title": "Backend", "role": "Eng"},
                                  headers=csrf(auth_client))  # fmt: skip
    assert resp.status_code == 201, resp.text
    steps["campaign"] = True
    assert (await _home(auth_client))["onboarding"] == steps

    theirs = session_for(agency)
    campaign = await theirs.get(Campaign, uuid.UUID(resp.json()["id"]))
    assert campaign is not None
    await make_resume(theirs, campaign, status="pending")
    steps["resume"] = True
    assert (await _home(auth_client))["onboarding"] == steps

    # A teammate: an expired invitation is not one, a pending one is ...
    invitation = Invitation(
        agency_id=agency,
        email="teammate@fresh.example",
        role="recruiter",
        all_clients=True,
        client_ids=[],
        token_hash=hashlib.sha256(b"fresh").digest(),
        invited_by_user_id=owner,
        expires_at=datetime.now(UTC) - DAY,  # expiry is the real clock's, as everywhere
    )
    db_session.add(invitation)
    await db_session.flush()
    assert (await _home(auth_client))["onboarding"]["teammate"] is False
    invitation.expires_at = datetime.now(UTC) + DAY
    await db_session.flush()
    steps["teammate"] = True
    assert (await _home(auth_client))["onboarding"] == steps
    # ... and so is a second active member, once the invitation is revoked; a deactivated one
    # is not.
    invitation.revoked_at = datetime.now(UTC)
    await db_session.flush()
    assert (await _home(auth_client))["onboarding"]["teammate"] is False
    second = await users.user("second@fresh.example", {agency: Role.viewer})
    assert (await _home(auth_client))["onboarding"]["teammate"] is True
    member = await db_session.scalar(
        select(Membership).where(Membership.agency_id == agency, Membership.user_id == second)
    )
    assert member is not None
    member.status = "deactivated"
    await db_session.flush()
    assert (await _home(auth_client))["onboarding"]["teammate"] is False


async def test_getting_started_within_the_clients_you_can_see(
    users: Users, auth_client: AsyncClient, db_session: AsyncSession
) -> None:
    """A recruiter limited to a client without campaigns: a client, no campaign yet."""
    empty = await make_client(db_session, "Empty Co")
    email = "recruiter@empty.example"
    user = await users.user(email, {DEFAULT_AGENCY_ID: Role.recruiter})
    await users.limit(user, [empty.id])
    assert (await users.login(email)).status_code == 200
    await make_campaign(db_session, title="General's")  # not theirs
    onboarding = (await _home(auth_client))["onboarding"]
    assert (onboarding["client"], onboarding["campaign"], onboarding["resume"]) == (
        True,
        False,
        False,
    )
