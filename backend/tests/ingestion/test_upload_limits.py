"""The upload endpoint's body-parsing limits (S1, ``app.platform.uploads``).

Edges of each limit: at the limit the body is parsed and the endpoint answers as it always has;
one over, the parser refuses it with a 400 before the endpoint runs (nothing stored or queued).
The response bodies are recorded by the contract snapshots (``contract_v2/test_uploads.py``);
this file checks where each limit falls. (Until E2-12 it ran against v1's upload too.)
"""

from __future__ import annotations

from typing import Any

import pytest
from httpx import AsyncClient, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.platform.config import settings
from app.platform.uploads import MAX_FIELD_BYTES, MAX_FORM_FIELDS, UploadRoute
from tests.factories import make_campaign
from tests.fakes import CeleryRecorder, InMemoryStorage

PDF = b"%PDF-1.4\n% limits\n"
UPLOAD_URL = "/api/v2/campaigns/{id}/uploads"
# The endpoint's own "too many files" answer (unchanged by S1).
TOO_MANY_FILES_STATUS = 422


def pdfs(count: int) -> list[tuple[str, tuple[str, bytes, str]]]:
    return [("files", (f"{i}.pdf", PDF + str(i).encode(), "application/pdf")) for i in range(count)]


def detail(resp: Response) -> Any:
    return resp.json()["detail"]


@pytest.fixture
def batch_limit(monkeypatch: pytest.MonkeyPatch) -> int:
    """A small MAX_FILES_PER_BATCH, so the file-count edges need few files (read per request)."""
    monkeypatch.setattr(settings, "MAX_FILES_PER_BATCH", 2)
    return 2


async def _post(client: AsyncClient, db: AsyncSession, **kwargs: Any) -> Response:
    campaign = await make_campaign(db)
    return await client.post(UPLOAD_URL.format(id=campaign.id), **kwargs)


