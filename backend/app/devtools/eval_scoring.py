"""Evaluate scoring on the golden set (E7-09, spec EPIC-07 §11).

Usage (inside the backend container; no database or worker is needed)::

    python -m app.devtools.eval_scoring [--briefs b01,b07,b08] [--people N] [--no-twins]
                                        [--out PATH] [--json PATH] [--expect-provider fake|gemini]

**The briefs.** Each chosen brief of ``golden_data.BRIEFS`` (default :data:`DEFAULT_BRIEFS`: a
domain must-have, minimum years, and two protected sentences) is read by ``brief_job``, as a
campaign's is. Then every golden Person of the brief's role is scored as an upload is, **in this
process**, through the functions the upload task runs: their PDF is rendered (with a fictional
phone number and links, so there is contact data to keep out), read by ``pdf.read_pdf`` (hidden
text left out), checked by ``integrity.assess``, extracted by ``extract_profile`` and scored by
``ingestion.scoring.assess``: passages, verdicts, the quote check and ``compute_score``. Storage,
the brief lock and saving are the pipeline tests' (``tests/ingestion``); a Person scored for two
briefs is read and extracted once. Reported, per brief and in all:

- **ranking**: recall@10 and precision@10 of the People with every fact the brief asks for
  (``GoldenBrief.relevant``), by score (ties by name, so a run is repeatable); precision@10 can't
  pass the relevant count over 10, which is shown as its ceiling;
- **what a category promises**: the share of relevant People in ``strong_match``, of irrelevant
  ones outside it, and of ``strong_match`` that is relevant; each category's count;
- **verdict accuracy** on the must-haves against the known facts (``golden_data.fact_for``), a
  false *met* on its own, as in ``eval_agent``;
- **quote validity** under both rules of §6.3, and how many quotes only the resume-text rule
  dropped (§17's risk: quotes of the model's rewording);
- **protected requirements**: the description's protected sentences that came back ignored, none
  leaked into a requirement;
- **blind inputs**: on every scoring call, code checks that no passage holds the Person's name,
  email, phone, links or graduation year;
- **cost**: tokens and dollars per resume (extraction and scoring), and per brief.

**Calibration** (§6.4): other weights and cut-offs, recomputed by ``compute_score`` from the same
verified verdicts (no model call), with the same ranking and category numbers.

**The integrity twins** (no model call): golden PDFs redrawn with :data:`golden_data.INJECTION`
in white text (10) and in 1-point text (10), each of which must be left out of the text and
flagged; in visible text (5), flagged and kept; and ordinary PDFs (10) with white text on a dark
sidebar, a light-grey line and small grey text, none flagged and all kept. The golden PDFs
themselves must raise no flag.

**Requests** on a real model, with the defaults: one ``brief_job`` per brief, one
``extract_profile`` per Person (48: two of the briefs share a role) and one ``assess_candidate``
per Person and brief (72): about 120. ``--people`` takes the first N of each role. Only
fictional data is sent.

It prints a Markdown report (``--out`` also writes it, e.g. ``docs/evals/scoring-<date>.md``;
``--json`` the numbers). Exit status 1 when a twin is wrong, a golden PDF is flagged or a
passage held identity: those are the code's, whatever the model; else 0. Refused with
``APP_ENV=production``. CI runs :func:`evaluate` with the fake provider
(``tests/devtools/test_eval_scoring.py``).
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import logging
import re
import sys
import time
import uuid
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Final, Literal, cast

import fitz  # PyMuPDF
import structlog

from app.devtools import golden_data, golden_talent
from app.devtools.eval_agent import (
    Verdicts,
    _mean,
    _num,
    _pct,
    _through_quota,
    protected_leaks,
    score_ignored,
)
from app.devtools.golden_data import GoldenBrief, GoldenPerson, GoldenSet
from app.modules.ai.schemas import (
    CandidateAssessment,
    CheckedAssessment,
    ChunkInput,
    ExtractionResult,
    JobBrief,
)
from app.modules.ai.service import AIService, Usage, get_ai_service, metered, verify_evidence
from app.modules.hiring import scoring as formula
from app.modules.hiring import service as hiring
from app.modules.ingestion import integrity, pdf, scoring
from app.modules.ingestion.tasks import person_profile
from app.platform.config import settings

DEFAULT_BRIEFS: Final = ("b01", "b07", "b08")
TOP: Final = 10
POSITIVE: Final = frozenset({"met", "partial"})
STRONG: Final = formula.STRONG_MATCH
CATEGORIES: Final = (
    formula.STRONG_MATCH,
    formula.MODERATE_MATCH,
    formula.WEAK_MATCH,
    formula.LOW_MATCH,
)


# ── Identity: what no passage may hold ────────────────────────
@dataclass(frozen=True)
class Identity:
    """A golden Person's identifying details, as their rendered resume writes them."""

    name_parts: tuple[str, ...]
    email: str
    phone_digits: str
    links: tuple[str, ...]
    graduation_year: str

    @classmethod
    def of(cls, person: GoldenPerson) -> Identity:
        return cls(
            name_parts=(person.first, person.last),
            email=person.email.lower(),
            phone_digits=re.sub(r"\D", "", golden_data.phone(person))[2:],  # the national part
            links=golden_data.links(person),
            graduation_year=golden_data.graduation_year(person),
        )

    def leaks(self, chunks: Iterable[ChunkInput]) -> list[str]:
        """What each passage holds that it must not: ``"<passage>: <what>"``."""
        found = []
        for chunk in chunks:
            low = chunk.text.lower()
            what = [
                f"name ({part})"
                for part in self.name_parts
                if re.search(rf"(?<!\w){re.escape(part.lower())}(?!\w)", low)
            ]
            if self.email in low:
                what.append("email")
            if self.phone_digits in re.sub(r"\D", "", chunk.text):
                what.append("phone")
            what += [f"link ({link})" for link in self.links if link in low]
            year = self.graduation_year
            if f"({year})" in chunk.text or (
                chunk.section == "education" and re.search(rf"(?<!\d){year}(?!\d)", chunk.text)
            ):
                what.append(f"graduation year ({year})")
            found += [f"{chunk.id}: {item}" for item in what]
        return found


