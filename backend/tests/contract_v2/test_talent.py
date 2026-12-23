"""Contract: GET /api/v2/talent/search (spec EPIC-06-08 §9, E6-04).

The search by meaning and words (``mode: semantic``) with the fake provider's embeddings, the
name and contact search for email- and phone-like queries (``mode: contact``), the 404 for an
agency without ``semantic_search``, validation, the AI provider's failures (502, 503 with
``Retry-After``), and log lines that carry the query's length, never its text.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession
from structlog.testing import capture_logs
from syrupy.assertion import SnapshotAssertion

from app.modules.ai.fake import FakeAIService
from app.modules.ai.service import AIQuotaExceeded
from app.modules.identity.schemas import Feature, Role
from app.modules.talent.models import Person, PersonIdentifier
from tests.contract_v2.data import V2, add_identifier, counting_statements
from tests.default_agency import DEFAULT_AGENCY_ID
from tests.factories import at
from tests.principals import acting_as, signed_in_principal
from tests.snapshot_utils import response_data
from tests.talent.indexing import index, profile

SEARCH = f"{V2}/talent/search"


@pytest.fixture
def search_on(app: FastAPI, client: AsyncClient) -> Iterator[None]:
    """Requests act as an owner of an agency with ``semantic_search`` on."""
    owner = signed_in_principal(features=frozenset({Feature.semantic_search}))
    with acting_as(app, owner):
        yield


async def _pool(db: AsyncSession) -> dict[str, Person]:
    pat = await index(
        db,
        DEFAULT_AGENCY_ID,
        profile(
            "Pat Payments",
            ["Go", "Kafka"],
            "Built payment rails and card issuing services in Go with Kafka streaming.",
        ),
    )
    fran = await index(
        db,
        DEFAULT_AGENCY_ID,
        profile("Fran Front", ["React", "TypeScript"], "Accessible React interfaces."),
    )
    for person, minutes in ((pat, 10), (fran, 20)):
        person.created_at = person.updated_at = at(minutes)
    await add_identifier(db, pat, "email", "pat@payments.example", created_at=at(1))
    db.add(  # as the pipeline stores a phone: E.164, the number as written next to it
        PersonIdentifier(
            agency_id=DEFAULT_AGENCY_ID, person_id=pat.id, kind="phone",
            value_normalized="+919876543210", raw_value="98765 43210", inferred=True,
            created_at=at(2),
        )
    )  # fmt: skip
    await add_identifier(db, fran, "email", "fran@front.example", created_at=at(3))
    await db.flush()
    return {"pat": pat, "fran": fran}


# ── Semantic ──────────────────────────────────────────────────
@pytest.mark.usefixtures("search_on", "fake_ai")
async def test_search_talent(
    client: AsyncClient, db_session: AsyncSession, snapshot: SnapshotAssertion
) -> None:
    await _pool(db_session)
    resp = await client.get(SEARCH, params={"q": "payments Kafka", "limit": 5})
    body = resp.json()
    assert body["mode"] == "semantic"
    assert [hit["person"]["name"] for hit in body["items"]][0] == "Pat Payments"
    assert response_data(resp) == snapshot


@pytest.mark.usefixtures("search_on", "fake_ai")
async def test_search_returns_person_level_data_only(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    await _pool(db_session)
    body = (await client.get(SEARCH, params={"q": "React"})).json()
    for hit in body["items"]:
        assert set(hit) == {"person", "score", "matches"}
        assert set(hit["person"]) == {
            "id", "name", "email", "latest_role", "skills", "years_of_experience",
            "created_at", "updated_at",
        }  # fmt: skip
        for match in hit["matches"]:
            assert set(match) == {"section", "label", "snippet"}


@pytest.mark.usefixtures("search_on", "fake_ai")
async def test_limit(client: AsyncClient, db_session: AsyncSession) -> None:
    await _pool(db_session)
    body = (await client.get(SEARCH, params={"q": "engineer", "limit": 1})).json()
    assert len(body["items"]) == 1


@pytest.mark.parametrize("n", [3, 30])
@pytest.mark.usefixtures("search_on", "fake_ai")
async def test_the_search_is_a_fixed_number_of_queries(
    client: AsyncClient, db_session: AsyncSession, n: int
) -> None:
    for i in range(n):
        person = await index(
            db_session,
            DEFAULT_AGENCY_ID,
            profile(f"Engineer {i}", ["Python"], f"Python services, team {i}."),
        )
        await add_identifier(db_session, person, "email", f"e{i}@example.com")
    db_session.expire_all()  # nothing served from the identity map
    with counting_statements(db_session) as statements:
        body = (await client.get(SEARCH, params={"q": "Python services", "limit": 50})).json()
    assert len(body["items"]) == n
    # hnsw.ef_search, the search, the People, their first emails
    assert len(statements) == 4, "\n\n".join(statements)


@pytest.mark.usefixtures("fake_ai")
async def test_a_client_limited_recruiter_and_a_viewer_get_the_owners_results(
    app: FastAPI, client: AsyncClient, db_session: AsyncSession
) -> None:
    """The search is agency-wide (spec §6.5): the pool is every member's, client limits apply to
    applications, which the search never returns."""
    await _pool(db_session)
    on = frozenset({Feature.semantic_search})
    limited = frozenset({uuid.uuid4()})  # a client with no campaign at all
    principals = [
        signed_in_principal(features=on),
        signed_in_principal(features=on, role=Role.recruiter, client_ids=limited),
        signed_in_principal(features=on, role=Role.viewer, client_ids=limited),
    ]
    bodies = []
    for principal in principals:
        with acting_as(app, principal):
            resp = await client.get(SEARCH, params={"q": "payments Kafka"})
        assert resp.status_code == 200
        bodies.append(resp.json())
    assert bodies[0]["items"]
    assert bodies[1] == bodies[0] == bodies[2]


# ── Contact ───────────────────────────────────────────────────
@pytest.mark.parametrize(
    ("q", "expected"),
    [
        pytest.param("pat@payments.example", ["Pat Payments"], id="email"),
        pytest.param("@front.example", ["Fran Front"], id="email-domain"),
        pytest.param("+91 98765 43210", ["Pat Payments"], id="phone-e164"),
        pytest.param("098765 43210", ["Pat Payments"], id="phone-trunk-zero"),
        pytest.param("98765-43210", ["Pat Payments"], id="phone-digits"),
        pytest.param("11111 22222", [], id="phone-unknown"),
    ],
)
@pytest.mark.usefixtures("search_on")
async def test_contact_queries_use_the_contact_search(
    client: AsyncClient, db_session: AsyncSession, q: str, expected: list[str]
) -> None:
    await _pool(db_session)
    body = (await client.get(SEARCH, params={"q": q})).json()
    assert body["mode"] == "contact"
    assert [hit["person"]["name"] for hit in body["items"]] == expected
    assert all(hit["score"] is None and hit["matches"] == [] for hit in body["items"])


@pytest.mark.usefixtures("search_on")
async def test_a_contact_search_never_calls_the_ai(
    client: AsyncClient, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_call(*_: object) -> None:  # pragma: no cover - fails the test if called
        raise AssertionError("the AI provider was called")

    monkeypatch.setattr("app.modules.ai.service.get_ai_service", no_call)
    await _pool(db_session)
    assert (await client.get(SEARCH, params={"q": "pat@payments.example"})).status_code == 200


# ── Errors ────────────────────────────────────────────────────
async def test_not_found_without_the_feature(
    client: AsyncClient, snapshot: SnapshotAssertion
) -> None:
    resp = await client.get(SEARCH, params={"q": "payments"})  # the client's owner: no flags
    assert resp.status_code == 404
    assert response_data(resp) == snapshot


@pytest.mark.parametrize(
    "params",
    [
        pytest.param({}, id="no-q"),
        pytest.param({"q": "x"}, id="q-too-short"),
        pytest.param({"q": "x" * 201}, id="q-too-long"),
        pytest.param({"q": "payments", "limit": 51}, id="limit-too-high"),
        pytest.param({"q": "payments", "limit": 0}, id="limit-zero"),
    ],
)
@pytest.mark.usefixtures("search_on")
async def test_invalid_queries(
    client: AsyncClient, snapshot: SnapshotAssertion, params: dict[str, object]
) -> None:
    resp = await client.get(SEARCH, params=params)
    assert resp.status_code == 422
    assert response_data(resp) == snapshot


@pytest.mark.parametrize(
    ("error", "status", "retry_after"),
    [
        pytest.param(AIQuotaExceeded("quota", retry_after=12.3), 503, "13", id="quota"),
        pytest.param(AIQuotaExceeded("quota"), 503, "60", id="quota-no-delay"),
        pytest.param(RuntimeError("network"), 502, None, id="provider-error"),
    ],
)
@pytest.mark.usefixtures("search_on")
async def test_the_ai_provider_failing(
    client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    snapshot: SnapshotAssertion,
    error: Exception,
    status: int,
    retry_after: str | None,
) -> None:
    def fail(self: FakeAIService, text: str) -> None:
        raise error

    monkeypatch.setattr("app.platform.config.settings.AI_PROVIDER", "fake")
    monkeypatch.setattr(FakeAIService, "embed_query", fail)
    resp = await client.get(SEARCH, params={"q": "payments"})
    assert resp.status_code == status
    assert resp.headers.get("retry-after") == retry_after
    assert response_data(resp) == snapshot


@pytest.mark.usefixtures("search_on", "fake_ai")
async def test_logs_carry_the_query_length_not_its_text(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    await _pool(db_session)
    with capture_logs() as logs:
        await client.get(SEARCH, params={"q": "payments Kafka"})
        await client.get(SEARCH, params={"q": "pat@payments.example"})
    searches = [line for line in logs if line["event"] == "talent_search"]
    assert [(line["mode"], line["query_length"]) for line in searches] == [
        ("semantic", 14),
        ("contact", 20),
    ]
    assert not [line for line in logs if "payments" in repr(line)]
