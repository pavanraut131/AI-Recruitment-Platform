"""Resume progress events: ingestion's ``resume_update`` on the campaign stream.

The channel, the stream and its re-checks moved to :mod:`app.platform.events` in E8-02, when
agents began publishing ``agent_run_update`` on the same channel (spec EPIC-06-08 §7.9). What
stays here is ingestion's own: publishing a resume's status change (:func:`publish_resume_event`,
called by the Celery tasks) and the schema of its data (:data:`RESUME_EVENT_SCHEMAS`).
``resume_update`` is the channel's first kind (``app.platform.events.DEFAULT_EVENT``), so it is
published without an ``"event"`` key.

The history of the channel: one channel per campaign since E0-21 (B3; before that every event
went to one global channel and every stream forwarded all of them), per agency too since E2-03
(``agency:<agency id>:campaign:<campaign id>:events``), streams re-checked since E5-03.

The payload is ``{"resume_id": ..., "status": ..., **extra}`` and unchanged on the wire by E8-02;
the ``/api/v2`` stream validates it into ``ResumeEvent`` (pinned by
``tests/contract_v2/test_uploads.py``). Since E0-16 the ``done`` event also carries ``person_id``
and ``matched_existing``.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from typing import Any, Final

from pydantic import BaseModel

from app.modules.ingestion.schemas_v2 import RESUME_EVENT, ResumeEvent
from app.platform.events import campaign_channel, publish_campaign_event

__all__ = ["RESUME_EVENT", "RESUME_EVENT_SCHEMAS", "campaign_channel", "publish_resume_event"]

RESUME_EVENT_SCHEMAS: Final[Mapping[str, type[BaseModel]]] = {RESUME_EVENT: ResumeEvent}
"""ingestion's events and their schemas, for the typed stream."""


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
    payload = {"resume_id": resume_id, "status": status, **(extra or {})}
    publish_campaign_event(RESUME_EVENT, payload, agency_id=agency_id, campaign_id=campaign_id)
