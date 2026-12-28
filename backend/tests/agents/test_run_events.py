"""``agent_run_update`` on the campaign stream (spec EPIC-06-08 §7.9; E8-02).

The channel moved to ``app.platform.events``: a resume's event is published as before (no
``"event"`` key, so the tests that read the channel are unchanged), an agent's names its kind,
and the ``/api/v2`` stream, assembled in the composition layer, sends both typed. An event of a
kind the stream does not know is skipped, not forwarded.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Callable, Iterator
from typing import Any

import pytest
import redis
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession
from sse_starlette.sse import AppStatus

from app.modules.agents.schemas_v2 import AGENT_RUN_EVENT
from app.modules.ingestion.events import publish_resume_event
from app.modules.ingestion.schemas_v2 import RESUME_EVENT
from app.platform.events import DEFAULT_EVENT, campaign_channel, publish_campaign_event
from tests.default_agency import DEFAULT_AGENCY_ID
from tests.factories import make_campaign
from tests.fakes import FakeRedis
from tests.sse import read_sse


@pytest.fixture(autouse=True)
def _reset_sse_app_status() -> Iterator[None]:
    AppStatus.should_exit_event = None
    yield
    AppStatus.should_exit_event = None


def test_the_resume_event_is_the_channels_default_kind() -> None:
    assert RESUME_EVENT == DEFAULT_EVENT


def test_a_resume_event_is_unchanged_on_the_wire_and_an_agent_event_names_its_kind(
    fake_redis: FakeRedis,
) -> None:
    campaign = uuid.uuid4()
    pubsub = redis.Redis.from_url("redis://fake").pubsub()
    pubsub.subscribe(campaign_channel(DEFAULT_AGENCY_ID, campaign))
    pubsub.get_message()  # the subscription's confirmation

    publish_resume_event("r1", "extracting", agency_id=DEFAULT_AGENCY_ID, campaign_id=campaign)
    publish_campaign_event(
        AGENT_RUN_EVENT, {"run_id": "x"}, agency_id=DEFAULT_AGENCY_ID, campaign_id=campaign
    )
    messages = [json.loads(m["data"]) for m in iter(pubsub.get_message, None)]
    assert messages == [
        {"resume_id": "r1", "status": "extracting"},
        {"run_id": "x", "event": "agent_run_update"},
    ]


async def test_the_stream_sends_agent_run_updates_typed(
    app: FastAPI, client: AsyncClient, db_session: AsyncSession
) -> None:
    campaign = await make_campaign(db_session)
    run_id = str(uuid.uuid4())

    def publish(kind: str, payload: dict[str, Any]) -> Callable[[], None]:
        return lambda: publish_campaign_event(
            kind, payload, agency_id=DEFAULT_AGENCY_ID, campaign_id=campaign.id
        )

    publishers = [
        publish("something_new", {"x": 1}),  # a kind the stream does not know: skipped
        publish(AGENT_RUN_EVENT, {"run_id": run_id, "status": "nonsense"}),  # invalid: skipped
        publish(AGENT_RUN_EVENT, {"run_id": run_id, "status": "running", "step": "find"}),
        publish(DEFAULT_EVENT, {"resume_id": str(uuid.uuid4()), "status": "extracting"}),
    ]

    def on_event(event: dict[str, Any]) -> None:
        if event["event"] == "connected":
            for p in publishers:
                p()

    result = await read_sse(
        app, f"/api/v2/campaigns/{campaign.id}/events", count=3, on_event=on_event
    )
    assert result.status_code == 200
    assert [e["event"] for e in result.events] == ["connected", AGENT_RUN_EVENT, RESUME_EVENT]
    assert result.events[1]["data"] == {
        "run_id": run_id,
        "status": "running",
        "step": "find",
        "round": 0,
        "checked": 0,
        "of": 0,
        "suggestions": 0,
    }
