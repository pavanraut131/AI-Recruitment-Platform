"""A cap on the size of a request body (EPIC-05 §4.2; E5-01).

Every host in front of the API caps a request body: Cloudflare's free plan at 100 MB, Cloud Run
at 32 MiB. The API caps it lower, at ``MAX_UPLOAD_REQUEST_MB`` (25 MB), so one frontend build
works behind all of them: it sends a large drop of resumes in batches under that size, and a body
over it is answered **413** (problem details) by the API, the same everywhere.

The body is refused **before it is read**:

- with ``Content-Length`` over the limit, at once, without reading a byte (a client that sent
  ``Expect: 100-continue`` never sends the body);
- without one (``Transfer-Encoding: chunked``), while it is read: the bytes are counted as the
  application receives them, and the first chunk past the limit raises :class:`BodyTooLarge`
  (a 413 ``HTTPException``) instead of reaching it. The upload route's form parser lets it
  through (``app.platform.uploads``), FastAPI re-raises it, and the problem handlers answer 413.
  Nothing past the limit is buffered or spooled.
"""

from __future__ import annotations

from typing import Final

from starlette.exceptions import HTTPException
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.platform.config import settings
from app.platform.problems import problem_response

MB: Final = 1024 * 1024


def max_body_bytes() -> int:
    """The largest body accepted, in bytes (read from the settings on each request)."""
    return settings.MAX_UPLOAD_REQUEST_MB * MB


def too_large_detail() -> str:
    return (
        f"The request is larger than {settings.MAX_UPLOAD_REQUEST_MB} MB. "
        "Send the files in smaller batches."
    )


class BodyTooLarge(HTTPException):
    """The request body passed ``MAX_UPLOAD_REQUEST_MB`` while it was read."""

    def __init__(self) -> None:
        super().__init__(413, too_large_detail())


def _content_length(scope: Scope) -> int | None:
    for key, value in scope["headers"]:
        if key.lower() == b"content-length":
            try:
                return int(value)
            except ValueError:
                return None  # the server refuses a malformed length itself
    return None


class RequestSizeLimitMiddleware:
    """Answers 413 to a body over ``MAX_UPLOAD_REQUEST_MB`` (see the module docstring). Pure
    ASGI: the body streams through untouched below the limit."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        limit = max_body_bytes()
        length = _content_length(scope)
        if length is not None and length > limit:
            await problem_response(413, too_large_detail())(scope, receive, send)
            return

        received = 0
        started = False

        async def counted_receive() -> Message:
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > limit:
                    raise BodyTooLarge()
            return message

        async def tracked_send(message: Message) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
            await send(message)

        try:
            await self.app(scope, counted_receive, tracked_send)
        except BodyTooLarge:
            # Escaped the application's handlers (e.g. read outside a route): answer here.
            if started:
                raise
            await problem_response(413, too_large_detail())(scope, receive, send)
