"""The client's address behind proxies (EPIC-05 §4.2; E5-01): ``X-Forwarded-For`` read
``TRUSTED_PROXY_HOPS`` entries from the right (``app.platform.proxy_headers``), so a forged header
neither chooses the address in the audit events nor escapes the per-address rate limits, at 0, 1
and 2 hops, and uvicorn's ``--forwarded-allow-ips='*'`` (the left-most entry) cannot bring the
client's choice back."""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware as UvicornProxyHeaders

from app.modules.identity.models import AuditEvent
from app.platform.config import Settings, settings
from app.platform.proxy_headers import forwarded_client, forwarded_scheme
from tests.identity.conftest import Users

# What ASGITransport reports as the socket's peer.
PEER = "127.0.0.1"
FORGED = "198.51.100.66"  # what an attacker writes into the header
CLIENT = "203.0.113.7"  # what the outermost of our proxies saw
TUNNEL = "10.0.0.2"  # an inner proxy's address (the second hop)


def _headers(*values: str, name: bytes = b"x-forwarded-for") -> list[tuple[bytes, bytes]]:
    return [(name, value.encode()) for value in values]


# ── The rule ──────────────────────────────────────────────────
@pytest.mark.parametrize(
    ("hops", "header_lines", "expected"),
    [
        (0, [f"{FORGED}, {CLIENT}"], None),  # 0: the header is ignored
        (1, [CLIENT], CLIENT),
        (1, [f"{FORGED}, {CLIENT}"], CLIENT),
        (1, [f"{FORGED},{FORGED} , {CLIENT}"], CLIENT),
        (2, [f"{FORGED}, {CLIENT}, {TUNNEL}"], CLIENT),
        (2, [f"{CLIENT}, {TUNNEL}"], CLIENT),
        # Fewer entries than hops: all were written by our proxies, the left-most is the client.
        (2, [CLIENT], CLIENT),
        # Several header lines are one list, in order.
        (1, [FORGED, CLIENT], CLIENT),
        (2, [f"{FORGED}, {CLIENT}", TUNNEL], CLIENT),
        (1, ["2001:db8::1"], "2001:db8::1"),
        # Not an address, or no header: the peer stays.
        (1, [f"{FORGED}, unknown"], None),
        (1, [], None),
        (1, [" , "], None),
    ],
)
def test_the_client_is_the_entry_hops_from_the_right(
    hops: int, header_lines: list[str], expected: str | None
) -> None:
    assert forwarded_client(_headers(*header_lines), hops) == expected


def test_the_scheme_is_read_at_the_same_position() -> None:
    proto = b"x-forwarded-proto"
    assert forwarded_scheme(_headers("https", name=proto), 0) is None
    assert forwarded_scheme(_headers("https", name=proto), 1) == "https"
    assert forwarded_scheme(_headers("HTTPS", name=proto), 2) == "https"
    assert forwarded_scheme(_headers("http, https", name=proto), 1) == "https"
    assert forwarded_scheme(_headers("https, http", name=proto), 2) == "https"
    assert forwarded_scheme(_headers("gopher", name=proto), 1) is None
    assert forwarded_scheme([], 1) is None


def test_uvicorn_trusting_every_proxy_is_refused() -> None:
    base = {"AI_PROVIDER": "fake"}
    for value in ("*", "10.0.0.1, *"):
        with pytest.raises(ValidationError, match="FORWARDED_ALLOW_IPS"):
            Settings(**base, FORWARDED_ALLOW_IPS=value)
    assert Settings(**base, FORWARDED_ALLOW_IPS="10.0.0.1").FORWARDED_ALLOW_IPS == "10.0.0.1"
    for hops in (-1, 11):
        with pytest.raises(ValidationError, match="TRUSTED_PROXY_HOPS"):
            Settings(**base, TRUSTED_PROXY_HOPS=hops)


# ── Through the API: audit events and rate limits ─────────────
async def _failed_login_ips(db: AsyncSession) -> list[str | None]:
    db.expire_all()
    rows = await db.execute(
        select(AuditEvent.ip)
        .where(AuditEvent.action == "auth.login_failed")
        .order_by(AuditEvent.id)
    )
    return [None if ip is None else str(ip) for ip in rows.scalars()]


