"""Every ``/api/v2`` route requires a session (spec §5.4, §8.3), except the anonymous auth
endpoints, in every environment: E2-11 removed ``AUTH_REQUIRED`` and its development fallback
owner, and an old ``.env`` that still sets it is ignored. The settings refuse the
development-only values outside development and test, and a wildcard CORS origin anywhere
(spec §10)."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
from fastapi import APIRouter, Depends, FastAPI
from httpx import AsyncClient
from pydantic import ValidationError

from app.platform import auth_cookies, csrf
from app.platform.config import DEV_CHECKPOINT_ENCRYPTION_KEY, Settings, settings
from tests.identity.conftest import V2, problem

PUBLIC = {
    ("get", "/auth/csrf"),
    ("post", "/auth/login"),
    # E2-08: signing in with Google or Microsoft.
    ("get", "/auth/providers"),
    ("post", "/auth/oidc/{provider}/start"),
    ("get", "/auth/oidc/{provider}/callback"),
    # E2-07: by emailed token or address; accepting also works with a session.
    ("post", "/auth/password-reset"),
    ("post", "/auth/password-reset/confirm"),
    ("post", "/auth/invitations/preview"),
    ("post", "/auth/invitations/accept"),
}
UNKNOWN = "00000000-0000-4000-8000-00000000dead"


def _operations() -> list[tuple[str, str, dict[str, Any]]]:
    from app.v2 import v2_app

    document = v2_app.openapi()
    return [
        (method, path, op) for path, ops in document["paths"].items() for method, op in ops.items()
    ]


def _url(path: str) -> str:
    return V2 + re.sub(r"\{[^}]+\}", UNKNOWN, path)


@pytest.mark.parametrize("env", ["development", "test", "production"])
@pytest.mark.parametrize(
    ("method", "path"),
    [(m, p) for m, p, _ in _operations() if (m, p) not in PUBLIC],
)
async def test_every_operation_needs_a_session(
    auth_client: AsyncClient, monkeypatch: pytest.MonkeyPatch, env: str, method: str, path: str
) -> None:
    """Generated from the OpenAPI document, so a new endpoint is covered automatically, in
    every environment: there is no anonymous principal anywhere (E2-11). With a valid
    (anonymous) CSRF token, so the CSRF check passes and the endpoint itself answers 401, before
    it reads the body or the path. Outside development the cookies are ``Secure`` and
    ``__Host-`` prefixed, which the test client would not send over http, so the token's cookie
    goes in the header by hand."""
    monkeypatch.setattr(settings, "APP_ENV", env)
    token = csrf.issue_token(None)
    resp = await auth_client.request(
        method.upper(),
        _url(path),
        json={},
        headers={
            "X-CSRF-Token": token,
            "Cookie": f"{auth_cookies.csrf_cookie_name()}={token}",
        },
    )
    assert resp.status_code == 401, (env, method, path, resp.text)
    assert problem(resp)["detail"] == "Not signed in"


def test_the_document_declares_the_security_of_each_operation() -> None:
    from app.v2 import v2_app

    document = v2_app.openapi()
    schemes = document["components"]["securitySchemes"]
    assert schemes["cookieAuth"] == {
        "type": "apiKey",
        "in": "cookie",
        "name": "__Host-hf_session",
        "description": schemes["cookieAuth"]["description"],
    }
    assert schemes["csrfToken"]["in"] == "header" and schemes["csrfToken"]["name"] == "X-CSRF-Token"
    for method, path, op in _operations():
        unsafe = method in ("post", "put", "patch", "delete")
        if (method, path) in PUBLIC:
            assert op.get("security", []) == ([{"csrfToken": []}] if unsafe else []), path
            continue
        expected = {"cookieAuth": [], **({"csrfToken": []} if unsafe else {})}
        assert op["security"] == [expected], (method, path)
        assert "401" in op["responses"], (method, path)
        if unsafe or not path.startswith("/me"):
            assert "403" in op["responses"], (method, path)


def _app_with(*dependencies: Any) -> FastAPI:
    router = APIRouter()

    @router.get("/open", operation_id="open")
    async def open_route() -> None: ...

    app = FastAPI()
    app.include_router(router, dependencies=[Depends(d) for d in dependencies])
    return app


def test_a_route_without_a_declared_access_is_refused() -> None:
    """Deny by default (spec §5.4, E2-06): a v2 route declares a permission, or is explicitly
    for any signed-in member or public; a session alone is not a declaration."""
    from app.modules.identity.dependencies import (
        Permission,
        any_member,
        current_principal,
        current_session,
        public,
        require_permission,
    )
    from app.v2 import _check_authentication

    refused = {
        "nothing": (),
        "a session alone": (current_principal,),
        "any_member without a session": (any_member,),
        "two kinds": (public, require_permission(Permission.workspace_read)),
        "both markers": (public, any_member, current_session),
    }
    for case, dependencies in refused.items():
        with pytest.raises(RuntimeError, match="declares"):
            _check_authentication(_app_with(*dependencies))
            pytest.fail(case)

    for dependencies in (
        (require_permission(Permission.workspace_read),),
        (require_permission(Permission.workspace_read), require_permission(Permission.team_read)),
        (any_member, current_session),
        (public,),
    ):
        _check_authentication(_app_with(*dependencies))


# ── Settings ──────────────────────────────────────────────────
def _settings(**values: Any) -> Settings:
    return Settings(
        **{
            "AI_PROVIDER": "fake",
            "SECRET_KEY": "s" * 64,
            "EMAIL_BACKEND": "smtp",
            "CHECKPOINT_ENCRYPTION_KEY": "ab" * 32,
            **values,
        }
    )


@pytest.mark.parametrize("env", ["production", "staging", "Production "])
def test_development_only_settings_are_refused_in_deployments(env: str) -> None:
    with pytest.raises(ValidationError, match="SESSION_COOKIE_SECURE=false"):
        _settings(APP_ENV=env, SESSION_COOKIE_SECURE=False)
    for weak in ("change_me", "change_me_in_production_use_openssl_rand_hex_32", "short-key"):
        with pytest.raises(ValidationError, match="SECRET_KEY must be at least 32 bytes"):
            _settings(APP_ENV=env, SECRET_KEY=weak)
    # E2-07: the console email backend logs the links it would send (tokens included).
    with pytest.raises(ValidationError, match="EMAIL_BACKEND=console is allowed only"):
        _settings(APP_ENV=env, EMAIL_BACKEND="console")
    # E8-01: the development checkpoint key encrypts nothing secret.
    with pytest.raises(ValidationError, match="CHECKPOINT_ENCRYPTION_KEY is the development key"):
        _settings(APP_ENV=env, CHECKPOINT_ENCRYPTION_KEY=DEV_CHECKPOINT_ENCRYPTION_KEY)
    good = _settings(APP_ENV=env)
    assert good.session_cookie_secure


@pytest.mark.parametrize("env", ["development", "test"])
def test_development_accepts_them(env: str) -> None:
    dev = _settings(
        APP_ENV=env,
        SESSION_COOKIE_SECURE=False,
        SECRET_KEY="change_me",
        EMAIL_BACKEND="console",
    )
    assert not dev.session_cookie_secure
    assert _settings(
        APP_ENV=env, CHECKPOINT_ENCRYPTION_KEY=DEV_CHECKPOINT_ENCRYPTION_KEY
    ).CHECKPOINT_ENCRYPTION_KEY
    # Unset, cookies are Secure only outside development and test.
    assert _settings(APP_ENV=env).session_cookie_secure is False
    assert _settings(APP_ENV=env, SESSION_COOKIE_SECURE=True).session_cookie_secure


@pytest.mark.parametrize("env", ["development", "production"])
def test_an_old_auth_required_setting_is_ignored(
    env: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A developer's ``.env`` (or environment) written before E2-11 may still say
    ``AUTH_REQUIRED=false``: the settings start anyway and the value has no effect (unknown
    variables are ignored), so nothing acts without a session (the sweep above)."""
    dotenv = tmp_path / ".env"
    dotenv.write_text("APP_ENV=development\nAUTH_REQUIRED=false\n", encoding="utf-8")
    monkeypatch.setenv("AUTH_REQUIRED", "false")
    loaded = _settings(APP_ENV=env, _env_file=dotenv)
    assert "AUTH_REQUIRED" not in Settings.model_fields
    assert not hasattr(loaded, "AUTH_REQUIRED")
    assert "AUTH_REQUIRED" not in loaded.model_dump()


