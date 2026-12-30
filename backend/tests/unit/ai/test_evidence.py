"""The quote check shared by scoring and the agent (E7-01; spec EPIC-07 §6.3, EPIC-06-08 §7.5).

Pure, no database. A quote is kept only if it is in the passage the model cited (normalised) and
8 to 300 characters long; with a source text, it must also be in that text. A dropped quote is
counted; a ``met`` or ``partial`` left without evidence becomes ``unverified``; the quote kept is
cut from the passage, not taken from the model.
"""

from __future__ import annotations

import pytest

from app.modules.ai import service
from app.modules.ai.evidence import MAX_QUOTE, cut, normalise, verify
from app.modules.ai.schemas import (
    CandidateAssessment,
    EvidenceQuote,
    JobBrief,
    Passage,
    Requirement,
    RequirementVerdict,
)

BRIEF = JobBrief(
    role="Backend engineer",
    must_haves=[
        Requirement(id="m1", text="Go", kind="skill"),
        Requirement(id="m2", text="Payments", kind="domain"),
        Requirement(id="m3", text="Right to work in the UK", kind="credential", searchable=False),
    ],
    nice_to_haves=[Requirement(id="n1", text="Kubernetes", kind="skill")],
)

ACME = Passage(
    id="p1",
    text="Built the “payments” platform in Go — 4 years,\n  serving 2M  merchants.",
    label="Experience · Acme",
)
SKILLS = Passage(id="p2", text="Go, Kubernetes, PostgreSQL", label="Skills", verbatim=False)
GIVEN = {ACME.id: ACME, SKILLS.id: SKILLS}


def _assess(*verdicts: tuple[str, str, list[EvidenceQuote]]) -> CandidateAssessment:
    return CandidateAssessment(
        verdicts=[
            RequirementVerdict(requirement_id=r, verdict=v, evidence=e)  # type: ignore[arg-type]
            for r, v, e in verdicts
        ]
    )


def _quote(passage: Passage | None, quote: str) -> EvidenceQuote:
    return EvidenceQuote(chunk_id=passage.id if passage else None, quote=quote)


# ── Normalising and cutting ───────────────────────────────────
def test_normalising_folds_case_quotes_dashes_and_whitespace() -> None:
    text, origin = normalise("  The “Payments”\tPlatform — Go ")
    assert text == 'the "payments" platform - go'
    assert len(origin) == len(text)


def test_a_quote_is_cut_from_the_text_as_it_is_written_there() -> None:
    passage = cut('built the "PAYMENTS" platform in go - 4 years, serving 2m merchants', ACME.text)
    assert passage == "Built the “payments” platform in Go — 4 years,\n  serving 2M  merchants"


def test_a_quote_not_in_the_text_is_not_cut() -> None:
    assert cut("Built the billing platform in Rust", ACME.text) is None


@pytest.mark.parametrize("quote", ["in Go", "x" * (MAX_QUOTE + 1)])
def test_a_quote_too_short_or_too_long_is_not_cut(quote: str) -> None:
    assert cut(quote, ACME.text + " " + "x" * 400) is None


# ── Verifying ─────────────────────────────────────────────────
def test_quotes_in_the_cited_passages_are_kept_and_scored() -> None:
    checked = verify(
        BRIEF,
        _assess(
            ("m1", "met", [_quote(ACME, "platform in go")]),
            ("m2", "partial", [_quote(ACME, 'the "payments" platform')]),
            ("n1", "met", [_quote(SKILLS, "Kubernetes, PostgreSQL")]),
        ),
        GIVEN,
    )
    assert [v.verdict for v in checked.verdicts] == ["met", "partial", "met"]
    go = checked.verdicts[0].evidence[0]
    assert (go.passage_id, go.quote, go.label, go.verbatim) == (
        "p1", "platform in Go", "Experience · Acme", True,
    )  # fmt: skip
    assert checked.verdicts[2].evidence[0].verbatim is False
    assert (checked.quotes, checked.dropped, checked.met_count) == (3, 0, 1)
    assert checked.must_have_count == 2  # m3 isn't judged
    assert checked.must_have_score == pytest.approx(0.75)
    assert checked.nice_score == 1.0
    assert checked.has_verified_met


