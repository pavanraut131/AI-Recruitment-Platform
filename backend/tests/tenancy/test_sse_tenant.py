"""An open event stream re-checks its caller (EPIC-02 spec §6.3, §11.2 ``test_sse_tenant``; E5-03).

``GET /campaigns/{id}/events`` authenticates when it opens, and then every
``SSE_RECHECK_SECONDS``: the session is authenticated again and the campaign looked up again in
the scope the caller has now. A sign-out, an idle session, a deactivated membership, a switch to
another agency or a change of client scope each end the stream at the next check. Between checks
the stream holds no database connection.

The tests sign in for real (``auth_client``, ``users``) and run the checks one at a time, when
the test says so (:class:`Checks`): the interval is tiny, and each check waits for its turn, so
a check never runs while the test itself uses the shared test connection. The sessions the
checks open are counted (an instrumented ``check_sessions``);
``test_a_check_holds_a_pooled_connection_only_while_it_runs`` watches a real pool instead.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

import pytest
import pytest_asyncio
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import delete, select, text, update
from sqlalchemy.ext.asyncio import (
    AsyncConnection,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import QueuePool
from sse_starlette.sse import AppStatus

from app.modules.hiring import service as hiring_service
from app.modules.hiring.models import Campaign, Client
from app.modules.identity import service as identity_service
from app.modules.identity.dependencies import LiveSession, check_sessions
from app.modules.identity.models import Membership, MembershipClient, UserSession
from app.modules.identity.schemas import Role
from app.modules.ingestion import service as ingestion_service
from app.modules.ingestion.events import campaign_channel, publish_resume_event
from app.platform.config import settings
from app.platform.tenancy import AccessScope
from tests.conftest import _fastapi_apps
from tests.default_agency import DEFAULT_AGENCY_ID
from tests.factories import make_campaign, make_client
from tests.fakes import FakeRedis
from tests.identity.conftest import SESSION_COOKIE, V2, Users, csrf
from tests.sse import SSEResult, read_sse

TINY_INTERVAL = 0.01
WAIT = 5.0


@pytest.fixture(autouse=True)
def _reset_sse_app_status() -> Iterator[None]:
    # sse-starlette keeps a process-wide anyio.Event bound to the first event loop that used it;
    # each test has its own loop (as in tests/contract_v2/conftest.py).
    AppStatus.should_exit_event = None
    yield
    AppStatus.should_exit_event = None


# ── Checks, one at a time ─────────────────────────────────────
@dataclass
class Checks:
    """The stream's re-checks, each waiting for :meth:`run_one`, with the sessions they open
    counted (``check_sessions``, on the test's connection)."""

    connection: AsyncConnection
    turns: asyncio.Semaphore = field(default_factory=lambda: asyncio.Semaphore(0))
    results: asyncio.Queue[bool] = field(default_factory=asyncio.Queue)
    opened: int = 0
    closed: int = 0

    @property
    def open_now(self) -> int:
        """Check sessions opened and not closed yet: none may stay open between checks."""
        return self.opened - self.closed

    def session(self) -> AsyncSession:
        checks = self

        class CountedSession(AsyncSession):
            async def close(self) -> None:
                await super().close()
                checks.closed += 1  # only once it has really closed

        self.opened += 1
        return CountedSession(
            bind=self.connection, join_transaction_mode="create_savepoint", expire_on_commit=False
        )

    async def run_one(self) -> bool:
        """Let the next check run; whether it let the stream go on."""
        self.turns.release()
        return await asyncio.wait_for(self.results.get(), WAIT)


@pytest_asyncio.fixture
async def checks(
    app: FastAPI, db_connection: AsyncConnection, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[Checks]:
    found = Checks(db_connection)
    monkeypatch.setattr(settings, "SSE_RECHECK_SECONDS", TINY_INTERVAL)
    recheck = ingestion_service._recheck_stream

    async def one_at_a_time(*args: Any) -> bool:
        await found.turns.acquire()
        allowed = await recheck(*args)
        found.results.put_nowait(allowed)
        return allowed

    monkeypatch.setattr(ingestion_service, "_recheck_stream", one_at_a_time)
    apps = _fastapi_apps(app)
    for each in apps:
        each.dependency_overrides[check_sessions] = lambda: found.session
    try:
        yield found
    finally:
        for each in apps:
            each.dependency_overrides.pop(check_sessions, None)


# ── An open stream ────────────────────────────────────────────
@dataclass
class OpenStream:
    task: asyncio.Task[SSEResult]
    arrivals: asyncio.Queue[dict[str, Any]]
    leave: asyncio.Event

    async def next_event(self) -> dict[str, Any]:
        """The next event, once it arrives (the stream must still be open)."""
        arrival = asyncio.ensure_future(self.arrivals.get())
        await asyncio.wait({self.task, arrival}, timeout=WAIT, return_when="FIRST_COMPLETED")
        if not arrival.done():
            arrival.cancel()
            raise AssertionError(self.task.result() if self.task.done() else "no event")
        return arrival.result()

    async def closed(self) -> SSEResult:
        return await asyncio.wait_for(self.task, WAIT)


async def open_stream(app: FastAPI, campaign_id: uuid.UUID, token: str) -> OpenStream:
    """A stream of the campaign with this session cookie, once it is ``connected``."""
    arrivals: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
    leave = asyncio.Event()
    task = asyncio.create_task(
        read_sse(
            app,
            f"{V2}/campaigns/{campaign_id}/events",
            count=100,
            on_event=arrivals.put_nowait,
            headers={"cookie": f"{SESSION_COOKIE}={token}"},
            disconnect=leave,
            max_seconds=3 * WAIT,
        )
    )
    stream = OpenStream(task, arrivals, leave)
    assert (await stream.next_event())["event"] == "connected"
    return stream


async def sign_in(
    users: Users,
    auth_client: AsyncClient,
    role: Role = Role.owner,
    clients: list[uuid.UUID] | None = None,
    memberships: dict[uuid.UUID, Role] | None = None,
) -> tuple[uuid.UUID, str]:
    """A user of the default agency (limited to ``clients`` if given), signed in: their id and
    session cookie."""
    email = f"stream.{uuid.uuid4().hex[:8]}@acme.example"
    user = await users.user(email, memberships or {DEFAULT_AGENCY_ID: role})
    if clients is not None:
        await users.limit(user, clients)
    assert (await users.login(email)).status_code == 200
    token = auth_client.cookies.get(SESSION_COOKIE)
    assert token
    return user, token


Change = Callable[[], Awaitable[None]]


async def closes_at_the_next_check(
    app: FastAPI,
    checks: Checks,
    campaign_id: uuid.UUID,
    token: str,
    change: Change,
    before: Change | None = None,
) -> None:
    """The stream passes a first check, then ``change`` happens, and the next check ends it."""
    stream = await open_stream(app, campaign_id, token)
    if before is not None:
        await before()
    assert await checks.run_one() is True
    assert not stream.task.done()
    assert checks.open_now == 0

    await change()
    assert await checks.run_one() is False

    result = await stream.closed()
    assert result.ended  # the server ended it: the client's reconnect authenticates again
    assert [e["event"] for e in result.events] == ["connected"]
    assert (checks.opened, checks.open_now) == (2, 0)


async def subscribers(fake_redis: FakeRedis, campaign_id: uuid.UUID) -> int:
    channel = campaign_channel(DEFAULT_AGENCY_ID, campaign_id)
    counts: Any = fake_redis.sync_client().pubsub_numsub(channel)
    return int(counts[0][1])


def other_tasks() -> set[asyncio.Task[Any]]:
    return {t for t in asyncio.all_tasks() if t is not asyncio.current_task()}


# ── Tests ─────────────────────────────────────────────────────
async def test_a_valid_session_keeps_its_stream_and_holds_no_connection_between_checks(
    app: FastAPI,
    users: Users,
    auth_client: AsyncClient,
    db_session: AsyncSession,
    checks: Checks,
    fake_redis: FakeRedis,
) -> None:
    campaign = await make_campaign(db_session)
    _, token = await sign_in(users, auth_client)
    stream = await open_stream(app, campaign.id, token)
    assert await subscribers(fake_redis, campaign.id) == 1

    for done in range(1, 4):
        assert await checks.run_one() is True
        # Each check opened one session and closed it before the stream waits again.
        assert (checks.opened, checks.open_now) == (done, 0)
        assert not stream.task.done()

    # Still live: an event published now reaches it (after the check it is waiting for).
    resume_id = str(uuid.uuid4())
    publish_resume_event(
        resume_id,
        "extracting",
        {"filename": "cv.pdf"},
        agency_id=DEFAULT_AGENCY_ID,
        campaign_id=campaign.id,
    )
    assert await checks.run_one() is True
    update_event = await stream.next_event()
    assert update_event["event"] == "resume_update"
    assert update_event["data"]["resume_id"] == resume_id

    # The client leaves while the stream waits for its next check: everything is released.
    stream.leave.set()
    result = await stream.closed()
    assert not result.ended
    assert checks.open_now == 0
    assert await subscribers(fake_redis, campaign.id) == 0
    assert other_tasks() == set()


async def test_signing_out_closes_the_stream(
    app: FastAPI,
    users: Users,
    auth_client: AsyncClient,
    db_session: AsyncSession,
    checks: Checks,
) -> None:
    campaign = await make_campaign(db_session)
    _, token = await sign_in(users, auth_client)

    async def sign_out() -> None:
        resp = await auth_client.post(f"{V2}/auth/logout", headers=csrf(auth_client))
        assert resp.status_code == 204

    await closes_at_the_next_check(app, checks, campaign.id, token, sign_out)


async def test_an_idle_session_closes_the_stream_which_does_not_keep_it_alive(
    app: FastAPI,
    users: Users,
    auth_client: AsyncClient,
    db_session: AsyncSession,
    checks: Checks,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The first check runs an hour before the idle deadline, long after the last request: a
    request then would move the deadline (spec §4.1), a check must not, so the next check, just
    past the deadline, ends the stream."""
    campaign = await make_campaign(db_session)
    user, token = await sign_in(users, auth_client)
    deadline_query = select(UserSession.idle_expires_at, UserSession.last_seen_at).where(
        UserSession.user_id == user
    )
    idle_expires_at, last_seen_at = (await db_session.execute(deadline_query)).one()

    def clock(moment: datetime) -> None:
        monkeypatch.setattr(identity_service, "utcnow", lambda: moment)

    async def an_hour_before_the_deadline() -> None:
        clock(idle_expires_at - timedelta(hours=1))

    async def just_past_the_deadline() -> None:
        assert (await db_session.execute(deadline_query)).one() == (idle_expires_at, last_seen_at)
        clock(idle_expires_at + timedelta(seconds=1))

    await closes_at_the_next_check(
        app, checks, campaign.id, token, just_past_the_deadline, before=an_hour_before_the_deadline
    )


async def test_deactivating_the_membership_closes_the_stream(
    app: FastAPI,
    users: Users,
    auth_client: AsyncClient,
    db_session: AsyncSession,
    checks: Checks,
) -> None:
    campaign = await make_campaign(db_session)
    user, token = await sign_in(users, auth_client, Role.recruiter)

    async def deactivate() -> None:
        await db_session.execute(
            update(Membership)
            .where(Membership.user_id == user, Membership.agency_id == DEFAULT_AGENCY_ID)
            .values(status="deactivated")
        )
        await db_session.flush()

    await closes_at_the_next_check(app, checks, campaign.id, token, deactivate)


async def test_switching_to_another_agency_closes_the_stream(
    app: FastAPI,
    users: Users,
    auth_client: AsyncClient,
    db_session: AsyncSession,
    checks: Checks,
) -> None:
    """The session now acts in another agency (another tab switched it): this stream was
    opened for the first one's campaign."""
    campaign = await make_campaign(db_session)
    northbank = await users.agency()
    _, token = await sign_in(
        users,
        auth_client,
        memberships={DEFAULT_AGENCY_ID: Role.recruiter, northbank: Role.recruiter},
    )

    async def switch_to(agency: uuid.UUID) -> None:
        resp = await auth_client.put(
            f"{V2}/me/active-agency", json={"agency_id": str(agency)}, headers=csrf(auth_client)
        )
        assert resp.status_code == 200, resp.text

    await switch_to(DEFAULT_AGENCY_ID)
    await closes_at_the_next_check(app, checks, campaign.id, token, lambda: switch_to(northbank))


@pytest.mark.parametrize("change", ["access_removed", "campaign_moved"])
async def test_a_campaign_leaving_the_client_scope_closes_the_stream(
    app: FastAPI,
    users: Users,
    auth_client: AsyncClient,
    db_session: AsyncSession,
    checks: Checks,
    change: str,
) -> None:
    """A recruiter limited to Acme watches an Acme campaign: Acme is taken from their access,
    or the campaign is moved to Globex."""
    acme = await make_client(db_session, "Acme")
    globex = await make_client(db_session, "Globex")
    campaign = await make_campaign(db_session, client_id=acme.id)
    user, token = await sign_in(users, auth_client, Role.recruiter, clients=[acme.id])

    async def remove_access() -> None:
        membership_id = await db_session.scalar(
            select(Membership.id).where(
                Membership.user_id == user, Membership.agency_id == DEFAULT_AGENCY_ID
            )
        )
        await db_session.execute(
            delete(MembershipClient).where(MembershipClient.membership_id == membership_id)
        )
        await db_session.flush()

    async def move_campaign() -> None:
        await db_session.execute(
            update(Campaign).where(Campaign.id == campaign.id).values(client_id=globex.id)
        )
        await db_session.flush()

    await closes_at_the_next_check(
        app,
        checks,
        campaign.id,
        token,
        remove_access if change == "access_removed" else move_campaign,
    )
    assert await db_session.get(Client, acme.id) is not None  # only the access changed


async def test_leaving_during_a_check_closes_its_session(
    app: FastAPI,
    users: Users,
    auth_client: AsyncClient,
    db_session: AsyncSession,
    checks: Checks,
    fake_redis: FakeRedis,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The client leaves while a check is reading (here: never finishing): the check's session
    is closed anyway, the subscription released, and no task is left behind."""
    campaign = await make_campaign(db_session)
    _, token = await sign_in(users, auth_client)
    in_check = asyncio.Event()

    async def stuck(self: LiveSession, db: AsyncSession) -> AccessScope | None:
        await db.execute(text("SELECT 1"))
        in_check.set()
        await asyncio.Event().wait()
        raise AssertionError("unreachable")

    monkeypatch.setattr(LiveSession, "scope", stuck)
    stream = await open_stream(app, campaign.id, token)
    checks.turns.release()
    await asyncio.wait_for(in_check.wait(), WAIT)
    assert checks.open_now == 1

    stream.leave.set()
    result = await stream.closed()
    assert not result.ended
    assert (checks.opened, checks.open_now) == (1, 0)
    assert await subscribers(fake_redis, campaign.id) == 0
    assert other_tasks() == set()


async def test_a_check_holds_a_pooled_connection_only_while_it_runs(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch, fake_redis: FakeRedis
) -> None:
    """With the application's kind of session factory (a real pool on the test database): a
    connection is checked out while a check runs, and back in the pool before the stream waits
    for the next one. The caller and the campaign lookup are stand-ins here, since the pool's
    connections cannot see the test's uncommitted rows; the HTTP tests above run the real ones."""
    monkeypatch.setattr(settings, "SSE_RECHECK_SECONDS", TINY_INTERVAL)
    campaign = await make_campaign(db_session)
    engine = create_async_engine(settings.DATABASE_URL, pool_size=2, max_overflow=0)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    assert isinstance(engine.pool, QueuePool)
    pool: QueuePool = engine.pool
    scope = AccessScope(DEFAULT_AGENCY_ID)
    during: list[int] = []
    between: list[int] = []

    class Caller:
        def open(self) -> AsyncSession:
            return sessions()

        async def scope(self, db: AsyncSession) -> AccessScope | None:
            await db.execute(text("SELECT 1"))
            during.append(pool.checkedout())
            await db.commit()
            return scope

    async def campaign_in_scope(
        db: AsyncSession, _: AccessScope, campaign_id: uuid.UUID
    ) -> bool | None:
        # Bound to the agency, in the check's own transaction. Not blind (E7-08), or not found.
        agency = await db.scalar(text("SELECT current_setting('app.agency_id', true)"))
        during.append(pool.checkedout())
        return False if campaign_id == campaign.id and agency == str(DEFAULT_AGENCY_ID) else None

    recheck = ingestion_service._recheck_stream

    async def counted(*args: Any) -> bool:
        allowed = await recheck(*args)
        between.append(pool.checkedout())
        if len(between) == 3:
            publish_resume_event(
                str(uuid.uuid4()),
                "extracting",
                {"filename": "cv.pdf"},
                agency_id=DEFAULT_AGENCY_ID,
                campaign_id=campaign.id,
            )
        return allowed

    stream = await ingestion_service.open_campaign_stream(db_session, scope, campaign.id, Caller())
    # After the opening check, which ran on the request's session.
    monkeypatch.setattr(hiring_service, "campaign_blind_review", campaign_in_scope)
    monkeypatch.setattr(ingestion_service, "_recheck_stream", counted)
    try:
        assert (await anext(stream))["event"] == "connected"
        assert pool.checkedout() == 0
        update_event = await asyncio.wait_for(anext(stream), WAIT)
        assert update_event["event"] == "resume_update"
    finally:
        await stream.aclose()
        await engine.dispose()
    assert during == [1, 1] * 3
    assert between == [0, 0, 0]
    assert await subscribers(fake_redis, campaign.id) == 0
