"""The score computed from verified verdicts (E7-03, spec EPIC-07 §6.4). Pure, no database.
Scores are rounded to one decimal.

``score = 100 × (0.70 × must + 0.20 × nice + 0.10 × years)``; a part that doesn't apply gives
its weight to the must-haves. A strong match also needs every must-have met or partial.
"""

from __future__ import annotations

import pytest

from app.modules.ai.schemas import CheckedAssessment, CheckedVerdict, JobBrief, Requirement
from app.modules.hiring.scoring import compute_score

M1, M2 = (
    Requirement(id="m1", text="Go", kind="skill"),
    Requirement(id="m2", text="SQL", kind="skill"),
)
N1 = Requirement(id="n1", text="Kafka", kind="skill")
WORK = Requirement(id="m3", text="Right to work", kind="credential", searchable=False)


def _brief(*, nice: bool = True, min_years: int | None = 4) -> JobBrief:
    return JobBrief(
        role="Backend engineer",
        must_haves=[M1, M2, WORK],
        nice_to_haves=[N1] if nice else [],
        min_years=min_years,
    )


def _checked(**verdicts: str) -> CheckedAssessment:
    must = {"m1", "m2"}
    weight = {"met": 1.0, "partial": 0.5}
    must_points = sum(weight.get(v, 0) for r, v in verdicts.items() if r in must)
    nice_points = sum(weight.get(v, 0) for r, v in verdicts.items() if r not in must)
    return CheckedAssessment(
        verdicts=[
            CheckedVerdict(requirement_id=r, requirement=r, must_have=r in must, verdict=v)  # type: ignore[arg-type]
            for r, v in verdicts.items()
        ],
        must_have_count=2,
        must_have_score=must_points / 2,
        nice_score=nice_points,
    )


def test_every_part_counts_with_its_weight() -> None:
    computed = compute_score(_brief(), _checked(m1="met", m2="partial", n1="met"), 2.0)
    assert (computed.must, computed.nice, computed.years) == (0.75, 1.0, 0.5)
    assert computed.score == pytest.approx(100 * (0.7 * 0.75 + 0.2 * 1.0 + 0.1 * 0.5))
    assert computed.breakdown == {"must": 0.75, "nice": 1.0, "years": 0.5}


def test_years_are_capped_at_what_the_brief_asks() -> None:
    computed = compute_score(_brief(), _checked(m1="met", m2="met", n1="met"), 9.0)
    assert computed.years == 1.0
    assert computed.score == 100.0


def test_no_nice_to_haves_give_their_weight_to_the_must_haves() -> None:
    computed = compute_score(_brief(nice=False), _checked(m1="met", m2="missing"), 4.0)
    assert computed.nice is None
    assert computed.score == pytest.approx(100 * (0.9 * 0.5 + 0.1 * 1.0))


def test_no_minimum_years_gives_its_weight_to_the_must_haves() -> None:
    computed = compute_score(
        _brief(min_years=None), _checked(m1="met", m2="missing", n1="met"), None
    )
    assert computed.years is None
    assert computed.score == pytest.approx(100 * (0.8 * 0.5 + 0.2 * 1.0))


def test_experience_not_stated_counts_as_none() -> None:
    computed = compute_score(_brief(), _checked(m1="met", m2="met", n1="met"), None)
    assert computed.years == 0.0
    assert computed.score == pytest.approx(90.0)


def test_unverified_counts_for_nothing() -> None:
    computed = compute_score(_brief(), _checked(m1="met", m2="unverified", n1="unverified"), 4.0)
    assert computed.must == 0.5
    assert computed.nice == 0.0


def test_a_brief_with_no_must_haves_scores_on_what_it_has() -> None:
    brief = JobBrief(role="Engineer", nice_to_haves=[N1], min_years=2)
    checked = CheckedAssessment(
        verdicts=[
            CheckedVerdict(requirement_id="n1", requirement="Kafka", must_have=False, verdict="met")
        ],
        nice_score=1.0,
    )
    computed = compute_score(brief, checked, 1.0)
    assert computed.must is None
    assert computed.score == 83.3  # 100 × (0.2 × 1 + 0.1 × 0.5) / 0.3, to one decimal


def test_a_brief_with_nothing_to_judge_scores_zero() -> None:
    computed = compute_score(JobBrief(role="Engineer"), CheckedAssessment(), 5.0)
    assert (computed.score, computed.category) == (0.0, "low_match")


@pytest.mark.parametrize(
    ("verdicts", "years", "category"),
    [
        ({"m1": "met", "m2": "met", "n1": "met"}, 4.0, "strong_match"),
        ({"m1": "met", "m2": "partial", "n1": "met"}, 4.0, "strong_match"),  # 82.5
        ({"m1": "met", "m2": "partial", "n1": "missing"}, 4.0, "moderate_match"),  # 62.5
        ({"m1": "met", "m2": "missing", "n1": "missing"}, 0.0, "weak_match"),  # 35
        ({"m1": "missing", "m2": "missing", "n1": "met"}, 4.0, "weak_match"),  # 30
        ({"m1": "missing", "m2": "missing", "n1": "missing"}, 4.0, "low_match"),  # 10
    ],
)
def test_categories_keep_the_cut_offs(
    verdicts: dict[str, str], years: float, category: str
) -> None:
    assert compute_score(_brief(), _checked(**verdicts), years).category == category


@pytest.mark.parametrize("gap", ["missing", "unverified"])
def test_a_must_have_missing_or_without_evidence_is_never_a_strong_match(gap: str) -> None:
    brief = JobBrief(role="Engineer", must_haves=[M1, M2, Requirement(id="m4", text="AWS", kind="skill"),
                     Requirement(id="m5", text="Docker", kind="skill"), Requirement(id="m6", text="CI", kind="skill")])  # fmt: skip
    checked = CheckedAssessment(
        verdicts=[
            CheckedVerdict(requirement_id=r, requirement=r, must_have=True, verdict="met")
            for r in ("m1", "m2", "m4", "m5")
        ]
        + [CheckedVerdict(requirement_id="m6", requirement="CI", must_have=True, verdict=gap)],  # type: ignore[arg-type]
        must_have_count=5,
        must_have_score=0.8,
    )
    computed = compute_score(brief, checked, None)
    assert computed.score == pytest.approx(80.0)
    assert computed.category == "moderate_match"


def test_a_must_have_the_model_left_out_counts_as_missing() -> None:
    checked = CheckedAssessment(
        verdicts=[
            CheckedVerdict(requirement_id="m1", requirement="Go", must_have=True, verdict="met")
        ],
        must_have_count=2,
        must_have_score=0.5,
    )
    assert compute_score(_brief(nice=False, min_years=None), checked, None).missing_must_haves == [
        "m2"
    ]


def test_other_weights_and_cut_offs_can_be_compared_on_the_same_verdicts() -> None:
    """The scoring eval recomputes scores with other weights and cut-offs (E7-09); the defaults
    are the formula's."""
    checked = _checked(m1="met", m2="partial", n1="met")
    computed = compute_score(
        _brief(), checked, 2.0, weights={"must": 1.0, "nice": 0.0, "years": 0.0}
    )
    assert computed.score == 75.0
    higher = compute_score(
        _brief(), checked, 2.0,
        cut_offs=((80.0, "strong_match"), (50.0, "moderate_match"), (25.0, "weak_match")),
    )  # fmt: skip
    assert (higher.score, higher.category) == (77.5, "moderate_match")
    today = compute_score(_brief(), checked, 2.0)
    assert (today.score, today.category) == (77.5, "strong_match")
