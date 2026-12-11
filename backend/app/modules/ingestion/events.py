"""Resume progress events over Redis pub/sub (the SSE stream's source).

The Celery tasks :func:`publish_resume_event` on **one channel per campaign of an agency**,
``agency:<agency id>:campaign:<campaign id>:events`` (:func:`campaign_channel`), and
:func:`campaign_event_stream` subscribes to the channel of the campaign it streams. A client
watching campaign A therefore never receives, and the API process never even sees, an event of
campaign B (B3, fixed in E0-21; until then every event went to one global channel,
``resume:all_updates``, and every stream forwarded all of them). Before E0-21 the tasks also
published to ``resume:status:<resume id>``, which nothing subscribed to; it was removed.

**Per agency (E2-03, spec §6.3).** The channel names the agency too: the tasks publish with the
agency they carry, and the stream subscribes with the caller's agency, so two agencies never
share a channel, even if a campaign id were reused. Until E2-03 the channel was
``campaign:<campaign id>:events``; an event published on it by a worker that is still running
the old code during a deploy reaches no stream (a progress update is missed, the page catches up
on its next fetch). The frontend never sees channel names.

**Re-checked (E5-03, spec §6.3).** A stream outlives the request that authenticated it, so every
``SSE_RECHECK_SECONDS`` (60) it awaits the ``recheck`` it was given (the caller's session and the
campaign's scope, read again) and ends when that says no. It waits for messages with a timeout
rather than ``listen()``, so the check runs on time on a quiet channel too, between two events
(sse-starlette's own keep-alive comment still goes out every 15 s). However it ends (a failed
check, the client gone, the server stopping), the subscription and its Redis connection are
released, shielded from the cancellation that may be ending it.

The payload is ``{"resume_id": ..., "status": ..., **extra}``; the ``/api/v2`` stream validates
it into ``ResumeEvent`` (:func:`typed_campaign_event_stream`, pinned by
``tests/contract_v2/test_uploads.py``). Since E0-16 the ``done`` event also carries ``person_id``
and ``matched_existing`` (additive; no other event knows the Person yet).
"""

import contextlib
import json
import uuid
from collections.abc import AsyncGenerator, Awaitable, Callable, Mapping
from typing import Any

import anyio
import redis
import redis.asyncio as aioredis
import structlog
from pydantic import ValidationError

from app.modules.ingestion.schemas_v2 import ResumeEvent
from app.platform.config import settings

logger = structlog.get_logger()


def campaign_channel(agency_id: uuid.UUID | str, campaign_id: uuid.UUID | str) -> str:
    """The Redis channel carrying the progress events of one campaign's resumes, in its
    agency."""
    return f"agency:{agency_id}:campaign:{campaign_id}:events"


def publish_resume_event(
    resume_id: str,
    status: str,
    extra: Mapping[str, Any] | None = None,
    *,
    agency_id: uuid.UUID | str,
    campaign_id: uuid.UUID | str,
) -> None:
    """Publish a resume's status change to its campaign's channel in its agency (synchronous:
    called from the Celery tasks)."""
    r = redis.Redis.from_url(settings.REDIS_URL)
    payload = {"resume_id": resume_id, "status": status, **(extra or {})}
    r.publish(campaign_channel(agency_id, campaign_id), json.dumps(payload))


Recheck = Callable[[], Awaitable[bool]]
"""Whether a stream may go on: its caller's session and the campaign's scope, read again."""


async def campaign_event_stream(
    agency_id: uuid.UUID, campaign_id: uuid.UUID, *, recheck: Recheck, every: float
) -> AsyncGenerator[dict[str, str], None]:
    """The raw events of a campaign's stream: ``connected`` first, then a ``resume_update`` per
    event published for one of **this campaign's** resumes (on the agency's channel), as
    published (:func:`typed_campaign_event_stream` validates them). Every ``every`` seconds it
    awaits ``recheck`` and ends when that returns ``False``."""
    channel = campaign_channel(agency_id, campaign_id)
    r = aioredis.Redis.from_url(settings.REDIS_URL, decode_responses=True)
    pubsub = r.pubsub()
    try:
        await pubsub.subscribe(channel)
        yield {"event": "connected", "data": json.dumps({"campaign_id": str(campaign_id)})}

        next_check = anyio.current_time() + every
        while True:
            message = await pubsub.get_message(
                ignore_subscribe_messages=True,
                timeout=max(next_check - anyio.current_time(), 0.0),
            )
            if message is not None and message["type"] == "message":
                yield {"event": "resume_update", "data": json.dumps(json.loads(message["data"]))}
            if anyio.current_time() >= next_check:
                if not await recheck():
                    return
                next_check = anyio.current_time() + every
    finally:
        # Also when the stream is being cancelled (the client left): without the shield, these
        # awaits would be cancelled too and the connection left open.
        with anyio.CancelScope(shield=True):
            # Closing the connection ends the subscription too; unsubscribing first says so at
            # once (and to fakeredis), and may fail if Redis is what went away.
            with contextlib.suppress(redis.RedisError):
                await pubsub.unsubscribe(channel)
            await pubsub.aclose()
            await r.aclose()


async def typed_campaign_event_stream(
    agency_id: uuid.UUID, campaign_id: uuid.UUID, *, recheck: Recheck, every: float
) -> AsyncGenerator[dict[str, str], None]:
    """The ``/api/v2`` stream: the same channel, events, order and re-checks as
    :func:`campaign_event_stream`, with each ``resume_update`` payload validated into
    :class:`~app.modules.ingestion.schemas_v2.ResumeEvent` and sent with **every** field (the
    ones its status does not carry as ``null``). A payload that does not validate (never
    published by the tasks) is logged and skipped rather than sent malformed. ``connected``
    carries ``{"campaign_id": ...}`` as before.

    Closing this generator closes the raw one too (``aclosing``: ``async for`` alone would leave
    it suspended, for the garbage collector to finalize)."""
    raw = campaign_event_stream(agency_id, campaign_id, recheck=recheck, every=every)
    async with contextlib.aclosing(raw) as events:
        async for event in events:
            if event["event"] != "resume_update":
                yield event
                continue
            try:
                typed = ResumeEvent.model_validate_json(event["data"])
            except ValidationError:
                logger.warning(
                    "sse_event_skipped", campaign_id=str(campaign_id), data=event["data"]
                )
                continue
            yield {"event": "resume_update", "data": typed.model_dump_json()}