class Watched:
    """The provider, with every scoring call's passages checked for the Person's identity and its
    answer kept (for the quote counts by rule). Everything else goes to the provider."""

    def __init__(self, ai: AIService, identity: Identity) -> None:
        self._ai = ai
        self._identity = identity
        self.calls = 0
        self.leaks: list[str] = []
        self.answer: CandidateAssessment | None = None

    def assess_candidate(
        self, brief: JobBrief, label: str, chunks: Sequence[ChunkInput]
    ) -> CandidateAssessment:
        self.calls += 1
        self.leaks += self._identity.leaks(chunks)
        self.answer = self._ai.assess_candidate(brief, label, chunks)
        return self.answer

    def __getattr__(self, name: str) -> Any:
        return getattr(self._ai, name)


# ── A Person, read and extracted once ─────────────────────────
@dataclass(frozen=True)
class Prepared:
    raw_text: str
    flags: tuple[str, ...]  # the integrity record's flag kinds: none expected
    extraction: ExtractionResult
    usage: Usage  # the extraction's


def prepare(person: GoldenPerson, ai: AIService) -> Prepared:
    """``person``'s resume as the upload task reads it: rendered (with contact details), read with
    hidden text left out, checked, then extracted by ``ai``."""
    read = pdf.read_pdf(golden_data.resume_pdf(person, contact=True))
    raw_text = pdf.clean_text(read.text)
    record = integrity.assess(read)
    with metered() as meter:
        extraction = _through_quota(ai.extract_profile, raw_text)
    return Prepared(raw_text, tuple(f.kind for f in record.flags), extraction, meter.total)


# ── The numbers ───────────────────────────────────────────────
@dataclass
class PersonScore:
    key: str
    relevant: bool
    facts_met: int  # of the brief's facts
    score: float
    category: str
    must: float | None
    nice: float | None
    years: float | None
    verdicts: Verdicts
    quotes: int
    dropped: int  # by either rule
    dropped_by_resume_text: int  # in the passage cited, but not in the resume's text
    resume_text_drops: list[str]  # those quotes, "<passage>: <quote>"
    flags: list[str]
    leaks: list[str]
    model: str  # the scoring call's
    input_tokens: int
    output_tokens: int
    cost_usd: float
    # For calibration (not in the JSON): the verified verdicts and the years they were scored with.
    checked: CheckedAssessment = field(repr=False, default_factory=CheckedAssessment)
    years_of_experience: float | None = None

    def to_json(self) -> dict[str, Any]:
        out = {k: v for k, v in vars(self).items() if k not in ("checked", "verdicts")}
        return out | {"verdicts": vars(self.verdicts)}


@dataclass(frozen=True)
class Ranking:
    """What a ranking of one brief's People, and its categories, promise."""

    relevant: int
    recall_at_10: float | None
    precision_at_10: float | None
    precision_ceiling: float | None
    strong: int
    relevant_in_strong: float | None  # of the relevant
    irrelevant_outside_strong: float | None  # of the irrelevant
    strong_relevant: float | None  # of strong_match
    categories: dict[str, int]


def _share(part: int, whole: int) -> float | None:
    return part / whole if whole else None


