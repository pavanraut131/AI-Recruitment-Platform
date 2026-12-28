"""The rediscovery agent's four model calls (E8-03, spec EPIC-06-08 §7.4). Private to ``ai``.

Both providers run the same code here; only the answer differs. A call:

1. puts its inputs in the shape the model sees (:class:`ModelCall`): requirement ids ``m1``…
   and ``n1``…, chunk keys ``k1``… instead of the caller's chunk ids, candidate labels, never a
   name, contact or database id;
2. renders its versioned prompt with a fresh fence boundary (:mod:`app.modules.ai.prompts`);
3. asks the provider (a :data:`Responder`: Gemini, or the fake's rules and script) for the
   answer's text;
4. parses and validates it against the call's output model. An answer that is not valid JSON or
   doesn't fit gets **one repair attempt**: the same prompt again, with what was wrong (field
   paths and fixed messages, never the answer's text). A second invalid answer raises
   :class:`~app.modules.ai.service.AIInvalidOutput`;
5. cleans the result in code (work authorisation, which résumés rarely state, is marked not
   ``searchable``: queries and assessments leave it out); ids the caller didn't give are dropped
   or mapped to ``None``,
   lists are capped, a requirement about a protected attribute is moved to the ignored list
   whatever the model said, and a query that names one, or work authorisation, is dropped
   (:mod:`app.modules.ai.protected`).

The model can do nothing but return such an object: no tools, no URLs, no writes.
"""

import json
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from typing import Any, Literal, TypeVar

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from app.modules.ai import prompts
from app.modules.ai.protected import is_work_authorisation, protected_attribute
from app.modules.ai.schemas import (
    MAX_MUST_HAVES,
    MAX_NICE_TO_HAVES,
    CandidateAssessment,
    ChunkInput,
    EvidenceQuote,
    IgnoredRequirement,
    JobBrief,
    OutreachCandidate,
    OutreachDraft,
    OutreachLine,
    PlannedQuery,
    ProtectedAttribute,
    Requirement,
    RequirementKind,
    RequirementVerdict,
    Seniority,
    Verdict,
)
from app.modules.ai.service import AIInvalidOutput

T = TypeVar("T", bound=BaseModel)

CallName = Literal["brief_job", "plan_queries", "assess_candidate", "draft_outreach"]

MAX_QUERIES = 5
MAX_QUERY_CHARS = 200
MAX_REQUIREMENT_CHARS = 120
MAX_QUOTES_PER_VERDICT = 3
MAX_QUOTE_CHARS = 1000  # the caller's check keeps 8-300 (spec §7.5); longer is surely invented
MAX_TEMPLATE_CHARS = 2000
MAX_LINE_CHARS = 300
MAX_PROBLEMS = 5


# ── What the model returns (its response schema) ─────────────


class _Output(BaseModel):
    model_config = ConfigDict(extra="ignore")


class RequirementOut(_Output):
    text: str = Field(min_length=1)
    kind: RequirementKind


class IgnoredOut(_Output):
    text: str = Field(min_length=1)
    attribute: ProtectedAttribute


class BriefOut(_Output):
    must_haves: list[RequirementOut]
    nice_to_haves: list[RequirementOut] = []
    seniority: Seniority | None = None
    min_years: int | None = Field(default=None, ge=0, le=50)
    ignored: list[IgnoredOut] = []


class QueryOut(_Output):
    text: str = Field(min_length=1)
    covers: list[str] = []


class QueriesOut(_Output):
    queries: list[QueryOut] = Field(min_length=1)


class QuoteOut(_Output):
    chunk: str
    quote: str = Field(min_length=1)


class VerdictOut(_Output):
    requirement_id: str
    verdict: Verdict
    evidence: list[QuoteOut] = []


class AssessmentOut(_Output):
    verdicts: list[VerdictOut]


_PLACEHOLDER = re.compile(r"\{([^{}]*)\}")
_PLACEHOLDERS = {"first_name", "recruiter_name"}


class LineOut(_Output):
    label: str
    line: str = Field(min_length=1)


class OutreachOut(_Output):
    template: str = Field(min_length=1, max_length=MAX_TEMPLATE_CHARS)
    lines: list[LineOut] = []

    @field_validator("template")
    @classmethod
    def _placeholders(cls, template: str) -> str:
        # The template is filled with str.format-like substitution later: only the two
        # placeholders, each present, and no stray braces.
        names = set(_PLACEHOLDER.findall(template))
        if names != _PLACEHOLDERS:
            raise ValueError("must contain {first_name} and {recruiter_name} and no other {}")
        if _PLACEHOLDER.sub("", template).count("{") or _PLACEHOLDER.sub("", template).count("}"):
            raise ValueError("must contain no braces other than the two placeholders")
        return template


# ── One call ─────────────────────────────────────────────────


