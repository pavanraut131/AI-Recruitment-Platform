"""A campaign's live events over Redis pub/sub: the campaign stream's source (EPIC-01 §6;
EPIC-06-08 §7.9, E8-02).

Workers publish on **one channel per campaign of an agency**,
``agency:<agency id>:campaign:<campaign id>:events`` (:func:`campaign_channel`), and the stream
subscribes to the channel of the campaign it serves, with the caller's agency: a client watching
campaign A never receives, and the API process never even sees, an event of campaign B or of
another agency (B3, E0-21; E2-03).

**Several kinds of event share the channel** (E8-02): ingestion's ``resume_update`` and agents'
``agent_run_update``. A message is a JSON object, the event's data; one of any kind but
:data:`DEFAULT_EVENT` also names its kind in an ``"event"`` key. ``resume_update`` messages are
unchanged since before E8-02 (no ``"event"`` key), so a worker on older code during a deploy
still reaches the stream, and so do the tests that read the channel. Since ingestion may not
import agents, the stream is typed by whoever assembles it (:func:`typed_campaign_event_stream`
takes each kind's schema; ``app.api.v2`` passes both).

**Re-checked (E5-03).** A stream outlives the request that authenticated it, so every ``every``
seconds it awaits the ``recheck`` it was given (the caller's session and the campaign's scope,
read again) and ends when that says no. It waits for messages with a timeout rather than
``listen()``, so the check runs on time on a quiet channel too (sse-starlette's own keep-alive
comment still goes out every 15 s). However it ends (a failed check, the client gone, the server
stopping), the subscription and its Redis connection are released, shielded from the
cancellation that may be ending it.

No module imports here (``platform-independent``): kinds and schemas are passed in.
"""

from __future__ import annotations

import contextlib
import json
import uuid
from collections.abc import AsyncGenerator, Awaitable, Callable, Mapping
from typing import Any, Final

import anyio
import redis
import redis.asyncio as aioredis
import structlog
from pydantic import BaseModel, ValidationError

from app.platform.config import settings

logger = structlog.get_logger()

DEFAULT_EVENT: Final = "resume_update"
"""The kind of a message without an ``"event"`` key: the channel's first kind (EPIC-01)."""
EVENT_KEY: Final = "event"
CONNECTED: Final = "connected"


def campaign_channel(agency_id: uuid.UUID | str, campaign_id: uuid.UUID | str) -> str:
    """The Redis channel carrying one campaign's events, in its agency."""
    return f"agency:{agency_id}:campaign:{campaign_id}:events"


def publish_campaign_event(
    kind: str,
    payload: Mapping[str, Any],
    *,
    agency_id: uuid.UUID | str,
    campaign_id: uuid.UUID | str,
) -> None:
    """Publish an event of ``kind`` to its campaign's channel in its agency (synchronous: called
    from the Celery tasks). The payload is JSON-encoded; ``kind`` goes in it unless it is
    :data:`DEFAULT_EVENT`."""
    message = dict(payload) if kind == DEFAULT_EVENT else {**payload, EVENT_KEY: kind}
    r = redis.Redis.from_url(settings.REDIS_URL)
    r.publish(campaign_channel(agency_id, campaign_id), json.dumps(message, default=str))


Recheck = Callable[[], Awaitable[bool]]
"""Whether a stream may go on: its caller's session and the campaign's scope, read again."""


def _event(raw: str) -> dict[str, str] | None:
    """A channel message as an SSE event ``{"event": kind, "data": json}``, or ``None`` for a
    message that is not a JSON object."""
    try:
        data = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    kind = data.pop(EVENT_KEY, DEFAULT_EVENT)
    return {"event": str(kind), "data": json.dumps(data)}


async def campaign_event_stream(
    agency_id: uuid.UUID, campaign_id: uuid.UUID, *, recheck: Recheck, every: float
) -> AsyncGenerator[dict[str, str], None]:
    """The raw events of a campaign's stream: ``connected`` first, then one event per message
    published on the campaign's channel in the agency, with its kind as the event name. Every
    ``every`` seconds it awaits ``recheck`` and ends when that returns ``False``."""
    channel = campaign_channel(agency_id, campaign_id)
    r = aioredis.Redis.from_url(settings.REDIS_URL, decode_responses=True)
    pubsub = r.pubsub()
    try:
        await pubsub.subscribe(channel)
        yield {"event": CONNECTED, "data": json.dumps({"campaign_id": str(campaign_id)})}

        next_check = anyio.current_time() + every
        while True:
            message = await pubsub.get_message(
                ignore_subscribe_messages=True,
                timeout=max(next_check - anyio.current_time(), 0.0),
            )
            if message is not None and message["type"] == "message":
                event = _event(message["data"])
                if event is not None:
                    yield event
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


EventSchemas = Mapping[str, type[BaseModel]]
"""Each event kind the stream forwards, with the schema its data is validated into."""

Redact = Callable[[str, BaseModel], BaseModel]
"""What the stream sends instead of an event's typed data (its kind, the data): blind review
(E7-08) takes the names out."""


async def typed_campaign_event_stream(
    agency_id: uuid.UUID,
    campaign_id: uuid.UUID,
    schemas: EventSchemas,
    *,
    recheck: Recheck,
    every: float,
    redact: Redact | None = None,
) -> AsyncGenerator[dict[str, str], None]:
    """The ``/api/v2`` stream: :func:`campaign_event_stream`'s events, in order, with each
    event's data validated into its kind's schema and sent with **every** field (absent ones as
    their defaults), through ``redact`` when given. ``connected`` passes as it is. An event of a kind not in ``schemas``, or
    whose data does not validate, is logged and skipped rather than sent malformed.

    Closing this generator closes the raw one too (``aclosing``: ``async for`` alone would leave
    it suspended, for the garbage collector to finalize)."""
    raw = campaign_event_stream(agency_id, campaign_id, recheck=recheck, every=every)
    async with contextlib.aclosing(raw) as events:
        async for event in events:
            if event["event"] == CONNECTED:
                yield event
                continue
            schema = schemas.get(event["event"])
            try:
                if schema is None:
                    raise ValueError(event["event"])
                typed = schema.model_validate_json(event["data"])
            except (ValidationError, ValueError):
                logger.warning(
                    "sse_event_skipped",
                    campaign_id=str(campaign_id),
                    kind=event["event"],
                    data=event["data"],
                )
                continue
            if redact is not None:
                typed = redact(event["event"], typed)
            yield {"event": event["event"], "data": typed.model_dump_json()}
