"""R2: ``python -m app.devtools.seed_demo``, the parts that run without a stack.

The whole run (uploads processed by the workers, stages, ``--if-empty``, ``--reset``) needs the
API, the workers and object storage together, so it is checked on the release stack (README
"Demo data"). Here: the production refusal, signing in like a browser against a mock API, the
wait for the workers, and the database clean-up of ``--reset`` (against the test database).
"""

from __future__ import annotations

import uuid
from collections.abc import Callable

import httpx
import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.devtools import demo_data, seed_demo
from app.devtools.demo_data import DemoPlan, Upload
from app.devtools.seed_demo import ApiSession, DemoFailed, DemoSeeder
from app.modules.hiring.models import Application, Client
from app.modules.talent.models import Person, PersonIdentifier
from app.platform.config import settings
from tests.default_agency import DEFAULT_AGENCY_ID
from tests.factories import make_campaign, make_client

API = "http://localhost:8000/api/v2"


def test_refuses_in_production(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(settings, "APP_ENV", "production")
    with pytest.raises(seed_demo.DemoRefused, match="production"):
        seed_demo.ensure_not_production()
    assert seed_demo.main([]) == 1
    assert "APP_ENV=production" in capsys.readouterr().out


# ── Signing in ───────────────────────────────────────────────
def test_signs_in_like_a_browser_and_keeps_secure_cookies_over_http() -> None:
    """The release stack's cookies are ``Secure`` (``__Host-``) while the script reaches the API
    over plain HTTP inside the stack: they must still be sent, with the session's CSRF token."""
    agency = uuid.uuid4()
    seen: list[httpx.Request] = []

    def api(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        path = request.url.path.removeprefix("/api/v2/")
        if path == "auth/csrf":
            cookie = "__Host-hf_csrf=anon; Path=/; Secure; SameSite=strict"
            return httpx.Response(200, json={"csrf_token": "anon"}, headers={"set-cookie": cookie})
        if path == "auth/login":
            me = {
                "csrf_token": "tok",
                "active_agency": {"id": str(agency), "name": "Default agency"},
            }
            return httpx.Response(
                200,
                json=me,
                headers=[
                    ("set-cookie", "__Host-hf_session=s1; HttpOnly; Path=/; Secure; SameSite=lax"),
                    ("set-cookie", "__Host-hf_csrf=tok; Path=/; Secure; SameSite=strict"),
                ],
            )
        if path == "clients":
            return httpx.Response(201, json={"id": "c1"})
        return httpx.Response(404, json={"detail": "Campaign not found"})

    session = ApiSession.sign_in(
        API, "owner@default.example", "pw", transport=httpx.MockTransport(api)
    )
    assert session.agency_id == agency
    assert session.request("POST", "clients", json={"name": "Harbourline Logistics"}) == {
        "id": "c1"
    }
    with pytest.raises(DemoFailed, match="404 Campaign not found"):
        session.get("campaigns/x")

    csrf, login, create, _ = seen
    assert "X-CSRF-Token" not in csrf.headers
    assert login.headers["X-CSRF-Token"] == "anon"
    assert login.headers["Cookie"] == "__Host-hf_csrf=anon"
    assert create.headers["X-CSRF-Token"] == "tok"
    assert sorted(create.headers["Cookie"].split("; ")) == [
        "__Host-hf_csrf=tok",
        "__Host-hf_session=s1",
    ]
    assert "Origin" not in create.headers


# ── Waiting for the workers ──────────────────────────────────
def _seeder(
    counts: Callable[[list[str]], int], calls: list[str], timeout: float = 60
) -> DemoSeeder:
    """A seeder whose recruiter talks to a mock API where the one campaign's resume counts per
    status filter are ``counts(statuses)``."""

    def api(request: httpx.Request) -> httpx.Response:
        calls.append(f"{request.method} {request.url.path}")
        if request.url.path.endswith("/resumes"):
            return httpx.Response(
                200, json={"items": [], "total": counts(request.url.params.get_list("status"))}
            )
        return httpx.Response(200, json={"queued": 1})

    http = httpx.Client(base_url=f"{API}/", transport=httpx.MockTransport(api))
    session = ApiSession("recruiter@default.example", http, csrf_token="tok")
    spec = demo_data.DEFAULT_AGENCY
    plan = DemoPlan((spec,), (), (Upload("default-00", "default", "backend", wave=1),))
    seeder = DemoSeeder(plan, api_url=API, password="pw", timeout=timeout, log=lambda _: None)
    seeder.agencies = [seed_demo._Agency(spec, session, session, campaigns={"backend": "c1"})]
    return seeder


def test_wait_retries_failed_resumes_then_says_how_many_failed() -> None:
    calls: list[str] = []
    seeder = _seeder(lambda statuses: 1 if "failed" in statuses else 0, calls)
    with pytest.raises(DemoFailed, match="1 resumes failed or hit the AI quota after 2 retries"):
        seeder._wait(seeder.plan.uploads)
    assert calls.count("POST /api/v2/campaigns/c1/resumes/retry-failed") == seed_demo.RETRIES


def test_wait_gives_up_after_the_timeout() -> None:
    calls: list[str] = []
    seeder = _seeder(lambda statuses: 2 if "pending" in statuses else 0, calls, timeout=-1)
    with pytest.raises(
        DemoFailed, match="timed out after .* 2 resumes still pending.*workers running"
    ):
        seeder._wait(seeder.plan.uploads)


def test_wait_returns_once_everything_is_processed() -> None:
    calls: list[str] = []
    _seeder(lambda statuses: 0, calls)._wait([Upload("default-00", "default", "backend", wave=1)])
    assert calls == [
        "GET /api/v2/campaigns/c1/resumes",
        "GET /api/v2/campaigns/c1/resumes",
    ]


# ── --reset in the database ──────────────────────────────────
async def _person(db: AsyncSession, email: str) -> Person:
    person = Person(agency_id=DEFAULT_AGENCY_ID, full_name=email.split("@")[0])
    db.add(person)
    await db.flush()
    db.add(
        PersonIdentifier(
            person_id=person.id,
            kind="email",
            value_normalized=email,
            raw_value=email,
            agency_id=DEFAULT_AGENCY_ID,
        )
    )
    await db.flush()
    return person


async def test_reset_deletes_only_the_demo_people_and_clients_left_over(
    db_session: AsyncSession,
) -> None:
    domain = demo_data.EMAIL_DOMAINS[0]
    left_over = await _person(db_session, f"amara.ashdown@{domain}")
    still_applying = await _person(db_session, f"bram.carrow@{domain}")
    someone_else = await _person(db_session, "asha.rao@gmail.com")
    unused_demo_client = await make_client(db_session, "Harbourline Logistics")
    used_demo_client = await make_client(db_session, "Quillfield Health")
    other_client = await make_client(db_session, "Acme Corp")
    campaign = await make_campaign(db_session, client_id=used_demo_client.id)
    db_session.add(
        Application(
            campaign_id=campaign.id,
            person_id=still_applying.id,
            resume_id=uuid.uuid4(),
            agency_id=DEFAULT_AGENCY_ID,
        )
    )
    await db_session.flush()

    left = await seed_demo.remove_leftovers(
        db_session,
        DEFAULT_AGENCY_ID,
        demo_data.DEFAULT_AGENCY.clients,
        demo_data.EMAIL_DOMAINS,
    )

    assert left == seed_demo.Leftovers(people=1, clients=1)
    people = set((await db_session.scalars(select(Person.id))).all())
    assert left_over.id not in people
    assert {still_applying.id, someone_else.id} <= people
    identifiers = await db_session.scalar(
        select(func.count())
        .select_from(PersonIdentifier)
        .where(PersonIdentifier.person_id == left_over.id)
    )
    assert identifiers == 0
    clients = set((await db_session.scalars(select(Client.id))).all())
    assert unused_demo_client.id not in clients
    assert {used_demo_client.id, other_client.id} <= clients
