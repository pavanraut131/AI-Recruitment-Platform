"""The score computed from verified verdicts (E7-03, spec EPIC-07 §6.4). Pure: no I/O.

The model judges each requirement of the campaign's brief and quotes the resume; ``ai`` checks
the quotes (``ai.service.verify_evidence``). Code then computes the score from what survived::

    must  = (met + 0.5 × partial) / judged must-haves      # verified verdicts only
    nice  = (met + 0.5 × partial) / judged nice-to-haves
    years = min(1, years_of_experience / min_years)        # if the brief asks for years

    score = 100 × (0.70 × must + 0.20 × nice + 0.10 × years)

A part that doesn't apply (no nice-to-haves, no minimum years) gives its weight to the
must-haves; a brief with no judged must-haves scores on the parts it has. Experience not stated
counts as none. The categories keep the cut-offs the model was given before (75, 50, 25), and a
**strong match** also needs every must-have met or partial: a high score never hides a missing
one. Below 25 is ``low_match``: the AI ranks, it never rejects.

The same verdicts always give the same score, rounded to one decimal.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Final

from app.modules.ai.schemas import CheckedAssessment, JobBrief

STRONG_MATCH: Final = "strong_match"
MODERATE_MATCH: Final = "moderate_match"
WEAK_MATCH: Final = "weak_match"
LOW_MATCH: Final = "low_match"

WEIGHTS: Final[Mapping[str, float]] = {"must": 0.70, "nice": 0.20, "years": 0.10}
CutOffs = tuple[tuple[float, str], ...]
CUT_OFFS: Final[CutOffs] = ((75.0, STRONG_MATCH), (50.0, MODERATE_MATCH), (25.0, WEAK_MATCH))


@dataclass(frozen=True)
class ComputedScore:
    """A score, its category and its parts (each 0–1, ``None`` when it doesn't apply)."""

    score: float
    category: str
    must: float | None
    nice: float | None
    years: float | None
    missing_must_haves: list[str]  # ids: the model found nothing, or left it out
    unverified_must_haves: list[str]  # ids: met or partial, but no quote survived

    @property
    def breakdown(self) -> dict[str, float | None]:
        """``applications.score_breakdown`` of a score made from verdicts."""
        return {"must": self.must, "nice": self.nice, "years": self.years}


def _category(score: float, must_have_gap: bool, cut_offs: CutOffs) -> str:
    for cut_off, category in cut_offs:
        if score >= cut_off and not (category == STRONG_MATCH and must_have_gap):
            return category
    return LOW_MATCH


def compute_score(
    brief: JobBrief,
    checked: CheckedAssessment,
    years_of_experience: float | None,
    *,
    weights: Mapping[str, float] = WEIGHTS,
    cut_offs: CutOffs = CUT_OFFS,
) -> ComputedScore:
    """The score of ``checked`` (the verified assessment against ``brief``) for a resume with
    ``years_of_experience`` (``None``: not stated). See the module docstring. ``weights`` and
    ``cut_offs`` are for the scoring eval, which compares others on the same verdicts."""
    must_ids = [r.id for r in brief.must_haves if r.searchable]
    nice_ids = [r.id for r in brief.nice_to_haves if r.searchable]
    verdict_of = {v.requirement_id: v.verdict for v in checked.verdicts}
    parts: dict[str, float | None] = {
        "must": checked.must_have_score if must_ids else None,
        "nice": checked.nice_score if nice_ids else None,
        "years": (
            min(1.0, (years_of_experience or 0.0) / brief.min_years) if brief.min_years else None
        ),
    }
    applied = {name: w for name, w in weights.items() if parts[name] is not None}
    if "must" in applied:
        applied["must"] = 1.0 - sum(w for name, w in applied.items() if name != "must")
    total = sum(applied.values())
    raw = sum((parts[name] or 0.0) * w for name, w in applied.items()) / total if total else 0.0
    score = round(100 * raw, 1)
    missing = [i for i in must_ids if verdict_of.get(i, "missing") == "missing"]
    unverified = [i for i in must_ids if verdict_of.get(i) == "unverified"]
    return ComputedScore(
        score=score,
        category=_category(score, bool(missing or unverified), cut_offs),
        must=parts["must"],
        nice=parts["nice"],
        years=parts["years"],
        missing_must_haves=missing,
        unverified_must_haves=unverified,
    )
