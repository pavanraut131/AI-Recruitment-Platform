"""Verifying the model's evidence (spec EPIC-06-08 §7.5; E8-04): pure, no database.

Every quote must come from a chunk given to that candidate and be found in its stored text
(normalised); it must be 8 to 300 characters long. A failing quote is dropped and counted; a
``met`` or ``partial`` left without evidence becomes ``unverified``; the quote shown is cut from
the stored text, not taken from the model. The scores count verified verdicts only.
"""

from __future__ import annotations

import uuid

import pytest

from app.modules.agents.evidence import MAX_QUOTE, cut, normalise, verify
from app.modules.agents.schemas_v2 import VerdictKind
from app.modules.ai.schemas import (
    CandidateAssessment,
    EvidenceQuote,
    JobBrief,
    Requirement,
    RequirementVerdict,
)
from app.modules.talent.schemas import StoredProfileChunk

PERSON = uuid.uuid4()
OTHER = uuid.uuid4()

BRIEF = JobBrief(
    role="Backend engineer",
    must_haves=[
        Requirement(id="m1", text="Go", kind="skill"),
        Requirement(id="m2", text="Payments", kind="domain"),
        Requirement(id="m3", text="Right to work in the UK", kind="credential", searchable=False),
    ],
    nice_to_haves=[Requirement(id="n1", text="Kubernetes", kind="skill")],
)


def _chunk(
    text: str, person: uuid.UUID = PERSON, label: str = "Acme · Engineer"
) -> StoredProfileChunk:
    return StoredProfileChunk(
        id=uuid.uuid4(),
        person_id=person,
        section="experience",
        ordinal=0,
        label=label,
        text=text,
        search_text=text.lower(),
        terms="",
        verbatim=True,
    )


ACME = _chunk("Built the “payments” platform in Go — 4 years,\n  serving 2M  merchants.")
SKILLS = _chunk("Go, Kubernetes, PostgreSQL", label="Skills")
THEIRS = _chunk("Led the payments team at Globex for six years.", person=OTHER)
GIVEN = {str(ACME.id): ACME, str(SKILLS.id): SKILLS}


def _quote(chunk: StoredProfileChunk | None, quote: str) -> EvidenceQuote:
    return EvidenceQuote(chunk_id=str(chunk.id) if chunk else None, quote=quote)


def _assess(*verdicts: tuple[str, str, list[EvidenceQuote]]) -> CandidateAssessment:
    return CandidateAssessment(
        verdicts=[
            RequirementVerdict(requirement_id=r, verdict=v, evidence=e)  # type: ignore[arg-type]
            for r, v, e in verdicts
        ]
    )


# ── Normalising and cutting ───────────────────────────────────
def test_normalising_folds_case_quotes_dashes_and_whitespace() -> None:
    text, origin = normalise("  The “Payments”\tPlatform — Go ")
    assert text == 'the "payments" platform - go'
    assert len(origin) == len(text)


def test_a_quote_is_cut_from_the_stored_text_as_it_is_written_there() -> None:
    # The model straightened the quotes and the dash, changed the case and the spacing.
    passage = cut('built the "PAYMENTS" platform in go - 4 years, serving 2m merchants', ACME.text)
    assert passage == "Built the “payments” platform in Go — 4 years,\n  serving 2M  merchants"


def test_a_quote_not_in_the_text_is_not_cut() -> None:
    assert cut("Built the billing platform in Rust", ACME.text) is None


@pytest.mark.parametrize("quote", ["in Go", "x" * (MAX_QUOTE + 1)])
def test_a_quote_too_short_or_too_long_is_not_cut(quote: str) -> None:
    assert cut(quote, ACME.text + " " + "x" * 400) is None


# ── Verifying ─────────────────────────────────────────────────
def test_quotes_found_in_the_candidates_chunks_are_kept_and_scored() -> None:
    checked = verify(
        BRIEF,
        _assess(
            ("m1", "met", [_quote(ACME, "platform in Go")]),
            ("m2", "partial", [_quote(ACME, "the “payments” platform")]),
            ("n1", "met", [_quote(SKILLS, "Go, Kubernetes")]),
        ),
        GIVEN,
    )
    assert (checked.quotes, checked.dropped) == (3, 0)
    assert [(v.requirement_id, v.verdict) for v in checked.verdicts] == [
        ("m1", VerdictKind.met),
        ("m2", VerdictKind.partial),
        ("n1", VerdictKind.met),
    ]
    assert checked.verdicts[0].evidence[0].label == "Acme · Engineer"
    assert checked.verdicts[0].evidence[0].chunk_id == ACME.id
    # Searchable must-haves only: m3 (work authorisation) is not judged.
    assert (checked.met_count, checked.must_have_count) == (1, 2)
    assert checked.must_have_score == pytest.approx(0.75)
    assert checked.nice_score == 1.0
    assert checked.has_verified_met


@pytest.mark.parametrize(
    ("quote", "why"),
    [
        (_quote(ACME, "Built the payments platform in Rust"), "invented"),
        (_quote(THEIRS, "Led the payments team"), "another candidate's chunk"),
        (_quote(None, "platform in Go"), "a chunk id that was not given"),
        (_quote(ACME, "in Go"), "too short"),
    ],
)
def test_a_bad_quote_is_dropped_and_its_verdict_becomes_unverified(
    quote: EvidenceQuote, why: str
) -> None:
    checked = verify(BRIEF, _assess(("m1", "met", [quote])), GIVEN)

    assert (checked.quotes, checked.dropped) == (1, 1), why
    verdict = checked.verdicts[0]
    assert (verdict.verdict, verdict.evidence) == (VerdictKind.unverified, [])
    assert (checked.met_count, checked.must_have_score, checked.has_verified_met) == (0, 0.0, False)


def test_one_good_quote_keeps_a_verdict_its_bad_quotes_are_dropped() -> None:
    checked = verify(
        BRIEF,
        _assess(
            ("m1", "met", [_quote(THEIRS, "Led the payments team"), _quote(ACME, "platform in Go")])
        ),
        GIVEN,
    )
    assert checked.dropped == 1
    assert checked.verdicts[0].verdict is VerdictKind.met
    assert [e.quote for e in checked.verdicts[0].evidence] == ["platform in Go"]


def test_the_same_passage_quoted_twice_is_shown_once() -> None:
    checked = verify(
        BRIEF,
        _assess(("m1", "met", [_quote(ACME, "platform in Go"), _quote(ACME, "PLATFORM IN GO")])),
        GIVEN,
    )
    assert len(checked.verdicts[0].evidence) == 1


def test_a_missing_verdict_shows_no_evidence_and_unknown_requirements_are_ignored() -> None:
    checked = verify(
        BRIEF,
        _assess(
            ("m1", "missing", [_quote(ACME, "platform in Go")]),
            ("m3", "met", [_quote(ACME, "platform in Go")]),  # not searchable
            ("x9", "met", []),
        ),
        GIVEN,
    )
    assert [(v.requirement_id, v.verdict, v.evidence) for v in checked.verdicts] == [
        ("m1", VerdictKind.missing, [])
    ]
    assert checked.must_have_score == 0.0


def test_the_stored_verdicts_have_the_apis_shape() -> None:
    checked = verify(BRIEF, _assess(("m1", "met", [_quote(ACME, "platform in Go")])), GIVEN)
    [stored] = checked.stored_verdicts()
    assert stored["verdict"] == "met" and stored["must_have"] is True
    assert stored["evidence"][0] == {
        "chunk_id": str(ACME.id),
        "quote": "platform in Go",
        "label": "Acme · Engineer",
        "verbatim": True,
    }
