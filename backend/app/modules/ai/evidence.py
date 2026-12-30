"""Verifying the model's evidence (spec EPIC-07 §6.3, EPIC-06-08 §7.5). Pure functions, no I/O.

One check for every caller that asks the model for quotes: the rediscovery agent, on a Person's
profile chunks, and scoring, on passages of one resume (E7-03). For every quote, code checks that:

1. its passage is one of **the passages given to that candidate** (the model names a passage by
   the key it was shown; one it wasn't given is ``None``);
2. its text, normalised (Unicode NFKC, case folded, whitespace collapsed, curly quotes and
   dashes straightened), is a **substring of that passage's text** normalised the same way;
3. it is between :data:`MIN_QUOTE` and :data:`MAX_QUOTE` characters long, normalised;
4. with a ``source`` text (scoring: the resume's text), the passage it cuts is **also found in
   the source**, normalised, without the punctuation at its edges (a passage ends a resume line
   with a full stop, or brackets its dates, where the resume may not). A passage may word
   things the resume doesn't (a model's extraction paraphrases); a quote must be what the
   candidate wrote.

A quote that fails is **dropped** and counted. A ``met`` or ``partial`` verdict left with no
valid quote becomes **``unverified``**: shown as "no evidence", it counts for nothing. The quote
kept is **cut from the passage**, not taken from the model, so what a person reads is always the
text's own wording. Only the brief's judged (``searchable``) requirements are kept.

Public through :mod:`app.modules.ai.service` (``verify_evidence``); its types are in
:mod:`app.modules.ai.schemas`.
"""

from __future__ import annotations

import unicodedata
from collections.abc import Mapping
from typing import Final

from app.modules.ai.schemas import (
    CandidateAssessment,
    CheckedAssessment,
    CheckedVerdict,
    CheckedVerdictKind,
    JobBrief,
    Passage,
    VerifiedQuote,
)

MIN_QUOTE: Final = 8
MAX_QUOTE: Final = 300

_STRAIGHTEN: Final = str.maketrans(
    {
        "\u2018": "'", "\u2019": "'", "\u201a": "'", "\u201b": "'", "\u2032": "'",
        "\u201c": '"', "\u201d": '"', "\u201e": '"', "\u2033": '"',
        "\u2010": "-", "\u2011": "-", "\u2012": "-", "\u2013": "-", "\u2014": "-", "\u2212": "-",
    }
)  # fmt: skip
_WEIGHT: Final[dict[CheckedVerdictKind, float]] = {"met": 1.0, "partial": 0.5}
_EDGE_PUNCTUATION: Final = " .,;:!?-()[]{}\"'"


def normalise(text: str) -> tuple[str, list[int]]:
    """``text`` normalised (see the module docstring), and for each character of the result the
    index of the character of ``text`` it comes from: so a match in the normalised text can be
    cut from the original."""
    out: list[str] = []
    origin: list[int] = []
    for i, ch in enumerate(text):
        for c in unicodedata.normalize("NFKC", ch).casefold().translate(_STRAIGHTEN):
            if c.isspace():
                if out and out[-1] != " ":
                    out.append(" ")
                    origin.append(i)
                continue
            out.append(c)
            origin.append(i)
    if out and out[-1] == " ":
        out.pop()
        origin.pop()
    return "".join(out), origin


def cut(quote: str, text: str) -> str | None:
    """The passage of ``text`` that ``quote`` matches after normalising both, as ``text`` writes
    it; ``None`` when the quote is not in the text or its length is out of bounds."""
    wanted, _ = normalise(quote)
    if not MIN_QUOTE <= len(wanted) <= MAX_QUOTE:
        return None
    haystack, origin = normalise(text)
    at = haystack.find(wanted)
    if at < 0:
        return None
    return text[origin[at] : origin[at + len(wanted) - 1] + 1]


def _in_source(quote: str, source: str) -> bool:
    """Whether ``quote``, normalised and without the punctuation at its edges, is in the
    normalised ``source``."""
    core = normalise(quote)[0].strip(_EDGE_PUNCTUATION)
    return bool(core) and core in source


def verify(
    brief: JobBrief,
    assessment: CandidateAssessment,
    passages: Mapping[str, Passage],
    *,
    source: str | None = None,
) -> CheckedAssessment:
    """Check every quote of ``assessment`` against the ``passages`` given to the candidate (by
    id, as given to ``assess_candidate``), and against ``source`` when given, and score what
    survives (see the module docstring)."""
    requirements = {r.id: r for r in brief.searchable_requirements}
    must_ids = {r.id for r in brief.must_haves if r.searchable}
    nice_ids = {r.id for r in brief.nice_to_haves if r.searchable}
    in_source = normalise(source)[0] if source is not None else None
    verdicts: list[CheckedVerdict] = []
    quotes = dropped = met_count = 0
    points = {"must": 0.0, "nice": 0.0}
    for given in assessment.verdicts:
        requirement = requirements.get(given.requirement_id)
        if requirement is None:
            continue
        evidence: list[VerifiedQuote] = []
        seen: set[tuple[str, str]] = set()
        for quote in given.evidence:
            quotes += 1
            passage = passages.get(quote.chunk_id or "")
            kept = cut(quote.quote, passage.text) if passage is not None else None
            if kept is not None and in_source is not None and not _in_source(kept, in_source):
                kept = None
            if passage is None or kept is None:
                dropped += 1
                continue
            if (passage.id, kept) in seen:
                continue
            seen.add((passage.id, kept))
            evidence.append(
                VerifiedQuote(
                    passage_id=passage.id,
                    quote=kept,
                    label=passage.label,
                    verbatim=passage.verbatim,
                )
            )
        verdict: CheckedVerdictKind = given.verdict
        if verdict == "missing":
            evidence = []
        elif not evidence:
            verdict = "unverified"
        is_must = requirement.id in must_ids
        points["must" if is_must else "nice"] += _WEIGHT.get(verdict, 0.0)
        if is_must and verdict == "met":
            met_count += 1
        verdicts.append(
            CheckedVerdict(
                requirement_id=requirement.id,
                requirement=requirement.text,
                must_have=is_must,
                verdict=verdict,
                evidence=evidence,
            )
        )
    return CheckedAssessment(
        verdicts=verdicts,
        quotes=quotes,
        dropped=dropped,
        met_count=met_count,
        must_have_count=len(must_ids),
        must_have_score=points["must"] / len(must_ids) if must_ids else 0.0,
        nice_score=points["nice"] / len(nice_ids) if nice_ids else 0.0,
    )
