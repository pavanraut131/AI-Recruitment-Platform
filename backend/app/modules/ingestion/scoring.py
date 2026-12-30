"""Scoring a resume against its campaign's brief (E7-03, spec EPIC-07 §6).

The upload task (``tasks.process_candidate_ai``), the rescore task and the seeds score the same
way:

1. **The brief** (:func:`brief_for_scoring`, spec §5.2): the campaign's current brief. When it
   has none read from its current role, description and skills, the brief is read here first,
   under the campaign's brief lock, so concurrent uploads read it once and none is scored
   against a version about to be replaced. If reading fails (not for quota: that is retried
   like any quota error), scoring stops waiting and uses the newest version, else the fallback
   built by code: no upload fails because of the brief.
2. **The passages** (:func:`passages`): the resume's chunks built by ``talent`` in scoring mode,
   with nothing that identifies the person: no name, contact details or links, no dates in
   education entries, no sentence stating a protected attribute or an address, and no summary.
3. **The verdicts:** ``ai.assess_candidate`` on the passages, metered.
4. **The check:** every quote must be in the passage it names **and in the resume's text**
   (``ai.service.verify_evidence`` with ``source``).
5. **The score:** ``hiring.compute_score`` from the verified verdicts and the years.

The result is a ``hiring.NewAssessment`` for the caller to store, and the meter of the scoring
call for ``ai_usage_daily``.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass

import structlog
from sqlalchemy.orm import Session

from app.modules.ai.schemas import ChunkInput, Passage
from app.modules.ai.service import (
    AIQuotaExceeded,
    AIService,
    UsageMeter,
    get_ai_service,
    metered,
    states_personal_detail,
    verify_evidence,
)
from app.modules.hiring import service as hiring
from app.modules.ingestion import briefs
from app.modules.talent import service as talent_service
from app.modules.talent.schemas import PersonProfile

logger = structlog.get_logger()

# What the model calls the candidate: never their name.
CANDIDATE_LABEL = "Candidate"


def brief_for_scoring(
    open_session: Callable[[], Session], campaign_id: uuid.UUID, *, agency_id: uuid.UUID
) -> hiring.StoredBrief:
    """The brief to score the campaign's resumes against (see the module docstring, step 1).
    ``open_session`` gives a new session bound to ``agency_id``. Raises ``ValueError`` for a
    campaign that no longer exists, and ``AIQuotaExceeded`` when reading the brief hit the
    quota."""
    with open_session() as db:
        current = hiring.current_brief(db, campaign_id)
        status = hiring.get_brief_status(db, campaign_id)
    if current is not None and not current.fallback:
        return current
    if status != hiring.BRIEF_FAILED:
        try:
            briefs.read_brief(open_session, campaign_id, agency_id=agency_id)
        except AIQuotaExceeded:
            raise
        except Exception as exc:  # the provider is down or answers badly: stop waiting
            logger.warning("brief_unread_for_scoring", campaign_id=str(campaign_id), error=str(exc))
    with open_session() as db:
        latest = hiring.latest_brief(db, campaign_id)
    if latest is None:
        briefs.give_up(open_session, campaign_id)
        with open_session() as db:
            latest = hiring.latest_brief(db, campaign_id)
    if latest is None:
        raise ValueError("Campaign not found")
    return latest


def passages(profile: PersonProfile, raw_text: str) -> list[Passage]:
    """The resume's passages for scoring (step 2). A passage's id is ``{section}:{ordinal}``:
    hiring stores the section with each quote."""
    return [
        Passage(id=f"{c.section}:{c.ordinal}", text=c.text, label=c.label, verbatim=c.verbatim)
        for c in talent_service.build_chunks(profile, raw_text, blind=states_personal_detail)
    ]


@dataclass(frozen=True)
class Scored:
    assessment: hiring.NewAssessment
    meter: UsageMeter  # the scoring call's usage, for ai_usage_daily


def _model_of(meter: UsageMeter) -> str:
    total = meter.total
    if total.model:
        return total.model
    return meter.records[-1].model if meter.records else "unknown"


def assess(
    brief: hiring.StoredBrief,
    profile: PersonProfile,
    years_of_experience: float | None,
    raw_text: str,
    *,
    resume_id: uuid.UUID,
    requested_by_user_id: uuid.UUID | None = None,
    ai: AIService | None = None,
) -> Scored:
    """Score the resume ``raw_text`` (its extraction: ``profile``, ``years_of_experience``)
    against ``brief`` (steps 2 to 5). One model call, to ``ai`` (default: the configured
    provider; the seeds pass the fake)."""
    given = passages(profile, raw_text)
    with metered() as meter:
        answer = (ai or get_ai_service()).assess_candidate(
            brief.brief,
            CANDIDATE_LABEL,
            [ChunkInput(id=p.id, section=p.id.split(":", 1)[0], text=p.text) for p in given],
        )
    checked = verify_evidence(brief.brief, answer, {p.id: p for p in given}, source=raw_text)
    total = meter.total
    return Scored(
        assessment=hiring.NewAssessment(
            resume_id=resume_id,
            brief=brief,
            checked=checked,
            computed=hiring.compute_score(brief.brief, checked, years_of_experience),
            years_of_experience=years_of_experience,
            model=_model_of(meter),
            prompt_version=total.prompt_version,
            input_tokens=total.input_tokens,
            output_tokens=total.output_tokens,
            requested_by_user_id=requested_by_user_id,
        ),
        meter=meter,
    )
