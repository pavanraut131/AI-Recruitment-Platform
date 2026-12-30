"""Assessments for tests that write applications through ``hiring.upsert_application`` (E7-03).

Since E7-03 every score is an assessment of the campaign's brief, so writing an application
needs a stored brief. :func:`campaign_brief` stores a one-requirement brief for the campaign
(once), and :func:`new_assessment` builds a score from it with the given score and category,
without a model: the verdicts are fixed, the score is what the test asks for.

Sync helpers: the pipeline's ``Session``, or an ``AsyncSession`` through ``run_sync``. The
session must be bound to the campaign's agency.
"""

from __future__ import annotations

import uuid

from sqlalchemy.orm import Session

from app.modules.ai.schemas import (
    CheckedAssessment,
    CheckedVerdict,
    JobBrief,
    Requirement,
    VerifiedQuote,
)
from app.modules.hiring import service as hiring
from app.modules.hiring.scoring import ComputedScore

BRIEF = JobBrief(role="Engineer", must_haves=[Requirement(id="m1", text="Python", kind="skill")])
QUOTE = VerifiedQuote(passage_id="skills:0", quote="Python, FastAPI", label="Skills", verbatim=True)


def campaign_brief(db: Session, campaign_id: uuid.UUID) -> hiring.StoredBrief:
    """The campaign's newest brief, storing :data:`BRIEF` as version 1 if it has none."""
    latest = hiring.latest_brief(db, campaign_id)
    if latest is not None:
        return latest
    return hiring.add_brief(db, campaign_id, BRIEF, source_hash="test", model="fake")


def new_assessment(
    db: Session,
    campaign_id: uuid.UUID,
    resume_id: uuid.UUID,
    *,
    score: float = 70.0,
    category: str = "moderate_match",
    requested_by: uuid.UUID | None = None,
) -> hiring.NewAssessment:
    """A score of ``resume_id`` against the campaign's brief: ``score`` and ``category`` as
    given, with the one must-have met (quoted) when the score is at least 50, else missing."""
    met = score >= 50
    verdict = CheckedVerdict(
        requirement_id="m1",
        requirement="Python",
        must_have=True,
        verdict="met" if met else "missing",
        evidence=[QUOTE] if met else [],
    )
    checked = CheckedAssessment(
        verdicts=[verdict],
        quotes=1 if met else 0,
        met_count=1 if met else 0,
        must_have_count=1,
        must_have_score=1.0 if met else 0.0,
    )
    return hiring.NewAssessment(
        resume_id=resume_id,
        brief=campaign_brief(db, campaign_id),
        checked=checked,
        computed=ComputedScore(
            score=score,
            category=category,
            must=checked.must_have_score,
            nice=None,
            years=None,
            missing_must_haves=[] if met else ["m1"],
            unverified_must_haves=[],
        ),
        years_of_experience=None,
        model="fake",
        prompt_version="assess_candidate/1",
        requested_by_user_id=requested_by,
    )