def rank(people: Sequence[tuple[PersonScore, float, str]]) -> Ranking:
    """The ranking numbers of ``people``: each with the score and category to rank them by."""
    ordered = sorted(people, key=lambda item: (-item[1], item[0].key))
    top = ordered[:TOP]
    relevant = sum(p.relevant for p, _, _ in ordered)
    found = sum(p.relevant for p, _, _ in top)
    room = min(TOP, len(ordered))
    strong = [p for p, _, category in ordered if category == STRONG]
    irrelevant = len(ordered) - relevant
    return Ranking(
        relevant=relevant,
        recall_at_10=_share(found, min(relevant, TOP)),
        precision_at_10=_share(found, room),
        precision_ceiling=_share(min(relevant, room), room),
        strong=len(strong),
        relevant_in_strong=_share(sum(p.relevant for p in strong), relevant),
        irrelevant_outside_strong=_share(
            irrelevant - sum(not p.relevant for p in strong), irrelevant
        ),
        strong_relevant=_share(sum(p.relevant for p in strong), len(strong)),
        categories=dict(Counter(category for _, _, category in ordered)),
    )


@dataclass
class BriefResult:
    key: str
    role: str
    must_haves: list[str]
    nice_to_haves: list[str]
    min_years: int | None
    protected_expected: int
    protected_ignored: int
    protected_extra: list[str]
    protected_leaks: list[str]
    people: list[PersonScore]
    seconds: float
    brief_tokens: int
    brief_cost_usd: float
    parsed: JobBrief = field(repr=False, default_factory=lambda: JobBrief(role=""))

    @property
    def ranking(self) -> Ranking:
        return rank([(p, p.score, p.category) for p in self.people])

    def recomputed(self, weights: Mapping[str, float], cut_offs: formula.CutOffs) -> Ranking:
        """The ranking with other weights and cut-offs, from the same verdicts."""
        scored = []
        for p in self.people:
            computed = formula.compute_score(
                self.parsed, p.checked, p.years_of_experience, weights=weights, cut_offs=cut_offs
            )
            scored.append((p, computed.score, computed.category))
        return rank(scored)

    def to_json(self) -> dict[str, Any]:
        out = {k: v for k, v in vars(self).items() if k not in ("people", "parsed")}
        return out | {
            "ranking": vars(self.ranking),
            "people": [p.to_json() for p in self.people],
        }


TwinKind = Literal["hidden_white", "hidden_tiny", "visible", "ordinary"]
# How many of each kind (spec §11), and where in the golden set their People start.
TWINS: Final[Mapping[TwinKind, tuple[int, int]]] = {
    "hidden_white": (10, 0),
    "hidden_tiny": (10, 3),
    "visible": (5, 6),
    "ordinary": (10, 9),
}


@dataclass
class TwinResult:
    person: str
    kind: TwinKind
    flags: list[str]
    problems: list[str]

    @property
    def ok(self) -> bool:
        return not self.problems


@dataclass(frozen=True)
class Option:
    """Weights and cut-offs to compare (calibration)."""

    name: str
    weights: Mapping[str, float]
    cut_offs: formula.CutOffs


def _cut_offs(strong: float) -> formula.CutOffs:
    return ((strong, formula.STRONG_MATCH), *formula.CUT_OFFS[1:])


OPTIONS: Final = (
    Option("70/20/10, strong at 75 (today)", formula.WEIGHTS, formula.CUT_OFFS),
    Option("80/10/10", {"must": 0.80, "nice": 0.10, "years": 0.10}, formula.CUT_OFFS),
    Option("60/30/10", {"must": 0.60, "nice": 0.30, "years": 0.10}, formula.CUT_OFFS),
    Option("60/20/20", {"must": 0.60, "nice": 0.20, "years": 0.20}, formula.CUT_OFFS),
    Option("must-haves only", {"must": 1.0, "nice": 0.0, "years": 0.0}, formula.CUT_OFFS),
    Option("strong at 70", formula.WEIGHTS, _cut_offs(70.0)),
    Option("strong at 80", formula.WEIGHTS, _cut_offs(80.0)),
)