def test_a_quote_of_a_passage_not_given_is_dropped_and_its_verdict_becomes_unverified() -> None:
    other = Passage(id="p9", text="Led the payments team at Globex for six years.")
    checked = verify(BRIEF, _assess(("m2", "met", [_quote(other, "Led the payments team")])), GIVEN)
    assert checked.verdicts[0].verdict == "unverified"
    assert checked.verdicts[0].evidence == []
    assert (checked.quotes, checked.dropped) == (1, 1)
    assert not checked.has_verified_met


def test_a_missing_verdict_keeps_no_evidence_and_unjudged_requirements_are_ignored() -> None:
    checked = verify(
        BRIEF,
        _assess(
            ("m1", "missing", [_quote(ACME, "platform in go")]),
            ("m3", "met", [_quote(ACME, "platform in go")]),
        ),
        GIVEN,
    )
    assert [(v.requirement_id, v.verdict, v.evidence) for v in checked.verdicts] == [
        ("m1", "missing", [])
    ]


# ── The source text (E7-01) ───────────────────────────────────
RESUME = "Built the payments platform in Go for 4 years, serving 2M merchants. Go, Kubernetes"


def test_with_a_source_text_a_quote_in_the_passage_and_the_source_is_kept() -> None:
    checked = verify(
        BRIEF, _assess(("m1", "met", [_quote(ACME, "platform in go")])), GIVEN, source=RESUME
    )
    assert checked.verdicts[0].verdict == "met"
    assert checked.dropped == 0


def test_with_a_source_text_a_quote_in_the_passage_only_is_dropped() -> None:
    """The passage can word things the resume doesn't (an extraction's paraphrase)."""
    checked = verify(
        BRIEF,
        _assess(("n1", "met", [_quote(SKILLS, "Kubernetes, PostgreSQL")])),
        GIVEN,
        source=RESUME,
    )
    assert checked.verdicts[0].verdict == "unverified"
    assert (checked.quotes, checked.dropped) == (1, 1)


def test_with_a_source_text_a_quote_in_neither_is_dropped() -> None:
    checked = verify(
        BRIEF, _assess(("m1", "met", [_quote(ACME, "billing in Rust")])), GIVEN, source=RESUME
    )
    assert checked.verdicts[0].verdict == "unverified"
    assert checked.dropped == 1


def test_the_source_text_is_compared_normalised() -> None:
    source = "BUILT THE  “PAYMENTS” PLATFORM IN GO"
    checked = verify(
        BRIEF, _assess(("m1", "met", [_quote(ACME, "platform in go")])), GIVEN, source=source
    )
    assert checked.verdicts[0].verdict == "met"


def test_the_source_text_ignores_punctuation_at_the_edges_of_a_quote() -> None:
    """A passage ends a resume line with a full stop (or wraps it in brackets) that the resume
    doesn't have: the quote's words are still the candidate's."""
    heading = Passage(id="p3", text="Senior Go Engineer, Ledgerly (2020 - 2023).", label="")
    source = "Ada Lovelace\nSenior Go Engineer, Ledgerly  (2020 - 2023)\nGo, Kubernetes"
    checked = verify(
        BRIEF,
        _assess(("m1", "met", [_quote(heading, "Senior Go Engineer, Ledgerly (2020 - 2023).")])),
        {heading.id: heading},
        source=source,
    )
    assert checked.verdicts[0].verdict == "met"
    assert checked.verdicts[0].evidence[0].quote == "Senior Go Engineer, Ledgerly (2020 - 2023)."


def test_the_source_text_still_compares_the_words_inside_the_punctuation() -> None:
    heading = Passage(id="p3", text="Senior Go Engineer, Ledgerly.", label="")
    checked = verify(
        BRIEF,
        _assess(("m1", "met", [_quote(heading, "Senior Go Engineer, Ledgerly.")])),
        {heading.id: heading},
        source="Senior Go Developer, Ledgerly",
    )
    assert checked.verdicts[0].verdict == "unverified"


def test_the_ai_service_exposes_the_check() -> None:
    assert service.verify_evidence is verify
