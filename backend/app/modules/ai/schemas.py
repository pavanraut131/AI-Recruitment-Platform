"""ai data contracts: what the language model returns, and what it is asked about.

Public: other modules may import these (import-linter allows ``app.modules.ai.schemas``).
``ExtractionResult`` and ``ScoringResult`` moved here from ``app.schemas.candidate`` (E0-10)
unchanged; they are the shapes every :class:`~app.modules.ai.service.AIService` implementation
returns, whatever the provider. ``Embedding`` (E6-01) is what the embedding methods return.

**The agent's calls (E8-03, spec EPIC-06-08 §7.4).** ``JobBrief`` and its ``Requirement``s,
``PlannedQuery``, ``ChunkInput`` and ``CandidateAssessment``, ``OutreachCandidate`` and
``OutreachDraft`` are what :meth:`~app.modules.ai.service.AIService.brief_job`,
``plan_queries``, ``assess_candidate`` and ``draft_outreach`` take and return. They are checked
and cleaned by code after the model answers: ids are given by code (requirements ``m1``…,
``n1``…), protected attributes are never requirements, and every id in an answer is one the
caller gave. What the model itself returns is private to the ``ai`` module.
"""

from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class ExtractionResult(BaseModel):
    """A candidate profile extracted from resume text.

    ``summary`` (E6-02, spec EPIC-06-08 §6.1) is the resume's own summary or profile section,
    condensed to neutral prose without the candidate's name or contact details, or ``None``
    when the resume has none. Optional, so the extraction snapshots stored before it existed
    (``resumes.extracted``) still validate.
    """

    name: str | None = None
    email: str | None = None
    phone: str | None = None
    github_url: str | None = None
    linkedin_url: str | None = None
    skills: list[str] = []
    education: list[dict[str, Any]] = []
    work_experience: list[dict[str, Any]] = []
    certifications: list[str] = []
    projects: list[dict[str, Any]] = []
    years_of_experience: float | None = None
    summary: str | None = None


class ScoringResult(BaseModel):
    """A candidate's fit for a role."""

    score: float
    score_breakdown: dict[str, Any] | None = (
        None  # {skills_match, experience_match, project_relevance, education_bonus, communication_quality}
    )
    category: str  # strong_match | moderate_match | weak_match | rejected
    summary: str
    strengths: list[str] = []
    weaknesses: list[str] = []
    missing_skills: list[str] = []
    recommendation: str


class JobRequirements(BaseModel):
    """What a candidate is scored against."""

    role: str
    required_skills: list[str] = []


class JDParseResult(BaseModel):
    """The key facts of a job description."""

    role_title: str
    seniority: str  # junior | mid | senior | staff
    skills: list[str]


@dataclass(frozen=True, slots=True)
class Embedding:
    """A text's vector, unit length, and the name of the model that made it.

    ``model`` names the model and its dimensions (``gemini-embedding-2@768``, ``fake-hash@768``):
    store it with the vector and compare only vectors with the same name. A plain dataclass, not
    a Pydantic model: vectors are long and come from our own code, so there is nothing to
    validate.
    """

    values: list[float]
    model: str


# ── The agent's calls (E8-03) ─────────────────────────────────

RequirementKind = Literal["skill", "experience", "domain", "credential"]
Seniority = Literal["junior", "mid", "senior", "staff"]
# The grounds the brief never selects on (spec §10.4). Work authorisation is not one of them.
ProtectedAttribute = Literal[
    "age",
    "sex_or_gender",
    "race_or_ethnicity",
    "religion_or_belief",
    "disability_or_health",
    "pregnancy_or_family",
    "marital_status",
    "sexual_orientation",
    "nationality",
]
Verdict = Literal["met", "partial", "missing"]

MAX_MUST_HAVES = 6
MAX_NICE_TO_HAVES = 6


class Requirement(BaseModel):
    """One requirement of the brief. ``id`` is given by code: ``m1``… for must-haves, ``n1``…
    for nice-to-haves. ``searchable`` is also code's: ``False`` for work authorisation (a right
    to work, a visa, a security clearance), which résumés rarely state. Such a requirement stays
    in the brief for the recruiter, but no query looks for it and no assessment judges it
    (E8-04, from the owner's E8-03 run)."""

    model_config = ConfigDict(frozen=True)

    id: str
    text: str
    kind: RequirementKind
    searchable: bool = True


class IgnoredRequirement(BaseModel):
    """A requirement the brief will not select on, because it is about a protected
    attribute."""

    model_config = ConfigDict(frozen=True)

    text: str
    attribute: ProtectedAttribute


