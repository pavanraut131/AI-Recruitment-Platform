"""No N+1 on the v2 list endpoints: the number of SQL statements per request is fixed, the same
for a page of 3 rows as for a page of 30 (and for the aggregates, whatever the data)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.hiring.models import Application, Campaign
from tests.contract_v2.data import V2, add_identifier, applicant, counting_statements
from tests.factories import at, make_campaign, make_resume


@asynccontextmanager
async def _requests(db: AsyncSession) -> AsyncIterator[list[str]]:
    db.expire_all()  # nothing served from the identity map
    with counting_statements(db) as statements:
        yield statements


async def _workspace(db: AsyncSession, n: int) -> str:
    """``n`` campaigns; the first has ``n`` applications (people with an email each) and ``n``
    resumes in progress."""
    campaigns = [await make_campaign(db, title=f"C{i}", created_at=at(i)) for i in range(n)]
    first = campaigns[0]
    for i in range(n):
        application = await applicant(
            db, first, i, score=float(i), category="strong_match", skills=["Python", f"S{i}"]
        )
        await add_identifier(db, application.person_id, "email", f"p{i}@example.com")
        await make_resume(
            db, campaigns[i], original_filename=f"wip{i}.pdf", status="pending", uploaded_at=at(i)
        )
    return str(first.id)


HOME_STATEMENTS = 18

# (path, statements) per endpoint; {c} is the first campaign.
EXPECTED = [
    # campaign page + total, application tallies, resume tallies
    ("/campaigns?page_size=100", 4),
    # campaign exists, total, page, extractions
    ("/campaigns/{c}/applications?page_size=100", 4),
    # + resume ids of the filtered applications, ingestion keeps the matching ones (no count)
    ("/campaigns/{c}/applications?page_size=100&q=applicant&skill=py", 5),
    # campaign exists, (id, resume_id) pairs, names, the page by id, extractions
    ("/campaigns/{c}/applications?page_size=100&sort=name", 5),
    # campaign exists, total, all rows, extractions
    ("/campaigns/{c}/applications/export", 4),
    # campaign exists, total, page, the resumes' applications
    ("/campaigns/{c}/resumes?page_size=100", 4),
    # people total + page, first emails, application activity
    ("/people?page_size=100", 4),
    ("/people?page_size=100&q=example", 4),
    # resume tally, campaign, category rows, stages, buckets, resume ids, skills
    ("/campaigns/{c}/stats", 7),
    # resume tally, campaign counts, category rows, stages, people
    ("/stats", 5),
    # Home v2 (H1): resume activity per campaign and per day (2); active campaigns (3); in
    # progress (2) + their applications (none resolved: 0); review queue, strong matches,
    # stuck, offers waiting, quiet campaigns, strong matches per day, client and campaign
    # exist, the extractions of everyone shown (8); campaign refs; teammate; the flagged resumes
    # (E7-05; their count per campaign is one more, only when some are flagged)
    ("/home", HOME_STATEMENTS),
]


@pytest.mark.parametrize("n", [3, 30])
@pytest.mark.parametrize(("path", "expected"), EXPECTED, ids=[p for p, _ in EXPECTED])
async def test_statements_per_request_do_not_grow_with_rows(
    client: AsyncClient, db_session: AsyncSession, n: int, path: str, expected: int
) -> None:
    campaign_id = await _workspace(db_session, n)
    async with _requests(db_session) as statements:
        resp = await client.get(V2 + path.format(c=campaign_id))
    assert resp.status_code == 200, resp.text
    assert len(statements) == expected, "\n\n".join(statements)


@pytest.mark.parametrize("n", [3, 30])
async def test_home_with_talent_pool_suggestions_is_one_more_statement(
    app: FastAPI, client: AsyncClient, db_session: AsyncSession, n: int
) -> None:
    """E8-07: for a member who decides suggestions, the runs waiting for them are one grouped
    query; their campaigns are looked up with Home's other campaign references."""
    from app.modules.identity.schemas import Feature
    from tests.agents.test_home_suggestions import _run
    from tests.principals import acting_as, signed_in_principal

    await _workspace(db_session, n)
    for campaign in (await db_session.scalars(select(Campaign))).all():
        await _run(db_session, campaign, "awaiting_approval", "pending", "pending")
    rediscovery = frozenset({Feature.semantic_search, Feature.talent_rediscovery})
    with acting_as(app, signed_in_principal(features=rediscovery)):
        async with _requests(db_session) as statements:
            resp = await client.get(f"{V2}/home")
    assert resp.status_code == 200, resp.text
    assert len(resp.json()["attention"]["pool_suggestions"]) == min(n, 10)
    assert len(statements) == HOME_STATEMENTS + 1, "\n\n".join(statements)