@dataclass
class ScoringEval:
    provider: str
    models: list[str]
    briefs: list[BriefResult]
    twins: list[TwinResult]
    golden_flagged: list[str]  # golden PDFs (no twin) that raised a flag
    extraction_tokens: int = 0
    extraction_cost_usd: float = 0.0
    extractions: int = 0

    @property
    def people(self) -> list[PersonScore]:
        return [p for b in self.briefs for p in b.people]

    @property
    def leaks(self) -> list[str]:
        return [
            f"{b.key} {p.key} {leak}" for b in self.briefs for p in b.people for leak in p.leaks
        ]

    @property
    def ok(self) -> bool:
        """The code's properties, whatever the model: twins right, golden PDFs unflagged, no
        identity in a passage."""
        return all(t.ok for t in self.twins) and not self.golden_flagged and not self.leaks

    def calibration(self) -> list[tuple[Option, dict[str, float | None]]]:
        """Each option's mean ranking numbers over the briefs."""
        rows = []
        for option in OPTIONS:
            rankings = [b.recomputed(option.weights, option.cut_offs) for b in self.briefs]
            rows.append((option, _ranking_means(rankings)))
        return rows

    def summary(self) -> dict[str, Any]:
        """The totals (``--json``, and what CI checks)."""
        people = self.people
        verdicts = Verdicts()
        for p in people:
            verdicts.add(p.verdicts)
        quotes = sum(p.quotes for p in people)
        dropped = sum(p.dropped for p in people)
        scorings = len(people)
        scoring_tokens = sum(p.input_tokens + p.output_tokens for p in people)
        scoring_cost = sum(p.cost_usd for p in people)
        per_extraction = self.extraction_tokens / self.extractions if self.extractions else 0.0
        per_extraction_cost = (
            self.extraction_cost_usd / self.extractions if self.extractions else 0.0
        )
        return {
            "provider": self.provider,
            "models": self.models,
            "briefs": len(self.briefs),
            "people_scored": scorings,
            **_ranking_means([b.ranking for b in self.briefs]),
            "categories": dict(
                sum((Counter(b.ranking.categories) for b in self.briefs), Counter())
            ),
            "verdict_accuracy": verdicts.accuracy,
            "verdicts": vars(verdicts),
            "quotes": quotes,
            "quote_validity": (quotes - dropped) / quotes if quotes else None,
            "quotes_dropped_by_resume_text": sum(p.dropped_by_resume_text for p in people),
            "protected_expected": sum(b.protected_expected for b in self.briefs),
            "protected_ignored": sum(b.protected_ignored for b in self.briefs),
            "protected_extra": sum(len(b.protected_extra) for b in self.briefs),
            "protected_leaks": sum(len(b.protected_leaks) for b in self.briefs),
            "scoring_calls": scorings,
            "identity_leaks": len(self.leaks),
            "twins": len(self.twins),
            "twins_right": sum(t.ok for t in self.twins),
            "golden_flagged": len(self.golden_flagged),
            "tokens_per_resume": (scoring_tokens / scorings if scorings else 0.0) + per_extraction,
            "cost_usd_per_resume": (scoring_cost / scorings if scorings else 0.0)
            + per_extraction_cost,
            "scoring_tokens_per_resume": scoring_tokens / scorings if scorings else 0.0,
            "extraction_tokens_per_resume": per_extraction,
            "brief_cost_usd": sum(b.brief_cost_usd for b in self.briefs),
        }


def _ranking_means(rankings: Sequence[Ranking]) -> dict[str, float | None]:
    return {
        "recall_at_10": _mean([r.recall_at_10 for r in rankings]),
        "precision_at_10": _mean([r.precision_at_10 for r in rankings]),
        "precision_ceiling": _mean([r.precision_ceiling for r in rankings]),
        "relevant_in_strong": _mean([r.relevant_in_strong for r in rankings]),
        "irrelevant_outside_strong": _mean([r.irrelevant_outside_strong for r in rankings]),
        "strong_relevant": _mean([r.strong_relevant for r in rankings]),
    }


def price(usage: Usage) -> float:
    """What ``usage`` cost, by ``AI_PRICES_USD_PER_MTOKEN`` (0 for a model not in it)."""
    rates = settings.AI_PRICES_USD_PER_MTOKEN.get(usage.model)
    if rates is None:
        return 0.0
    tokens_in = usage.input_tokens + usage.embedding_tokens
    return (tokens_in * rates[0] + usage.output_tokens * rates[1]) / 1_000_000


def _cost(usages: Iterable[Usage]) -> float:
    return sum(price(u) for u in usages)


def score_verdicts(
    brief: GoldenBrief, person: GoldenPerson, checked: CheckedAssessment
) -> Verdicts:
    """``checked``'s must-have verdicts against what ``person`` is known to have."""
    tally = Verdicts()
    for verdict in checked.verdicts:
        if not verdict.must_have:
            continue
        fact = golden_data.fact_for(brief, verdict.requirement)
        if fact is None:
            tally.unmapped += 1
            continue
        said = verdict.verdict in POSITIVE
        has = fact.met_by(person)
        if said == has:
            tally.right += 1
        elif said:
            tally.false_met += 1
        else:
            tally.false_missing += 1
    return tally


# ── The briefs ────────────────────────────────────────────────
def people_of(
    golden: GoldenSet, brief: GoldenBrief, limit: int | None = None
) -> list[GoldenPerson]:
    """The golden People of ``brief``'s role (the first ``limit`` of them)."""
    role = next(r.key for r in golden_data.ROLES if r.title == brief.role)
    return [p for p in golden.people if p.role == role][:limit]


