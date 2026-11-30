"""No secrets, tokens, session ids or passwords in logs (spec §6.6, §10; ASVS V7.1.1, V7.1.2).

- uvicorn's access log prints each request line with its query string: under ``/api/v2/auth/``
  (the Google / Microsoft callback's ``code`` and ``state``) the values are redacted
  (``app.platform.logging``, E2-11).
- Signing in, changing the password and signing out log neither the passwords nor the session
  id nor the CSRF token (structlog and the standard ``logging`` records both checked).

The emailed tokens are covered next to the email task (``test_email.py``: the message is hidden
from logs and Flower, on retries too), and the password-reset and invitation flows log email
hashes, never the address (``test_password_reset.py``, ``test_login_logout.py``).
"""

from __future__ import annotations

import logging

import pytest
from httpx import AsyncClient

from app.platform.logging import RedactAccessLogQuery, redact_query
from tests.identity.conftest import CSRF_COOKIE, PASSWORD, SESSION_COOKIE, V2, Users, csrf

CALLBACK = "/api/v2/auth/oidc/google/callback?state=St4te&code=4%2F0Ab-C0de&scope=openid+email"


def _access_record(path_with_query: str) -> logging.LogRecord:
    """A record as uvicorn's HTTP protocols log a request line."""
    return logging.LogRecord(
        name="uvicorn.access",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg='%s - "%s %s HTTP/%s" %d',
        args=("172.18.0.1:5555", "GET", path_with_query, "1.1", 302),
        exc_info=None,
    )


@pytest.mark.parametrize(
    ("path", "logged"),
    [
        (
            CALLBACK,
            "/api/v2/auth/oidc/google/callback?state=[redacted]&code=[redacted]&scope=[redacted]",
        ),
        ("/api/v2/auth/csrf?x", "/api/v2/auth/csrf?x=[redacted]"),
        ("/api/v2/auth/providers", "/api/v2/auth/providers"),
        ("/api/v2/campaigns?page=2&q=ada", "/api/v2/campaigns?page=2&q=ada"),
        ("/health", "/health"),
    ],
)
def test_the_access_log_drops_the_query_values_of_sign_in_paths(path: str, logged: str) -> None:
    assert redact_query(path) == logged
    record = _access_record(path)
    assert RedactAccessLogQuery().filter(record) is True
    assert record.getMessage() == f'172.18.0.1:5555 - "GET {logged} HTTP/1.1" 302'


def test_the_api_installs_the_filter_on_uvicorns_access_log(app: object) -> None:
    """``app.main`` configures logging at import (the ``app`` fixture imports it); a second
    configuration does not add the filter twice. uvicorn's own formatter then prints the
    redacted line."""
    from uvicorn.logging import AccessFormatter

    from app.platform.logging import configure_logging

    configure_logging()
    access = logging.getLogger("uvicorn.access")
    filters = [f for f in access.filters if isinstance(f, RedactAccessLogQuery)]
    assert len(filters) == 1

    record = _access_record(CALLBACK)
    for each in access.filters:
        each.filter(record)  # type: ignore[union-attr]
    line = AccessFormatter(fmt="%(request_line)s", use_colors=False).format(record)
    assert "St4te" not in line and "C0de" not in line
    assert line == (
        "GET /api/v2/auth/oidc/google/callback?state=[redacted]&code=[redacted]&scope=[redacted]"
        " HTTP/1.1"
    )


async def test_signing_in_and_out_logs_no_password_session_id_or_csrf_token(
    users: Users,
    auth_client: AsyncClient,
    capfd: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    new_password = "a brand new passphrase, never logged"
    await users.user("ada@example.com")
    assert (
        await users.login("ada@example.com", "a wrong password, never logged")
    ).status_code == 401
    assert (await users.login("ada@example.com")).status_code == 200
    secrets = {
        "first session": auth_client.cookies.get(SESSION_COOKIE),
        "first csrf": auth_client.cookies.get(CSRF_COOKIE),
    }
    assert (await auth_client.get(f"{V2}/me")).status_code == 200
    resp = await auth_client.post(
        f"{V2}/me/password",
        json={"current_password": PASSWORD, "new_password": new_password},
        headers=csrf(auth_client),
    )
    assert resp.status_code == 204, resp.text
    secrets |= {
        "second session": auth_client.cookies.get(SESSION_COOKIE),
        "second csrf": auth_client.cookies.get(CSRF_COOKIE),
    }
    resp = await auth_client.post(f"{V2}/auth/logout", headers=csrf(auth_client))
    assert resp.status_code == 204

    logged = capfd.readouterr().out + caplog.text
    for name, value in {
        **secrets,
        "password": PASSWORD,
        "wrong password": "a wrong password, never logged",
        "new password": new_password,
    }.items():
        assert value, name
        assert value not in logged, f"the {name} is in the logs"