@dataclass(frozen=True)
class ModelCall:
    """One request to the model: the prompt and, for the fake provider, the same inputs as data
    (in the model's view: keys and labels, not the caller's ids). ``attempt`` is 2 for the
    repair request."""

    name: CallName
    version: str
    prompt: str
    output: type[BaseModel]
    inputs: dict[str, Any] = field(default_factory=dict)
    attempt: int = 1


Responder = Callable[[ModelCall], str]
"""Asks the provider for one answer's text. Reports the call's usage itself."""


def _problems(error: Exception) -> list[str]:
    """What was wrong with an answer, without any of its text."""
    if isinstance(error, ValidationError):
        problems = [
            f"{'.'.join(str(p) for p in e['loc']) or 'answer'}: {e['msg']}"
            for e in error.errors(include_input=False, include_url=False, include_context=False)
        ]
        return problems[:MAX_PROBLEMS]
    return ["the answer is not a valid JSON object"]


def _parse(text: str, output: type[T]) -> T:
    data = json.loads(_strip_code_fence(text))
    return output.model_validate(data)


def _strip_code_fence(text: str) -> str:
    """The JSON inside a Markdown code fence, if the model wrapped it in one."""
    stripped = text.strip()
    match = re.fullmatch(r"```(?:json)?\s*(.*?)\s*```", stripped, re.DOTALL)
    return match.group(1) if match else stripped


def ask(respond: Responder, call: ModelCall, output: type[T]) -> T:
    """The call's validated answer, with one repair attempt (see the module docstring)."""
    try:
        return _parse(respond(call), output)
    except (ValueError, ValidationError) as first:  # json.JSONDecodeError is a ValueError
        repair = replace(
            call, prompt=prompts.build_repair_prompt(call.prompt, _problems(first)), attempt=2
        )
        try:
            return _parse(respond(repair), output)
        except (ValueError, ValidationError) as second:
            raise AIInvalidOutput(
                f"{call.name}: the model's answer was invalid twice "
                f"({'; '.join(_problems(second))})"
            ) from second


def _call(name: CallName, output: type[BaseModel], prompt: str, **inputs: Any) -> ModelCall:
    return ModelCall(
        name=name, version=prompts.PROMPT_VERSIONS[name], prompt=prompt, output=output,
        inputs=inputs,
    )  # fmt: skip


def _clean(text: str, limit: int) -> str:
    return " ".join(text.split())[:limit]


def _requirement_views(requirements: Sequence[Requirement]) -> list[dict[str, str]]:
    return [{"id": r.id, "kind": r.kind, "text": r.text} for r in requirements]


# ── brief_job ────────────────────────────────────────────────


def brief_job(
    respond: Responder, role: str, description: str | None, required_skills: Sequence[str]
) -> JobBrief:
    skills = [s for s in (_clean(s, MAX_REQUIREMENT_CHARS) for s in required_skills) if s]
    boundary = prompts.new_boundary(role, description or "", *skills)
    prompt = prompts.build_brief_job_prompt(boundary, role, skills, description)
    call = _call(
        "brief_job", BriefOut, prompt, role=role, description=description, required_skills=skills
    )
    answer = ask(respond, call, BriefOut)
    return _brief(role, answer)


def _brief(role: str, answer: BriefOut) -> JobBrief:
    ignored: list[IgnoredRequirement] = []
    seen_ignored: set[str] = set()

    def ignore(text: str, attribute: ProtectedAttribute) -> None:
        if text.casefold() not in seen_ignored:
            seen_ignored.add(text.casefold())
            ignored.append(IgnoredRequirement(text=text, attribute=attribute))

    for item in answer.ignored:
        ignore(_clean(item.text, MAX_REQUIREMENT_CHARS), item.attribute)

    seen: set[str] = set()

    def keep(items: Sequence[RequirementOut], prefix: str, limit: int) -> list[Requirement]:
        kept: list[Requirement] = []
        for item in items:
            text = _clean(item.text, MAX_REQUIREMENT_CHARS)
            if not text or text.casefold() in seen:
                continue
            attribute = protected_attribute(text)
            if attribute is not None:  # the code check backs the instruction (spec §10.4)
                ignore(text, attribute)
                continue
            seen.add(text.casefold())
            if len(kept) < limit:
                kept.append(
                    Requirement(
                        id=f"{prefix}{len(kept) + 1}",
                        text=text,
                        kind=item.kind,
                        searchable=not is_work_authorisation(text),
                    )
                )
        return kept

    return JobBrief(
        role=_clean(role, MAX_REQUIREMENT_CHARS),
        must_haves=keep(answer.must_haves, "m", MAX_MUST_HAVES),
        nice_to_haves=keep(answer.nice_to_haves, "n", MAX_NICE_TO_HAVES),
        seniority=answer.seniority,
        min_years=answer.min_years,
        ignored=ignored,
    )


# ── plan_queries ─────────────────────────────────────────────