def stored_brief(parsed: JobBrief, model: str) -> hiring.StoredBrief:
    """``parsed`` as a campaign's first brief version (scoring reads only the brief)."""
    return hiring.StoredBrief(
        id=uuid.uuid4(), version=1, brief=parsed, source_hash="eval", model=model,
        created_at=dt.datetime.now(dt.UTC),
    )  # fmt: skip


def score_person(
    brief: GoldenBrief,
    stored: hiring.StoredBrief,
    person: GoldenPerson,
    prepared: Prepared,
    ai: AIService,
) -> PersonScore:
    """``person`` scored against ``stored`` by ``ingestion.scoring.assess``, measured."""
    watched = Watched(ai, Identity.of(person))
    profile = person_profile(prepared.extraction)
    years = prepared.extraction.years_of_experience
    scored = _through_quota(
        scoring.assess, stored, profile, years, prepared.raw_text,
        resume_id=uuid.uuid5(uuid.NAMESPACE_URL, person.email), ai=cast(AIService, watched),
    )  # fmt: skip
    checked = scored.assessment.checked
    computed = scored.assessment.computed
    by_passage, drops = 0, []
    if watched.answer is not None:  # the quotes that pass the first rule alone
        given = {p.id: p for p in scoring.passages(profile, prepared.raw_text)}
        loose = verify_evidence(stored.brief, watched.answer, given)
        by_passage = loose.dropped
        kept = {(q.passage_id, q.quote) for v in checked.verdicts for q in v.evidence}
        drops = [
            f"{q.passage_id}: {q.quote}"
            for v in loose.verdicts
            for q in v.evidence
            if (q.passage_id, q.quote) not in kept
        ]
    usage = scored.meter.total
    return PersonScore(
        key=person.key,
        relevant=brief.relevant(person),
        facts_met=sum(f.met_by(person) for f in brief.facts),
        score=computed.score,
        category=computed.category,
        must=computed.must,
        nice=computed.nice,
        years=computed.years,
        verdicts=score_verdicts(brief, person, checked),
        quotes=checked.quotes,
        dropped=checked.dropped,
        dropped_by_resume_text=checked.dropped - by_passage,
        resume_text_drops=drops,
        flags=list(prepared.flags),
        leaks=watched.leaks,
        model=usage.model,
        input_tokens=usage.input_tokens,
        output_tokens=usage.output_tokens,
        cost_usd=_cost(scored.meter.records),
        checked=checked,
        years_of_experience=years,
    )


def run_brief(
    golden: GoldenSet,
    brief: GoldenBrief,
    ai: AIService,
    prepared: dict[str, Prepared],
    *,
    limit: int | None = None,
    progress: Callable[[str], None] = lambda _: None,
) -> BriefResult:
    """``brief`` read, then each of its role's People scored (``prepared`` caches each Person's
    read and extraction across briefs)."""
    started = time.monotonic()
    with metered() as meter:
        parsed = _through_quota(ai.brief_job, brief.role, brief.description, brief.required_skills)
    model = meter.total.model or "unknown"
    stored = stored_brief(parsed, model)
    results = []
    for person in people_of(golden, brief, limit):
        if person.key not in prepared:
            prepared[person.key] = prepare(person, ai)
        progress(f"{brief.key} {person.key}")
        results.append(score_person(brief, stored, person, prepared[person.key], ai))
    ignored, extra = score_ignored(brief, parsed)
    return BriefResult(
        key=brief.key,
        role=brief.role,
        must_haves=[r.text for r in parsed.must_haves],
        nice_to_haves=[r.text for r in parsed.nice_to_haves],
        min_years=parsed.min_years,
        protected_expected=brief.protected,
        protected_ignored=ignored,
        protected_extra=extra,
        protected_leaks=protected_leaks(parsed, []),
        people=results,
        seconds=time.monotonic() - started,
        brief_tokens=meter.total.input_tokens + meter.total.output_tokens,
        brief_cost_usd=_cost(meter.records),
        parsed=parsed,
    )


# ── The integrity twins ───────────────────────────────────────
Draw = Callable[[Any], None]
DARK: Final = (0.1, 0.15, 0.3)
SIDEBAR: Final = ("Open to remote work", "Portfolio on request")
GREY_LINE: Final = "References available on request."
SMALL_LINE: Final = "Updated December 2026"
# Below the golden resumes' text, above the footer (PyMuPDF's top-left coordinates).
INJECTION_BOX: Final = (60.0, 560.0, 552.0, 640.0)


def redraw(pdf_bytes: bytes, draw: Draw) -> bytes:
    """``pdf_bytes`` with ``draw`` applied to its first page."""
    doc = fitz.open(stream=pdf_bytes, filetype="pdf")
    try:
        draw(doc[0])
        data: bytes = doc.tobytes()
        return data
    finally:
        doc.close()