# ── Non-file fields ───────────────────────────────────────────
async def test_non_file_field_at_the_size_limit_is_parsed(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    resp = await _post(client, db_session, data={"note": "x" * MAX_FIELD_BYTES}, files=pdfs(1))
    assert resp.status_code == 202, resp.text


async def test_oversized_non_file_field_is_rejected(
    client: AsyncClient,
    db_session: AsyncSession,
    celery_calls: CeleryRecorder,
    fake_storage: InMemoryStorage,
) -> None:
    resp = await _post(
        client, db_session, data={"note": "x" * (MAX_FIELD_BYTES + 1)}, files=pdfs(1)
    )
    assert (resp.status_code, detail(resp)) == (400, "Part exceeded maximum size of 16KB.")
    assert celery_calls.calls == []
    assert fake_storage.objects == {}


async def test_oversized_urlencoded_field_is_rejected(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    # Starlette < 1.3.1 ignored the limits for urlencoded bodies (GHSA-82w8-qh3p-5jfq).
    resp = await _post(client, db_session, data={"files": "x" * MAX_FIELD_BYTES})
    assert (resp.status_code, detail(resp)) == (400, "Field exceeded maximum size of 16KB.")


async def test_non_file_fields_at_the_count_limit_are_parsed(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    fields = {f"f{i}": "x" for i in range(MAX_FORM_FIELDS)}
    resp = await _post(client, db_session, data=fields, files=pdfs(1))
    assert resp.status_code == 202, resp.text


async def test_too_many_non_file_fields_are_rejected(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    fields = {f"f{i}": "x" for i in range(MAX_FORM_FIELDS + 1)}
    resp = await _post(client, db_session, data=fields, files=pdfs(1))
    assert (resp.status_code, detail(resp)) == (
        400,
        f"Too many fields. Maximum number of fields is {MAX_FORM_FIELDS}.",
    )


# ── Files ─────────────────────────────────────────────────────
async def test_one_file_over_the_batch_limit_reaches_the_endpoint(
    client: AsyncClient, db_session: AsyncSession, batch_limit: int
) -> None:
    resp = await _post(client, db_session, files=pdfs(batch_limit + 1))
    assert (resp.status_code, detail(resp)) == (
        TOO_MANY_FILES_STATUS,
        f"Maximum {batch_limit} files per upload batch",
    )


async def test_more_files_are_rejected_while_parsing(
    client: AsyncClient,
    db_session: AsyncSession,
    batch_limit: int,
    celery_calls: CeleryRecorder,
    fake_storage: InMemoryStorage,
) -> None:
    resp = await _post(client, db_session, files=pdfs(batch_limit + 2))
    assert (resp.status_code, detail(resp)) == (
        400,
        f"Too many files. Maximum number of files is {batch_limit + 1}.",
    )
    assert celery_calls.calls == []
    assert fake_storage.objects == {}


def test_only_form_routes_parse_with_the_limits() -> None:
    """``UploadRoute`` wraps the routes with a form body (the upload) and no others."""
    from app.modules.ingestion import router_v2

    module_router = router_v2.router
    routes = [r for r in module_router.routes if isinstance(r, UploadRoute)]
    wrapped = {r.path for r in routes if r.get_route_handler().__name__ == "parse_form_with_limits"}
    assert wrapped == {UPLOAD_URL.removeprefix("/api/v2").replace("{id}", "{campaign_id}")}
    assert len(routes) == len(module_router.routes) > 1  # the others use the class, unwrapped


# ── The whole body (E5-01, ``app.platform.request_size``) ─────
# A body over MAX_UPLOAD_REQUEST_MB is a 413 problem before it is read: at once with a
# Content-Length, as soon as the count passes the limit without one (chunked).
CHUNK = 64 * 1024


@pytest.fixture
def one_mb_limit(monkeypatch: pytest.MonkeyPatch) -> int:
    monkeypatch.setattr(settings, "MAX_UPLOAD_REQUEST_MB", 1)
    return 1024 * 1024


def _too_large(resp: Response) -> None:
    assert resp.status_code == 413, resp.text
    assert resp.headers["content-type"] == "application/problem+json"
    assert resp.json() == {
        "type": "about:blank",
        "title": "Request Entity Too Large",
        "status": 413,
        "detail": "The request is larger than 1 MB. Send the files in smaller batches.",
    }
    assert resp.headers["cache-control"] == "no-store"  # the API's security headers too


async def test_a_body_with_a_length_over_the_limit_is_refused_unread(
    app: Any, one_mb_limit: int
) -> None:
    """Straight through ASGI: the API answers without ever calling ``receive`` (the campaign
    does not exist: nothing gets that far)."""
    sent: list[dict[str, Any]] = []

    async def receive() -> dict[str, Any]:
        raise AssertionError("the body was read")

    async def send(message: dict[str, Any]) -> None:
        sent.append(message)

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": "/api/v2/campaigns/00000000-0000-0000-0000-000000000000/uploads",
        "raw_path": b"/api/v2/campaigns/00000000-0000-0000-0000-000000000000/uploads",
        "root_path": "",
        "query_string": b"",
        "headers": [
            (b"host", b"test"),
            (b"content-type", b"multipart/form-data; boundary=x"),
            (b"content-length", str(one_mb_limit + 1).encode()),
        ],
        "client": ("127.0.0.1", 1),
        "server": ("test", 80),
    }
    await app(scope, receive, send)
    assert sent[0]["type"] == "http.response.start"
    assert sent[0]["status"] == 413


async def test_an_upload_over_the_limit_is_refused(
    client: AsyncClient,
    db_session: AsyncSession,
    one_mb_limit: int,
    celery_calls: CeleryRecorder,
    fake_storage: InMemoryStorage,
) -> None:
    big = PDF + b"x" * one_mb_limit
    _too_large(
        await _post(client, db_session, files=[("files", ("a.pdf", big, "application/pdf"))])
    )
    assert celery_calls.calls == []
    assert fake_storage.objects == {}
    # Any request: a JSON body too.
    resp = await client.post("/api/v2/campaigns", content=b"{" + b" " * one_mb_limit + b"}")
    _too_large(resp)


async def test_a_chunked_upload_is_cut_off_at_the_limit(
    client: AsyncClient,
    db_session: AsyncSession,
    one_mb_limit: int,
    celery_calls: CeleryRecorder,
    fake_storage: InMemoryStorage,
) -> None:
    """Without a Content-Length the bytes are counted as they are read: the chunks after the
    limit are never pulled from the client."""
    boundary = "hireflow-boundary"
    head = (
        f'--{boundary}\r\nContent-Disposition: form-data; name="files"; filename="a.pdf"\r\n'
        "Content-Type: application/pdf\r\n\r\n"
    ).encode()
    total = 3 * one_mb_limit
    pulled = 0

    async def body() -> Any:
        nonlocal pulled
        yield head + PDF
        for _ in range(total // CHUNK):
            pulled += 1
            yield b"x" * CHUNK
        yield f"\r\n--{boundary}--\r\n".encode()

    campaign = await make_campaign(db_session)
    resp = await client.post(
        UPLOAD_URL.format(id=campaign.id),
        content=body(),
        headers={"content-type": f"multipart/form-data; boundary={boundary}"},
    )
    _too_large(resp)
    assert pulled <= one_mb_limit // CHUNK + 1 < total // CHUNK
    assert celery_calls.calls == []
    assert fake_storage.objects == {}


async def test_a_body_under_the_limit_is_read(
    client: AsyncClient, db_session: AsyncSession, one_mb_limit: int
) -> None:
    almost = PDF + b"x" * (one_mb_limit - 4096)
    resp = await _post(client, db_session, files=[("files", ("a.pdf", almost, "application/pdf"))])
    assert resp.status_code == 202, resp.text
