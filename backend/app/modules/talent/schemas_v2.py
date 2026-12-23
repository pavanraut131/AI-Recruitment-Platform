"""talent resources of the ``/api/v2`` API (EPIC-01 spec §5.4, §6): people.

Public (import-linter allows ``app.modules.<name>.schemas_v2``). Talent knows nothing of
applications; ``app.api.v2`` adds them (counts for the list, the applications themselves for the
profile) to these shapes.
"""

import enum
import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field


class IdentifierKind(str, enum.Enum):
    email = "email"
    phone = "phone"


class ConflictRole(str, enum.Enum):
    """This Person's side of an identity conflict (ADR 0004)."""

    chosen = "chosen"  # the resume was attached to this Person (their email matched)
    conflicting = "conflicting"  # the resume's phone belongs to this Person (it went elsewhere)


class PersonSummary(BaseModel):
    """A Person in the talent list."""

    id: uuid.UUID
    name: str | None
    email: str | None = Field(description="The first email seen for the Person, as written.")
    latest_role: str | None = Field(
        description="Role of the first entry of the extracted work experience (resumes list "
        "the most recent first)."
    )
    skills: list[str]
    years_of_experience: float | None
    created_at: datetime
    updated_at: datetime


class Identifier(BaseModel):
    kind: IdentifierKind
    value: str = Field(description="As written on the resume it was first seen on.")
    inferred: bool = Field(
        description="A phone whose country was only assumed: kept, never used to match."
    )


class IdentityConflictFlag(BaseModel):
    """A resume whose email matched one Person and phone another (read-only; reviewed in E6)."""

    id: uuid.UUID
    role: ConflictRole
    resume_id: uuid.UUID
    other_person_id: uuid.UUID
    reason: str
    created_at: datetime
    resolved_at: datetime | None


class Profile(BaseModel):
    """The Person's profile: from their most recently uploaded resume, in any campaign."""

    skills: list[str]
    education: list[dict[str, Any]]
    work_experience: list[dict[str, Any]]
    certifications: list[str]
    projects: list[dict[str, Any]]
    years_of_experience: float | None


class PersonDetail(BaseModel):
    id: uuid.UUID
    name: str | None
    github_url: str | None
    linkedin_url: str | None
    profile: Profile
    identifiers: list[Identifier]
    conflicts: list[IdentityConflictFlag]
    has_unresolved_conflicts: bool
    created_at: datetime
    updated_at: datetime


# ── Talent search (E6-04, spec EPIC-06-08 §9) ─────────────────
class SearchMode(str, enum.Enum):
    """How the search answered: by meaning and words (``semantic``), or, for a query that looks
    like an email address or a phone number, by the name and contact search (``contact``)."""

    semantic = "semantic"
    contact = "contact"


class SnippetPart(BaseModel):
    """A piece of a snippet, in order: ``matched`` when it is a word the query matched. Plain
    text: the client highlights matched parts itself (never server-made HTML)."""

    text: str
    matched: bool


class TalentMatch(BaseModel):
    """One of the Person's best-matching profile sections."""

    section: str = Field(
        description="summary, experience, project, education or skills (spec §6.1)."
    )
    label: str = Field(description='Where it comes from, e.g. "Experience · Finch Pay, 2019–2023".')
    snippet: list[SnippetPart]


class TalentSearchHit(BaseModel):
    person: PersonSummary
    score: float | None = Field(
        description="Reciprocal Rank Fusion score (higher is better; comparable within one "
        "search only). None for a contact search."
    )
    matches: list[TalentMatch] = Field(
        description="Up to three, best first; empty for a contact search."
    )


class TalentSearchResult(BaseModel):
    mode: SearchMode
    items: list[TalentSearchHit]
