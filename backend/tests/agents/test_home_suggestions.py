"""Home's waiting talent-pool suggestions (E8-07): ``GET /home``'s ``attention.pool_suggestions``.

One entry per open campaign whose run awaits approval with undecided suggestions, most pending
first; scoped like the rest of Home (the caller's clients, then ``client_id``); shown only to a
role with ``talent:source`` in an agency with ``talent_rediscovery`` on. The one statement it
adds is counted in ``tests/contract_v2/test_query_counts.py``.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.agents import checkpointer
from app.modules.agents.models import AgentRun, AgentSuggestion
from app.modules.hiring.models import Campaign
from app.modules.identity.schemas import Feature, Role
from tests.default_agency import DEFAULT_AGENCY_ID
from tests.factories import make_campaign, make_client
from tests.principals import STAND_IN_USER_ID, acting_as, signed_in_principal

V2 = "/api/v2"
ON = frozenset({Feature.semantic_search, Feature.talent_rediscovery})


async def _run(db: AsyncSession, campaign: Campaign, status: str, *suggestions: str) -> AgentRun:
    """A run of ``campaign`` in ``status``, with one suggestion per status given."""
    run_id = uuid.uuid4()
    run = AgentRun(
        id=run_id,
        agency_id=DEFAULT_AGENCY_ID,
        campaign_id=campaign.id,
        kind="rediscovery",
        status=status,
        thread_id=checkpointer.thread_id(DEFAULT_AGENCY_ID, run_id),
        started_by_user_id=STAND_IN_USER_ID,
    )
    db.add(run)
    await db.flush()
    for rank, suggestion_status in enumerate(suggestions, start=1):
        db.add(
            AgentSuggestion(agency_id=DEFAULT_AGENCY_ID, run_id=run_id, person_id=uuid.uuid4(),
                            rank=rank, status=suggestion_status, verdicts=[], met_count=0,
                            must_have_count=0)
        )  # fmt: skip
    await db.flush()
    return run


async def _pool(client: AsyncClient, **params: Any) -> list[dict[str, Any]]:
    resp = await client.get(f"{V2}/home", params=params)
    assert resp.status_code == 200, resp.text
    suggestions: list[dict[str, Any]] = resp.json()["attention"]["pool_suggestions"]
    return suggestions


def _summary(pool: list[dict[str, Any]]) -> list[tuple[str, int]]:
    return [(entry["campaign"]["title"], entry["pending"]) for entry in pool]


@pytest.fixture
def as_member(app: FastAPI, client: AsyncClient) -> Iterator[Any]:
    """``as_member(role=…, features=…, client_ids=…)``: the requests inside act as that member."""
    from contextlib import contextmanager

    @contextmanager
    def member(
        role: Role = Role.owner,
        features: frozenset[Feature] = ON,
        client_ids: frozenset[uuid.UUID] | None = None,
    ) -> Iterator[None]:
        principal = signed_in_principal(role=role, features=features, client_ids=client_ids)
        with acting_as(app, principal):
            yield

    return member


async def test_lists_the_open_campaigns_waiting_for_decisions_most_pending_first(
    client: AsyncClient, db_session: AsyncSession, as_member: Any
) -> None:
    go = await make_campaign(db_session, title="Go engineer")
    data = await make_campaign(db_session, title="Data engineer")
    await _run(db_session, go, "awaiting_approval", "pending", "approved", "skipped", "applied")
    data_run = await _run(db_session, data, "awaiting_approval", "pending", "pending")
    # Not listed: every suggestion decided; still searching; finished; a closed campaign.
    decided = await make_campaign(db_session, title="All decided")
    await _run(db_session, decided, "awaiting_approval", "approved", "skipped")
    await _run(db_session, await make_campaign(db_session, title="Searching"), "running")
    await _run(db_session, await make_campaign(db_session, title="Done"), "completed", "pending")
    closed = await make_campaign(db_session, title="Closed", status="closed")
    await _run(db_session, closed, "awaiting_approval", "pending")

    with as_member():
        pool = await _pool(client)

    assert _summary(pool) == [("Data engineer", 2), ("Go engineer", 1)]
    assert pool[0]["run_id"] == str(data_run.id)
    assert pool[0]["campaign"] == {"id": str(data.id), "title": "Data engineer", "status": "active"}


async def test_a_limited_recruiter_sees_only_their_clients_and_client_id_narrows_it(
    client: AsyncClient, db_session: AsyncSession, as_member: Any
) -> None:
    acme, globex = await make_client(db_session, "Acme"), await make_client(db_session, "Globex")
    acme_campaign = await make_campaign(db_session, title="Acme backend", client_id=acme.id)
    globex_campaign = await make_campaign(db_session, title="Globex data", client_id=globex.id)
    await _run(db_session, acme_campaign, "awaiting_approval", "pending")
    await _run(db_session, globex_campaign, "awaiting_approval", "pending", "pending")

    with as_member(role=Role.recruiter, client_ids=frozenset({acme.id})):
        assert _summary(await _pool(client)) == [("Acme backend", 1)]
        # A client outside the scope narrows to nothing, never to its numbers.
        assert await _pool(client, client_id=str(globex.id)) == []
    with as_member():
        assert _summary(await _pool(client)) == [("Globex data", 2), ("Acme backend", 1)]
        assert _summary(await _pool(client, client_id=str(globex.id))) == [("Globex data", 2)]


@pytest.mark.parametrize(
    ("role", "features"),
    [(Role.viewer, ON), (Role.owner, frozenset({Feature.semantic_search})), (Role.owner, ON)],
    ids=["viewer", "flag-off", "nothing-waiting"],
)
async def test_empty_without_talent_source_without_the_flag_or_with_nothing_waiting(
    client: AsyncClient,
    db_session: AsyncSession,
    as_member: Any,
    role: Role,
    features: frozenset[Feature],
) -> None:
    campaign = await make_campaign(db_session, title="Go engineer")
    if role is not Role.owner or features != ON:
        await _run(db_session, campaign, "awaiting_approval", "pending")
    with as_member(role=role, features=features):
        assert await _pool(client) == []