@pytest.mark.parametrize("env", ["development", "test", "production"])
@pytest.mark.parametrize(
    "origins",
    ["*", "http://localhost:3000,*", "https://*.example.com", "null", " NULL , http://a.example"],
)
def test_a_wildcard_cors_origin_is_refused_everywhere(env: str, origins: str) -> None:
    """Spec §4.5, §10: CORS allows credentials, so its origins are explicit (Starlette would
    echo any requesting origin for ``*``, letting every site read signed-in responses)."""
    with pytest.raises(ValidationError, match="CORS_ORIGINS must list explicit origins"):
        _settings(APP_ENV=env, CORS_ORIGINS=origins)
    explicit = _settings(APP_ENV=env, CORS_ORIGINS="https://app.example.com, http://localhost:3000")
    assert explicit.cors_origins_list == ["https://app.example.com", "http://localhost:3000"]


# E5-01: what .env.example gives a laptop must not reach a deployment.
TEMPLATE_URLS = {
    "DATABASE_URL": "postgresql+asyncpg://hireflow_app:hireflow_app_secret@postgres:5432/resumeai",
    "SYNC_DATABASE_URL": "postgresql://hireflow_app:hireflow_app_secret@postgres:5432/resumeai",
    "MIGRATION_DATABASE_URL": (
        "postgresql://hireflow_owner:hireflow_owner_secret@postgres:5432/resumeai"
    ),
}


