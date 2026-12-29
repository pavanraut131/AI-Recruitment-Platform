"""Reading a campaign's brief (E7-02, spec EPIC-07 §5).

A campaign's brief is what its candidates are judged on: the model reads the campaign's role,
description and required skills into must-haves, nice-to-haves and minimum years, setting
aside anything that selects on a protected attribute. It is read when the campaign is created
and whenever its role, description or skills change; each reading is a new version, and an
edit that changes none of the three makes none.

Hiring owns the briefs (``campaign_briefs``) and queues the reading by name
(:data:`app.platform.celery_app.BRIEF_TASK`); this module, in the layer that may call the model
and meter it, does the reading. One campaign's readings are serialised by a lock held for the
transaction, so concurrent callers parse once: the second finds the first's version and stops.

When the model can't be reached after the task's retries, :func:`give_up` marks the brief
``failed`` (scoring keeps the last good version) and, when the campaign has no version at all,
stores the fallback brief built by code, so no upload ever waits on the brief (spec §5.2).
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

from sqlalchemy.orm import Session

from app.modules.ai.service import UsageMeter, get_ai_service, metered
from app.modules.hiring import service as hiring
from app.modules.ingestion.indexing import record_usage

BriefOutcomeKind = Literal["read", "unchanged", "gone"]


@dataclass(frozen=True)
class BriefOutcome:
    kind: BriefOutcomeKind
    version: int | None = None

    def log_fields(self) -> dict[str, object]:
        return {"outcome": self.kind, "version": self.version}


def _model_of(meter: UsageMeter) -> str:
    total = meter.total
    if total.model:
        return total.model
    return meter.records[-1].model if meter.records else "unknown"


def read_brief(
    open_session: Callable[[], Session], campaign_id: uuid.UUID, *, agency_id: uuid.UUID
) -> BriefOutcome:
    """Read the campaign's brief and store it as a new version, unless its newest version was
    already read (not built by code) from the campaign's current role, description and skills.
    ``open_session`` gives a new session bound to ``agency_id``.

    The model is called inside the transaction holding the campaign's brief lock: a second task
    for the same campaign waits, then finds this version. The call takes seconds, and holding
    one connection that long, for one campaign, is what makes "parse once" hold.
    """
    with open_session() as db:
        hiring.lock_campaign_briefs(db, campaign_id)
        source = hiring.get_campaign_source(db, campaign_id)
        if source is None:
            return BriefOutcome("gone")
        latest = hiring.latest_brief(db, campaign_id)
        if latest is not None and latest.source_hash == source.source_hash and not latest.fallback:
            hiring.set_brief_status(db, campaign_id, hiring.BRIEF_READY)
            db.commit()
            return BriefOutcome("unchanged", latest.version)

        with metered() as meter:
            brief = get_ai_service().brief_job(
                source.role, source.description, source.required_skills
            )
        total = meter.total
        stored = hiring.add_brief(
            db,
            campaign_id,
            brief,
            source_hash=source.source_hash,
            model=_model_of(meter),
            prompt_version=total.prompt_version,
            input_tokens=total.input_tokens,
            output_tokens=total.output_tokens,
        )
        hiring.set_brief_status(db, campaign_id, hiring.BRIEF_READY)
        record_usage(db, agency_id, meter)
        db.commit()
        return BriefOutcome("read", stored.version)


def give_up(open_session: Callable[[], Session], campaign_id: uuid.UUID) -> bool:
    """After the last retry: mark the campaign's brief ``failed`` and, when it has no version
    at all, store the fallback brief (every required skill a must-have). Returns whether the
    fallback was stored."""
    with open_session() as db:
        hiring.lock_campaign_briefs(db, campaign_id)
        source = hiring.get_campaign_source(db, campaign_id)
        if source is None:
            return False
        stored = False
        if hiring.latest_brief(db, campaign_id) is None:
            hiring.add_brief(
                db,
                campaign_id,
                hiring.fallback_brief(source),
                source_hash=source.source_hash,
                model=hiring.FALLBACK_MODEL,
            )
            stored = True
        hiring.set_brief_status(db, campaign_id, hiring.BRIEF_FAILED)
        db.commit()
        return stored