async def test_person_profile_is_a_fixed_number_of_queries(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    campaigns = [await make_campaign(db_session, title=f"C{i}") for i in range(5)]
    first = await applicant(db_session, campaigns[0], 0)
    person_id = first.person_id
    await add_identifier(db_session, person_id, "email", "p@example.com")
    for i, campaign in enumerate(campaigns[1:], start=1):
        resume = await make_resume(db_session, campaign, original_filename=f"again{i}.pdf")
        resume.person_id = person_id
        db_session.add(
            Application(agency_id=campaign.agency_id, campaign_id=campaign.id,
                        person_id=person_id, resume_id=resume.id,
                        created_at=at(i), updated_at=at(i))
        )  # fmt: skip
    await db_session.flush()
    async with _requests(db_session) as statements:
        resp = await client.get(f"{V2}/people/{person_id}")
    assert len(resp.json()["applications"]) == 5
    # person, identifiers, conflicts, applications with their campaigns
    assert len(statements) == 4, statements


@pytest.mark.parametrize("n", [3, 30])
async def test_the_team_lists_are_a_fixed_number_of_queries(
    client: AsyncClient, db_session: AsyncSession, n: int
) -> None:
    """E2-07: members (each limited to a client) and open invitations."""
    import uuid
    from datetime import timedelta

    from app.modules.identity.models import Invitation, Membership, MembershipClient, User
    from tests.default_agency import DEFAULT_AGENCY_ID, DEFAULT_CLIENT_ID

    for i in range(n):
        user = User(id=uuid.uuid4(), email=f"m{i}@example.com", display_name=f"M{i}")
        db_session.add(user)
        await db_session.flush()  # no ORM relationship orders the inserts
        membership = Membership(
            id=uuid.uuid4(),
            agency_id=DEFAULT_AGENCY_ID,
            user_id=user.id,
            role="viewer",
            all_clients=False,
        )
        db_session.add(membership)
        await db_session.flush()
        db_session.add(MembershipClient(membership_id=membership.id, client_id=DEFAULT_CLIENT_ID))
        db_session.add(
            Invitation(
                agency_id=DEFAULT_AGENCY_ID,
                email=f"i{i}@example.com",
                role="viewer",
                all_clients=False,
                client_ids=[DEFAULT_CLIENT_ID],
                token_hash=uuid.uuid4().bytes,
                invited_by_user_id=user.id,
                expires_at=at(i) + timedelta(days=7),
            )
        )
    await db_session.flush()
    # total, the page (with each member's client ids, or each invitation's inviter), client names
    for path in ("/team/members?page_size=100", "/team/invitations?page_size=100"):
        async with _requests(db_session) as statements:
            resp = await client.get(V2 + path)
        assert resp.status_code == 200, resp.text
        assert resp.json()["total"] == n
        assert len(statements) == 3, "\n\n".join(statements)


@pytest.mark.parametrize("n", [3, 30])
async def test_home_is_a_fixed_number_of_queries_whatever_it_shows(
    client: AsyncClient, db_session: AsyncSession, n: int
) -> None:
    """H1: every part of Home v2 has something to show (a queue, stuck applications, offers
    waiting, failed resumes and resumes in progress, quiet campaigns), for ``n`` campaigns."""
    stages = ["screened", "phone_call", "technical", "offer", None]
    for i in range(n):
        campaign = await make_campaign(db_session, title=f"C{i}", created_at=at(i))
        await make_resume(
            db_session,
            campaign,
            original_filename=f"bad{i}.pdf",
            status="failed",
            uploaded_at=at(i),
        )
        await make_resume(
            db_session,
            campaign,
            original_filename=f"wip{i}.pdf",
            status="pending",
            uploaded_at=at(i),
        )
        for j, stage in enumerate(stages):
            await applicant(
                db_session,
                campaign,
                i * 10 + j,
                score=float(50 + j),
                category="strong_match" if j % 2 else "moderate_match",
                pipeline_stage=stage,
            )
    async with _requests(db_session) as statements:
        resp = await client.get(f"{V2}/home")
    assert resp.status_code == 200, resp.text
    home = resp.json()
    assert home["ready_for_review"]["total"] == n
    assert home["attention"]["offers_waiting"]["count"] == n
    assert len(home["attention"]["failed_resumes"]) == n
    assert len(statements) == HOME_STATEMENTS, "\n\n".join(statements)


async def test_home_for_a_client_limited_member_adds_only_the_scope_lookups(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """A client-limited scope: ingestion asks hiring for the scope's campaigns, once for the
    resume activity and once for the resumes in progress."""
    import dataclasses

    from app.main import app
    from app.modules.identity.schemas import Role
    from app.platform.tenancy import AccessScope
    from tests.default_agency import DEFAULT_AGENCY_ID, DEFAULT_CLIENT_ID
    from tests.principals import acting_as, signed_in_principal

    await _workspace(db_session, 3)
    limited = dataclasses.replace(
        signed_in_principal(role=Role.recruiter),
        scope=AccessScope(DEFAULT_AGENCY_ID, frozenset({DEFAULT_CLIENT_ID})),
    )
    with acting_as(app, limited):
        async with _requests(db_session) as statements:
            resp = await client.get(f"{V2}/home")
    assert resp.status_code == 200, resp.text
    assert resp.json()["ready_for_review"]["total"] == 3
    assert len(statements) == HOME_STATEMENTS + 2, "\n\n".join(statements)