@pytest.mark.parametrize("env", ["production", "staging"])
def test_the_env_example_values_are_refused_in_deployments(env: str) -> None:
    with pytest.raises(ValidationError, match="DEBUG=true is allowed only"):
        _settings(APP_ENV=env, DEBUG=True)
    for name, url in TEMPLATE_URLS.items():
        with pytest.raises(ValidationError, match=f"{name} use a password from .env.example"):
            _settings(APP_ENV=env, **{name: url})
    with pytest.raises(ValidationError, match="SYNC_DATABASE_URL use a password"):
        _settings(APP_ENV=env, SYNC_DATABASE_URL="postgresql://resumeai:resumeai_secret@db/x")
    # .env.example's SMTP server is the dev stack's mail catcher: only on purpose.
    with pytest.raises(ValidationError, match="SMTP_HOST=mailpit is .env.example's mail catcher"):
        _settings(APP_ENV=env, SMTP_HOST="mailpit")
    assert _settings(APP_ENV=env, SMTP_HOST="mailpit", SMTP_ALLOW_MAIL_CATCHER=True).SMTP_HOST
    assert _settings(APP_ENV=env, SMTP_HOST="smtp.example.com", DEBUG=False).SMTP_HOST
    generated = "postgresql://hireflow_app:9f8e7d6c5b4a@postgres:5432/hireflow"
    assert generated == _settings(APP_ENV=env, SYNC_DATABASE_URL=generated).SYNC_DATABASE_URL


@pytest.mark.parametrize("env", ["development", "test"])
def test_development_keeps_the_env_example_values(env: str) -> None:
    dev = _settings(APP_ENV=env, DEBUG=True, SMTP_HOST="mailpit", **TEMPLATE_URLS)
    assert dev.DEBUG and dev.SMTP_HOST == "mailpit"


