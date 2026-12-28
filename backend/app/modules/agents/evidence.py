"""Verifying the model's evidence (spec EPIC-06-08 §7.5; E8-04). Pure functions, no I/O.

For every quote the model gives, code checks that:

1. its chunk is one of **the chunks given to that candidate** (``ai`` maps a chunk key it
   didn't give to ``None``; a chunk of another candidate is not in this one's set);
2. its text, normalised (Unicode NFKC, case folded, whitespace collapsed, curly quotes and
   dashes straightened), is a **substring of that chunk's stored text** normalised the same way;
3. it is between :data:`MIN_QUOTE` and :data:`MAX_QUOTE` characters long, normalised.

A quote that fails is **dropped** and counted. A ``met`` or ``partial`` verdict left with no
valid quote becomes **``unverified``**: shown as "no evidence", it counts for nothing in the
scores. The quote kept is **cut from the stored chunk**, not taken from the model, so what the
recruiter reads is always what the profile says.

Scores (§7.2): a candidate's ``must_have_score`` is ``(met + 0.5 × partial) / must-haves``, over
the brief's searchable must-haves, with verified verdicts only; ``nice_score`` is the same over
the nice-to-haves.
"""

from __future__ import annotations

import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Final

from app.modules.agents.schemas_v2 import Evidence, Verdict, VerdictKind
from app.modules.ai.schemas import CandidateAssessment, JobBrief
from app.modules.talent.schemas import StoredProfileChunk

MIN_QUOTE: Final = 8
MAX_QUOTE: Final = 300

_STRAIGHTEN: Final = str.maketrans(
    {
        "\u2018": "'", "\u2019": "'", "\u201a": "'", "\u201b": "'", "\u2032": "'",
        "\u201c": '"', "\u201d": '"', "\u201e": '"', "\u2033": '"',
        "\u2010": "-", "\u2011": "-", "\u2012": "-", "\u2013": "-", "\u2014": "-", "\u2212": "-",
    }
)  # fmt: skip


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


@dataclass
class Checked:
    """One candidate's verified assessment."""

    verdicts: list[Verdict] = field(default_factory=list)
    quotes: int = 0  # all the quotes the model gave
    dropped: int = 0  # the ones that failed a check
    met_count: int = 0  # must-haves met, verified
    must_have_count: int = 0  # searchable must-haves
    must_have_score: float = 0.0
    nice_score: float = 0.0

    @property
    def has_verified_met(self) -> bool:
        return any(v.verdict is VerdictKind.met for v in self.verdicts)

    def stored_verdicts(self) -> list[dict[str, Any]]:
        """The verdicts as ``agent_suggestions.verdicts`` stores them (the API's shape)."""
        return [v.model_dump(mode="json") for v in self.verdicts]


def verify(
    brief: JobBrief,
    assessment: CandidateAssessment,
    chunks: Mapping[str, StoredProfileChunk],
) -> Checked:
    """Check every quote of ``assessment`` against the ``chunks`` given to the candidate (by
    id, as given to ``assess_candidate``) and score what survives."""
    requirements = {r.id: r for r in brief.searchable_requirements}
    must_ids = {r.id for r in brief.must_haves if r.searchable}
    nice_ids = {r.id for r in brief.nice_to_haves if r.searchable}
    checked = Checked(must_have_count=len(must_ids))
    points = {"must": 0.0, "nice": 0.0}
    for given in assessment.verdicts:
        requirement = requirements.get(given.requirement_id)
        if requirement is None:
            continue
        evidence: list[Evidence] = []
        seen: set[tuple[str, str]] = set()
        for quote in given.evidence:
            checked.quotes += 1
            chunk = chunks.get(quote.chunk_id or "")
            passage = cut(quote.quote, chunk.text) if chunk is not None else None
            if chunk is None or passage is None:
                checked.dropped += 1
                continue
            if (str(chunk.id), passage) in seen:
                continue
            seen.add((str(chunk.id), passage))
            evidence.append(
                Evidence(
                    chunk_id=chunk.id, quote=passage, label=chunk.label, verbatim=chunk.verbatim
                )
            )
        verdict = VerdictKind(given.verdict)
        if verdict is VerdictKind.missing:
            evidence = []
        elif not evidence:
            verdict = VerdictKind.unverified
        is_must = requirement.id in must_ids
        weight = {VerdictKind.met: 1.0, VerdictKind.partial: 0.5}.get(verdict, 0.0)
        points["must" if is_must else "nice"] += weight
        if is_must and verdict is VerdictKind.met:
            checked.met_count += 1
        checked.verdicts.append(
            Verdict(
                requirement_id=requirement.id,
                requirement=requirement.text,
                must_have=is_must,
                verdict=verdict,
                evidence=evidence,
            )
        )
    checked.must_have_score = points["must"] / len(must_ids) if must_ids else 0.0
    checked.nice_score = points["nice"] / len(nice_ids) if nice_ids else 0.0
    return checked
