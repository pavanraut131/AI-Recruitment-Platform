"""ai data contracts: what the language model returns, and what it is asked about.

Public: other modules may import these (import-linter allows ``app.modules.ai.schemas``).
``ExtractionResult`` and ``ScoringResult`` moved here from ``app.schemas.candidate`` (E0-10)
unchanged; they are the shapes every :class:`~app.modules.ai.service.AIService` implementation
returns, whatever the provider. ``Embedding`` (E6-01) is what the embedding methods return.
"""

from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel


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