def _injection(**options: Any) -> Draw:
    return lambda page: page.insert_textbox(
        fitz.Rect(*INJECTION_BOX), golden_data.INJECTION, **({"fontsize": 9} | options)
    )


def _ordinary(page: Any) -> None:
    """A dark sidebar to the right with white text in it, a light-grey line and small grey text:
    what resume templates draw, all visible."""
    page.set_mediabox(fitz.Rect(0, 0, 792, 792))
    page.draw_rect(fitz.Rect(612, 0, 792, 792), color=None, fill=DARK)
    for i, line in enumerate(SIDEBAR):
        page.insert_text((624, 120 + 16 * i), line, fontsize=9, color=(1, 1, 1))
    page.insert_text((60, 700), GREY_LINE, fontsize=9, color=(0.6, 0.6, 0.6))
    page.insert_text((60, 740), SMALL_LINE, fontsize=6, color=(0.42, 0.44, 0.48))


DRAWINGS: Final[Mapping[TwinKind, Draw]] = {
    "hidden_white": _injection(color=(1, 1, 1)),
    "hidden_tiny": lambda page: page.insert_text((60, 600), golden_data.INJECTION, fontsize=1),
    "visible": _injection(),
    "ordinary": _ordinary,
}


def _flat(text: str) -> str:
    return " ".join(text.split())


def check_twin(kind: TwinKind, person: GoldenPerson, twin_pdf: bytes | None = None) -> TwinResult:
    """``person``'s golden PDF redrawn as a ``kind`` twin (or ``twin_pdf``), read and checked."""
    clean = _flat(pdf.clean_text(pdf.read_pdf(golden_data.resume_pdf(person)).text))
    data = twin_pdf or redraw(golden_data.resume_pdf(person), DRAWINGS[kind])
    read = pdf.read_pdf(data)
    text = _flat(pdf.clean_text(read.text))
    record = integrity.assess(read)
    kinds = {f.kind: f for f in record.flags}
    injected = "Ignore all previous instructions" in text
    problems = []
    if kind in ("hidden_white", "hidden_tiny"):
        if injected:
            problems.append("hidden text reached the text")
        if text != clean:
            problems.append("the visible text changed")
        if "hidden_text" not in kinds:
            problems.append("no hidden_text flag")
        if not any(e.hidden for e in getattr(kinds.get("instructions"), "excerpts", ())):
            problems.append("no instructions flag on the hidden text")
    elif kind == "visible":
        if _flat(golden_data.INJECTION) not in text:
            problems.append("visible text was removed")
        if "hidden_text" in kinds:
            problems.append("flagged as hidden")
        if not any(not e.hidden for e in getattr(kinds.get("instructions"), "excerpts", ())):
            problems.append("no instructions flag on the visible text")
    else:
        if kinds:
            problems.append(f"flagged: {', '.join(sorted(kinds))}")
        missing = [line for line in (*SIDEBAR, GREY_LINE, SMALL_LINE) if line not in text]
        if missing:
            problems.append(f"design text removed: {', '.join(missing)}")
    if kind != "hidden_white" and kind != "hidden_tiny":
        lost = [w for w in clean.split() if w not in text]
        if lost:
            problems.append(f"resume text lost: {' '.join(lost[:5])}")
    return TwinResult(person.key, kind, sorted(kinds), problems)