@pytest.mark.parametrize(
    ("hops", "forwarded_for", "recorded"),
    [
        (0, f"{FORGED}, {CLIENT}", PEER),
        (1, f"{FORGED}, {CLIENT}", CLIENT),
        (2, f"{FORGED}, {CLIENT}, {TUNNEL}", CLIENT),
    ],
)
async def test_the_audit_event_records_the_address_our_proxies_saw(
    hops: int,
    forwarded_for: str,
    recorded: str,
    users: Users,
    auth_client: AsyncClient,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "TRUSTED_PROXY_HOPS", hops)
    auth_client.headers["X-Forwarded-For"] = forwarded_for
    await users.user("ada@example.com")
    assert (await users.login("ada@example.com", "a wrong password!")).status_code == 401
    assert await _failed_login_ips(db_session) == [recorded]


@pytest.mark.parametrize(
    ("hops", "real_hop"),
    [(0, None), (1, f"{CLIENT}"), (2, f"{CLIENT}, {TUNNEL}")],
)
async def test_a_forged_header_does_not_escape_the_per_address_limit(
    hops: int,
    real_hop: str | None,
    users: Users,
    auth_client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Each attempt forges another left-most address: the limit still counts them as one
    client's, because the key is the address our proxies wrote (or the peer's at 0 hops)."""
    monkeypatch.setattr(settings, "TRUSTED_PROXY_HOPS", hops)
    monkeypatch.setattr(settings, "LOGIN_MAX_ATTEMPTS_PER_IP", 3)
    await users.user("ada@example.com")

    def forged(i: int) -> str:
        return f"198.51.100.{i}" + (f", {real_hop}" if real_hop else "")

    for i in range(3):  # different emails: only the per-address counter can stop them
        auth_client.headers["X-Forwarded-For"] = forged(i)
        assert (await users.login(f"nobody{i}@example.com")).status_code == 401
    auth_client.headers["X-Forwarded-For"] = forged(99)
    assert (await users.login("ada@example.com")).status_code == 429

    if hops:
        # Another real client (another address at the trusted position) is not limited.
        auth_client.headers["X-Forwarded-For"] = forged(98).replace(CLIENT, "203.0.113.8")
        assert (await users.login("ada@example.com")).status_code == 200


@pytest.fixture
async def behind_uvicorn_trusting_everyone(
    app: FastAPI, auth_client: AsyncClient
) -> AsyncIterator[AsyncClient]:
    """``auth_client``'s app (same database overrides) under uvicorn's own proxy middleware
    with ``--forwarded-allow-ips='*'``, which rewrites the client to the left-most entry."""
    wrapped = UvicornProxyHeaders(app, trusted_hosts="*")
    async with AsyncClient(
        transport=ASGITransport(app=wrapped),
        base_url="http://test",
    ) as client:
        yield client


async def test_uvicorns_left_most_choice_is_overridden(
    users: Users,
    behind_uvicorn_trusting_everyone: AsyncClient,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "TRUSTED_PROXY_HOPS", 1)
    client = behind_uvicorn_trusting_everyone
    client.headers["X-Forwarded-For"] = f"{FORGED}, {CLIENT}"
    await users.user("ada@example.com")
    resp = await users.login("ada@example.com", "a wrong password!", client=client)
    assert resp.status_code == 401
    assert await _failed_login_ips(db_session) == [CLIENT]


async def test_the_forwarded_scheme_reaches_the_origin_check(
    users: Users, auth_client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Behind a TLS-terminating proxy the API's own origin is https (the CSRF Origin check
    compares it), and only when the proxy is trusted."""
    monkeypatch.setattr(settings, "CORS_ORIGINS", "http://elsewhere.example")
    await users.user("ada@example.com")
    auth_client.headers.update({"Origin": "https://test", "X-Forwarded-Proto": "https"})
    monkeypatch.setattr(settings, "TRUSTED_PROXY_HOPS", 0)
    assert (await users.login("ada@example.com")).status_code == 403
    monkeypatch.setattr(settings, "TRUSTED_PROXY_HOPS", 1)
    assert (await users.login("ada@example.com")).status_code == 200