def test_pool_sizes_and_the_request_limit_are_settings() -> None:
    tuned = _settings(
        DB_POOL_SIZE=3, DB_MAX_OVERFLOW=0, WORKER_DB_POOL_SIZE=1, WORKER_DB_MAX_OVERFLOW=2
    )
    assert (tuned.DB_POOL_SIZE, tuned.DB_MAX_OVERFLOW) == (3, 0)
    assert (tuned.WORKER_DB_POOL_SIZE, tuned.WORKER_DB_MAX_OVERFLOW) == (1, 2)
    for bad in ({"DB_POOL_SIZE": 0}, {"WORKER_DB_MAX_OVERFLOW": -1}):
        with pytest.raises(ValidationError):
            _settings(**bad)
    # One file of the largest size must fit in a request.
    assert _settings().MAX_UPLOAD_REQUEST_MB == 25
    with pytest.raises(ValidationError, match="MAX_UPLOAD_REQUEST_MB .10. must be larger"):
        _settings(MAX_UPLOAD_REQUEST_MB=10, MAX_FILE_SIZE_MB=10)


def test_the_engines_use_the_pool_settings() -> None:
    from app.modules.identity.tasks import _engine
    from app.modules.ingestion.tasks import sync_engine
    from app.platform.database import engine

    assert (engine.pool.size(), engine.pool._max_overflow) == (  # type: ignore[attr-defined]
        settings.DB_POOL_SIZE,
        settings.DB_MAX_OVERFLOW,
    )
    for worker_engine in (sync_engine, _engine()):
        assert (worker_engine.pool.size(), worker_engine.pool._max_overflow) == (  # type: ignore[attr-defined]
            settings.WORKER_DB_POOL_SIZE,
            settings.WORKER_DB_MAX_OVERFLOW,
        )


def test_secure_cookies_get_the_host_prefix(monkeypatch: pytest.MonkeyPatch) -> None:
    from starlette.responses import Response

    from app.platform import auth_cookies

    monkeypatch.setattr(settings, "SESSION_COOKIE_SECURE", True)
    assert auth_cookies.session_cookie_name() == "__Host-hf_session"
    assert auth_cookies.csrf_cookie_name() == "__Host-hf_csrf"
    from datetime import timedelta

    response = Response()
    auth_cookies.set_session_cookie(response, "token", timedelta(days=7))
    auth_cookies.set_csrf_cookie(response, "csrf")
    session, csrf_cookie = response.headers.getlist("set-cookie")
    assert session.startswith("__Host-hf_session=token;")
    for attribute in ("HttpOnly", "Max-Age=604800", "Path=/", "SameSite=lax", "Secure"):
        assert attribute in session
    assert "Domain" not in session
    assert csrf_cookie.startswith("__Host-hf_csrf=csrf;")
    assert "Secure" in csrf_cookie and "SameSite=strict" in csrf_cookie
    assert "HttpOnly" not in csrf_cookie

    # E2-08: the sign-in flow's cookie (spec §4.3): host-only, Secure, HttpOnly, Lax (the
    # provider's redirect back is a top-level cross-site GET), 10 minutes.
    assert auth_cookies.oidc_cookie_name() == "__Host-hf_oidc"
    response = Response()
    auth_cookies.set_oidc_cookie(response, "sealed", timedelta(minutes=10))
    [flow] = response.headers.getlist("set-cookie")
    assert flow.startswith("__Host-hf_oidc=sealed;")
    for attribute in ("HttpOnly", "Max-Age=600", "Path=/", "SameSite=lax", "Secure"):
        assert attribute in flow
    assert "Domain" not in flow


@pytest.mark.parametrize("env", ["development", "production"])
@pytest.mark.parametrize("key", ["", "abc", "g" * 64, "ab" * 31, "ab" * 33])
def test_the_checkpoint_key_is_32_bytes_of_hex_everywhere(env: str, key: str) -> None:
    """E8-01: a malformed key fails at start-up, not at the first agent run."""
    with pytest.raises(ValidationError, match="CHECKPOINT_ENCRYPTION_KEY must be 64 hex"):
        _settings(APP_ENV=env, CHECKPOINT_ENCRYPTION_KEY=key)
    assert _settings(APP_ENV=env, CHECKPOINT_ENCRYPTION_KEY="AB" * 32).CHECKPOINT_ENCRYPTION_KEY