class JobBrief(BaseModel):
    """What a campaign asks for, as the agent understands it (``brief_job``)."""

    model_config = ConfigDict(frozen=True)

    role: str
    must_haves: list[Requirement] = Field(default=[], max_length=MAX_MUST_HAVES)
    nice_to_haves: list[Requirement] = Field(default=[], max_length=MAX_NICE_TO_HAVES)
    seniority: Seniority | None = None
    min_years: int | None = None
    ignored: list[IgnoredRequirement] = []

    @property
    def requirements(self) -> list[Requirement]:
        """Must-haves, then nice-to-haves."""
        return [*self.must_haves, *self.nice_to_haves]

    @property
    def searchable_requirements(self) -> list[Requirement]:
        """The requirements a résumé can show: what queries look for and assessments judge."""
        return [r for r in self.requirements if r.searchable]


class PlannedQuery(BaseModel):
    """A talent search query and the requirements it looks for (``plan_queries``)."""

    model_config = ConfigDict(frozen=True)

    text: str
    covers: list[str] = []  # requirement ids of the brief


class ChunkInput(BaseModel):
    """One profile chunk given to ``assess_candidate``. ``id`` is the caller's; the model sees
    a short key (``k1``…) instead, mapped back by code."""

    model_config = ConfigDict(frozen=True)

    id: str
    section: str
    text: str


class EvidenceQuote(BaseModel):
    """A quote the model gave for a verdict. ``chunk_id`` is the id of the given chunk it
    named, or ``None`` when it named a chunk that was not given. Not verified yet: whether the
    quote is really in the chunk is for the caller to check (spec §7.5)."""

    model_config = ConfigDict(frozen=True)

    chunk_id: str | None
    quote: str


class RequirementVerdict(BaseModel):
    model_config = ConfigDict(frozen=True)

    requirement_id: str
    verdict: Verdict
    evidence: list[EvidenceQuote] = []


class CandidateAssessment(BaseModel):
    """One verdict per requirement of the brief, in the brief's order (``assess_candidate``).
    A requirement the model left out is ``missing``."""

    model_config = ConfigDict(frozen=True)

    verdicts: list[RequirementVerdict]


# ── Verified evidence (``ai.evidence``; spec EPIC-07 §6.3) ────────────────────
CheckedVerdictKind = Literal["met", "partial", "missing", "unverified"]


class Passage(BaseModel):
    """A piece of a candidate's text given to ``assess_candidate``, as the caller identifies
    it: the agent's profile chunks, or scoring's passages of one resume. ``label`` and
    ``verbatim`` are carried to the quotes cut from it."""

    model_config = ConfigDict(frozen=True)

    id: str
    text: str
    label: str = ""
    verbatim: bool = True


class VerifiedQuote(BaseModel):
    """A quote code found in the passage the model cited, cut from that passage's text."""

    model_config = ConfigDict(frozen=True)

    passage_id: str
    quote: str
    label: str
    verbatim: bool


class CheckedVerdict(BaseModel):
    """A judged requirement's verdict after the check. ``unverified``: the model said met or
    partial, but none of its quotes survived, so it counts for nothing."""

    model_config = ConfigDict(frozen=True)

    requirement_id: str
    requirement: str
    must_have: bool
    verdict: CheckedVerdictKind
    evidence: list[VerifiedQuote] = []


class CheckedAssessment(BaseModel):
    """One candidate's assessment after the check, with its quote counts and scores:
    ``must_have_score`` is ``(met + 0.5 × partial) / judged must-haves``, ``nice_score`` the
    same over the nice-to-haves, verified verdicts only."""

    model_config = ConfigDict(frozen=True)

    verdicts: list[CheckedVerdict] = []
    quotes: int = 0  # every quote the model gave
    dropped: int = 0  # the ones that failed a check
    met_count: int = 0  # must-haves met, verified
    must_have_count: int = 0  # judged must-haves
    must_have_score: float = 0.0
    nice_score: float = 0.0

    @property
    def has_verified_met(self) -> bool:
        return any(v.verdict == "met" for v in self.verdicts)


class OutreachCandidate(BaseModel):
    """A suggestion as ``draft_outreach`` sees it: its label and its verified quotes."""

    model_config = ConfigDict(frozen=True)

    label: str
    evidence: list[str] = []


class OutreachLine(BaseModel):
    model_config = ConfigDict(frozen=True)

    label: str
    line: str


class OutreachDraft(BaseModel):
    """A message template with the placeholders ``{first_name}`` and ``{recruiter_name}``, and
    at most one "why you" line per given label (``draft_outreach``). Plain text."""

    model_config = ConfigDict(frozen=True)

    template: str
    lines: list[OutreachLine] = []