def plan_queries(
    respond: Responder, brief: JobBrief, feedback: Sequence[str], tried: Sequence[str]
) -> list[PlannedQuery]:
    searchable = brief.searchable_requirements
    requirements = _requirement_views(searchable)
    weak = [r for r in requirements if r["id"].startswith("m") and r["id"] in set(feedback)]
    tried_texts = [_clean(t, MAX_QUERY_CHARS) for t in tried]
    boundary = prompts.new_boundary(brief.role, *(r["text"] for r in requirements), *tried_texts)
    prompt = prompts.build_plan_queries_prompt(
        boundary, brief.role, requirements, weak, tried_texts
    )
    call = _call(
        "plan_queries", QueriesOut, prompt,
        role=brief.role, requirements=requirements, weak=weak, tried=tried_texts,
    )  # fmt: skip
    answer = ask(respond, call, QueriesOut)

    known = {r.id for r in searchable}
    seen = {t.casefold() for t in tried_texts}
    queries: list[PlannedQuery] = []
    for item in answer.queries:
        text = _clean(item.text, MAX_QUERY_CHARS)
        if not text or text.casefold() in seen:
            continue
        if protected_attribute(text) is not None or is_work_authorisation(text):
            continue  # never search by a protected attribute, nor for what résumés don't state
        seen.add(text.casefold())
        covers = list(dict.fromkeys(c for c in item.covers if c in known))
        queries.append(PlannedQuery(text=text, covers=covers))
        if len(queries) == MAX_QUERIES:
            break
    return queries


# ── assess_candidate ─────────────────────────────────────────


def assess_candidate(
    respond: Responder, brief: JobBrief, label: str, chunks: Sequence[ChunkInput]
) -> CandidateAssessment:
    requirements = _requirement_views(brief.searchable_requirements)
    keys = {f"k{i}": chunk for i, chunk in enumerate(chunks, start=1)}
    views = [{"key": key, "section": c.section, "text": c.text} for key, c in keys.items()]
    boundary = prompts.new_boundary(*(r["text"] for r in requirements), *(c.text for c in chunks))
    prompt = prompts.build_assess_candidate_prompt(boundary, label, requirements, views)
    call = _call(
        "assess_candidate", AssessmentOut, prompt,
        label=label, requirements=requirements, chunks=views,
    )  # fmt: skip
    answer = ask(respond, call, AssessmentOut)

    given: dict[str, VerdictOut] = {}
    for item in answer.verdicts:
        given.setdefault(item.requirement_id, item)  # the first verdict on a requirement counts
    verdicts: list[RequirementVerdict] = []
    for requirement in brief.searchable_requirements:
        found = given.get(requirement.id)
        if found is None:
            verdicts.append(RequirementVerdict(requirement_id=requirement.id, verdict="missing"))
            continue
        evidence = [
            EvidenceQuote(
                chunk_id=keys[key].id if (key := _chunk_key(q.chunk)) in keys else None,
                quote=q.quote.strip()[:MAX_QUOTE_CHARS],
            )
            for q in found.evidence[:MAX_QUOTES_PER_VERDICT]
            if q.quote.strip()
        ]
        verdicts.append(
            RequirementVerdict(
                requirement_id=requirement.id, verdict=found.verdict, evidence=evidence
            )
        )
    return CandidateAssessment(verdicts=verdicts)


def _chunk_key(named: str) -> str:
    """The key a quote names, read leniently ("k2", "K2", "chunk k2"); it still has to be one
    of the keys given."""
    match = re.fullmatch(r"(?:chunk\s+)?(k\d+)", named.strip(), re.IGNORECASE)
    return match.group(1).lower() if match else named


# ── draft_outreach ───────────────────────────────────────────


def draft_outreach(
    respond: Responder, brief: JobBrief, suggestions: Sequence[OutreachCandidate]
) -> OutreachDraft:
    requirements = _requirement_views(brief.must_haves)
    candidates = [{"label": s.label, "evidence": list(s.evidence)} for s in suggestions]
    boundary = prompts.new_boundary(
        brief.role,
        *(r["text"] for r in requirements),
        *(q for s in suggestions for q in s.evidence),
    )
    prompt = prompts.build_draft_outreach_prompt(boundary, brief.role, requirements, candidates)
    call = _call(
        "draft_outreach", OutreachOut, prompt,
        role=brief.role, requirements=requirements, candidates=candidates,
    )  # fmt: skip
    answer = ask(respond, call, OutreachOut)

    labels = {s.label for s in suggestions}
    lines: dict[str, OutreachLine] = {}
    for item in answer.lines:
        label = item.label.strip()
        line = _clean(item.line, MAX_LINE_CHARS)
        if label in labels and label not in lines and line:
            lines[label] = OutreachLine(label=label, line=line)
    return OutreachDraft(template=answer.template.strip(), lines=list(lines.values()))