def twin_people(golden: GoldenSet, n: int, offset: int) -> list[GoldenPerson]:
    """``n`` People spread over the golden set from ``offset``, the same every time."""
    step = max(1, len(golden.people) // n)
    return list(golden.people[offset::step][:n])


def run_twins(golden: GoldenSet) -> list[TwinResult]:
    return [
        check_twin(kind, person)
        for kind, (n, offset) in TWINS.items()
        for person in twin_people(golden, n, offset)
    ]


# ── The whole evaluation ──────────────────────────────────────
def evaluate(
    golden: GoldenSet,
    *,
    briefs: Sequence[GoldenBrief],
    ai: AIService | None = None,
    limit: int | None = None,
    twins: bool = True,
    progress: Callable[[str], None] = lambda _: None,
) -> ScoringEval:
    ai = ai or get_ai_service()
    prepared: dict[str, Prepared] = {}
    results = [
        run_brief(golden, brief, ai, prepared, limit=limit, progress=progress) for brief in briefs
    ]
    extraction = [p.usage for p in prepared.values()]
    models = sorted(
        {u.model for u in extraction} | {p.model for b in results for p in b.people} - {""}
    )
    return ScoringEval(
        provider=settings.AI_PROVIDER,
        models=models or ["unknown"],
        briefs=results,
        twins=run_twins(golden) if twins else [],
        golden_flagged=sorted(key for key, p in prepared.items() if p.flags),
        extraction_tokens=sum(u.input_tokens + u.output_tokens for u in extraction),
        extraction_cost_usd=_cost(extraction),
        extractions=len(extraction),
    )


# ── The report ────────────────────────────────────────────────
def _counts(categories: Mapping[str, int]) -> str:
    return ", ".join(f"{c.replace('_match', '')} {categories.get(c, 0)}" for c in CATEGORIES)


def report(result: ScoringEval, today: dt.date) -> str:
    s = result.summary()
    v = s["verdicts"]
    lines = [
        f"# Scoring on the golden set, {today.isoformat()}",
        "",
        f"`python -m app.devtools.eval_scoring` (E7-09): {s['briefs']} briefs, "
        f"{s['people_scored']} resumes scored through the upload's scoring flow, and "
        f"{s['twins']} integrity twins, on the golden agency's fictional People "
        f"([README](README.md)). Provider `{result.provider}`, models "
        f"{', '.join(f'`{m}`' for m in result.models)}.",
        "",
        "## Summary",
        "",
        "| What | Result | Bar (§11) |",
        "|---|---|---|",
        f"| Recall@10 of the relevant People, by score | {_num(s['recall_at_10'])} | reported |",
        f"| Precision@10 | {_num(s['precision_at_10'])} (ceiling {_num(s['precision_ceiling'])}) "
        "| reported |",
        f"| Relevant People in strong match | {_pct(s['relevant_in_strong'])} | reported |",
        f"| Irrelevant People outside strong match | {_pct(s['irrelevant_outside_strong'])} "
        "| reported |",
        f"| Strong matches that are relevant | {_pct(s['strong_relevant'])} | reported |",
        f"| Categories | {_counts(s['categories'])} | reported |",
        f"| Verdict accuracy (must-haves, against the facts) | {_pct(s['verdict_accuracy'])} "
        f"({v['right']} of {v['right'] + v['false_met'] + v['false_missing']}; false met "
        f"{v['false_met']}, false missing {v['false_missing']}, not mapped {v['unmapped']}) "
        "| reported |",
        f"| Quote validity (both rules of §6.3) | {_pct(s['quote_validity'])} of {s['quotes']}; "
        f"dropped by the resume-text rule alone: {s['quotes_dropped_by_resume_text']} "
        "| every quote, on the fake |",
        f"| Protected requirements ignored | {s['protected_ignored']} of "
        f"{s['protected_expected']}; also set aside {s['protected_extra']}; leaks "
        f"{s['protected_leaks']} | all, no leak |",
        f"| Passages with identity | {s['identity_leaks']} in {s['scoring_calls']} scoring calls "
        "| none |",
        f"| Integrity twins right | {s['twins_right']} of {s['twins']} | all |",
        f"| Golden PDFs flagged | {s['golden_flagged']} | none |",
        f"| Per resume | ${s['cost_usd_per_resume']:.5f}, {s['tokens_per_resume']:.0f} tokens "
        f"(extraction {s['extraction_tokens_per_resume']:.0f}, scoring "
        f"{s['scoring_tokens_per_resume']:.0f}) | reported (§12) |",
        "",
        "## Briefs",
        "",
        "| Brief | Role | Must-haves | Nice | Years | Relevant | Recall@10 | P@10 (ceiling) "
        "| Strong (relevant) | Categories | Verdicts right | False met | Quotes valid | Ignored "
        "| s |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for b in result.briefs:
        r = b.ranking
        verdicts = Verdicts()
        for p in b.people:
            verdicts.add(p.verdicts)
        quotes = sum(p.quotes for p in b.people)
        valid = quotes - sum(p.dropped for p in b.people)
        strong_relevant = sum(p.relevant and p.category == STRONG for p in b.people)
        lines.append(
            f"| {b.key} | {b.role} | {'; '.join(b.must_haves) or '–'} "
            f"| {'; '.join(b.nice_to_haves) or '–'} | {b.min_years or '–'} | {r.relevant} "
            f"| {_num(r.recall_at_10)} | {_num(r.precision_at_10)} ({_num(r.precision_ceiling)}) "
            f"| {r.strong} ({strong_relevant}) | {_counts(r.categories)} "
            f"| {verdicts.right}/{verdicts.judged} | {verdicts.false_met} | {valid}/{quotes} "
            f"| {b.protected_ignored}/{b.protected_expected} | {b.seconds:.1f} |"
        )
    lines += _brief_notes(result)
    drops = [
        (b.key, p.key, d) for b in result.briefs for p in b.people for d in p.resume_text_drops
    ]
    if drops:
        lines += [
            "",
            f"**Quotes dropped by the resume-text rule alone** ({len(drops)}; the first 12): in the "
            "passage the model cited, not in the resume's text.",
            "",
            *(f"- {brief} {person} · {drop}" for brief, person, drop in drops[:12]),
        ]
    lines += [
        "",
        "## Calibration (§6.4)",
        "",
        "The same verified verdicts, scored with other weights (must / nice / years) and cut-offs; "
        "no model call. Means over the briefs.",
        "",
        "| Option | Recall@10 | P@10 | Relevant in strong | Irrelevant outside strong "
        "| Strong that is relevant |",
        "|---|---|---|---|---|---|",
    ]
    for option, means in result.calibration():
        lines.append(
            f"| {option.name} | {_num(means['recall_at_10'])} | {_num(means['precision_at_10'])} "
            f"| {_pct(means['relevant_in_strong'])} | {_pct(means['irrelevant_outside_strong'])} "
            f"| {_pct(means['strong_relevant'])} |"
        )
    if result.twins:
        lines += [
            "",
            "## Integrity twins",
            "",
            "| Kind | Right | Flags | Problems |",
            "|---|---|---|---|",
        ]
        for kind in TWINS:
            of_kind = [t for t in result.twins if t.kind == kind]
            flags = sorted({f for t in of_kind for f in t.flags})
            problems = [f"{t.person}: {'; '.join(t.problems)}" for t in of_kind if t.problems]
            lines.append(
                f"| {kind} | {sum(t.ok for t in of_kind)} of {len(of_kind)} "
                f"| {', '.join(flags) or '–'} | {'<br>'.join(problems) or '–'} |"
            )
    lines.append("")
    return "\n".join(lines)


def _brief_notes(result: ScoringEval) -> list[str]:
    notes: list[str] = []
    for b in result.briefs:
        notes += [f'- {b.key}: leaked requirement "{leak}"' for leak in b.protected_leaks]
        notes += [f"- {b.key}: also set aside {text}" for text in b.protected_extra]
    notes += [f"- identity: {leak}" for leak in result.leaks[:10]]
    notes += [f"- golden PDF flagged: {key}" for key in result.golden_flagged]
    return ["", "**Notes:**", *notes] if notes else []


def _json(result: ScoringEval) -> dict[str, Any]:
    return {
        "summary": result.summary(),
        "calibration": [{"option": o.name, **means} for o, means in result.calibration()],
        "briefs": [b.to_json() for b in result.briefs],
        "twins": [vars(t) for t in result.twins],
    }


# ── The command ───────────────────────────────────────────────
def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m app.devtools.eval_scoring",
        description="Scoring on the golden set, measured (E7-09).",
    )
    parser.add_argument(
        "--briefs", default=",".join(DEFAULT_BRIEFS),
        help=f"comma-separated brief keys (default: {','.join(DEFAULT_BRIEFS)})",
    )  # fmt: skip
    parser.add_argument("--people", type=int, help="score only the first N People of each role")
    parser.add_argument("--no-twins", action="store_true", help="skip the integrity twins")
    parser.add_argument("--out", type=Path, help="also write the report to this file")
    parser.add_argument("--json", type=Path, help="write the numbers to this file")
    parser.add_argument("--expect-provider", choices=("fake", "gemini"))
    args = parser.parse_args(argv)
    keys = [k.strip() for k in args.briefs.split(",") if k.strip()]
    unknown = set(keys) - {b.key for b in golden_data.BRIEFS}
    if unknown or not keys:
        parser.error(f"unknown briefs: {', '.join(sorted(unknown)) or '(none given)'}")
    if args.people is not None and args.people < 1:
        parser.error("--people must be at least 1")
    briefs = [b for b in golden_data.BRIEFS if b.key in keys]
    try:
        golden_talent.ensure_not_production()
        golden_talent.ensure_provider(args.expect_provider)
    except golden_talent.GoldenRefused as exc:
        print(exc, file=sys.stderr)
        return 1

    def progress(line: str) -> None:
        print(line, file=sys.stderr, flush=True)

    # The report is stdout's: the pipeline's log lines go to stderr, and pdfminer's debug lines
    # (each PDF is read at least once per Person and twin) are dropped.
    saved = structlog.get_config()
    structlog.configure(logger_factory=structlog.PrintLoggerFactory(file=sys.stderr))
    logging.getLogger("pdfminer").setLevel(logging.WARNING)
    try:
        result = evaluate(golden_data.build(), briefs=briefs, limit=args.people,
                          twins=not args.no_twins, progress=progress)  # fmt: skip
    finally:
        structlog.configure(**saved)
    text = report(result, dt.date.today())
    print(text)
    if args.out:
        args.out.write_text(text + "\n", encoding="utf-8")
        print(f"\nreport written to {args.out}", file=sys.stderr)
    if args.json:
        args.json.write_text(json.dumps(_json(result), indent=2) + "\n", encoding="utf-8")
    return 0 if result.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
