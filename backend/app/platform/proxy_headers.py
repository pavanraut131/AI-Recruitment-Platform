"""The client's address and scheme behind proxies (EPIC-05 §4.2; E5-01).

Every proxy in front of the API **appends** the address it received the request from to
``X-Forwarded-For``. The entries it found already there came from the hop before it, and the
left-most ones from the client, which can write anything: a forged header must never choose the
address that keys the rate limits and is recorded in sessions and audit events. So the client's
address is the entry ``TRUSTED_PROXY_HOPS`` places **from the right**: the one the outermost of
our own proxies wrote. ``X-Forwarded-Proto`` is read at the same position (a proxy usually sends
it as a single value, the scheme the browser used).

- ``0`` (the default, development): the headers are ignored; the address is the socket's peer.
- ``1`` (Caddy): ``X-Forwarded-For: forged, 203.0.113.7`` gives ``203.0.113.7``.
- ``2`` (a tunnel or load balancer, then a proxy that appends):
  ``X-Forwarded-For: forged, 203.0.113.7, 10.0.0.2`` gives ``203.0.113.7``.

With fewer entries than hops the left-most is used: every entry then came from one of our proxies
(a request that reached an inner proxy directly). An entry that is not an IP address is ignored
(the peer is kept), and so are the headers of a request without ``X-Forwarded-For``.

**uvicorn's own proxy handling** (``--proxy-headers`` with ``--forwarded-allow-ips='*'``) takes
the *left-most* entry, the client's choice. The release stack runs uvicorn with
``--no-proxy-headers``; the settings refuse ``FORWARDED_ALLOW_IPS=*``; and with
``TRUSTED_PROXY_HOPS`` above 0 this middleware sets ``scope["client"]`` from the header itself,
over whatever uvicorn put there.

Only set ``TRUSTED_PROXY_HOPS`` when nothing reaches the API without passing those proxies: a
client that can connect directly can write the whole header.
"""

from __future__ import annotations

import ipaddress
from typing import Final

from starlette.types import ASGIApp, Receive, Scope, Send

from app.platform.config import settings

FORWARDED_FOR: Final = b"x-forwarded-for"
FORWARDED_PROTO: Final = b"x-forwarded-proto"
_SCHEMES: Final = {"http": ("http", "ws"), "https": ("https", "wss")}


def _entries(headers: list[tuple[bytes, bytes]], name: bytes) -> list[str]:
    """Every comma-separated entry of every ``name`` header line, in order (several lines of
    one header mean the same as one line with their values joined by commas)."""
    values = [value.decode("latin-1") for key, value in headers if key.lower() == name]
    return [entry.strip() for value in values for entry in value.split(",") if entry.strip()]


def _at_hop(entries: list[str], hops: int) -> str | None:
    """The entry ``hops`` places from the right (the left-most if there are fewer)."""
    if not entries:
        return None
    return entries[-min(hops, len(entries))]


def forwarded_client(headers: list[tuple[bytes, bytes]], hops: int) -> str | None:
    """The client address ``X-Forwarded-For`` gives with ``hops`` trusted proxies, or ``None``
    when the headers do not apply (``hops`` 0, no header, or not an IP address there)."""
    if hops <= 0:
        return None
    entry = _at_hop(_entries(headers, FORWARDED_FOR), hops)
    if entry is None:
        return None
    try:
        return str(ipaddress.ip_address(entry))
    except ValueError:
        return None


def forwarded_scheme(headers: list[tuple[bytes, bytes]], hops: int) -> str | None:
    """``http`` or ``https`` from ``X-Forwarded-Proto`` with ``hops`` trusted proxies, else
    ``None``."""
    if hops <= 0:
        return None
    entry = _at_hop(_entries(headers, FORWARDED_PROTO), hops)
    return entry.lower() if entry and entry.lower() in _SCHEMES else None


class ProxyHeadersMiddleware:
    """Sets ``scope["client"]`` and ``scope["scheme"]`` from the forwarded headers, per
    ``TRUSTED_PROXY_HOPS`` (read on each request). Pure ASGI: nothing is buffered."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        hops = settings.TRUSTED_PROXY_HOPS
        if hops > 0 and scope["type"] in ("http", "websocket"):
            headers = scope["headers"]
            client = forwarded_client(headers, hops)
            if client is not None:
                scope["client"] = (client, 0)  # the client's port is not forwarded
            scheme = forwarded_scheme(headers, hops)
            if scheme is not None:
                http, ws = _SCHEMES[scheme]
                scope["scheme"] = ws if scope["type"] == "websocket" else http
        await self.app(scope, receive, send)
