"""talent data contracts: what callers pass to and get back from ``talent.service``.

Public: other modules may import these (import-linter allows ``app.modules.talent.schemas``).
"""

import hashlib
import uuid
from typing import Any, Final, Literal

from pydantic import BaseModel, ConfigDict


class PersonProfile(BaseModel):
    """The profile part of one resume's extraction (spec §4 ``people`` columns).

    A field is **missing** when it is ``None``, an empty string or an empty list. A missing field
    never overwrites a value the Person already has (spec §5.3 profile refresh).
    """

    model_config = ConfigDict(frozen=True)

    full_name: str | None = None
    github_url: str | None = None
    linkedin_url: str | None = None
    skills: list[str] = []
    education: list[dict[str, Any]] = []
    work_experience: list[dict[str, Any]] = []
    certifications: list[str] = []
    projects: list[dict[str, Any]] = []
    years_of_experience: float | None = None


class ResolveResult(BaseModel):
    """Which Person a resume belongs to (spec §5.3)."""

    model_config = ConfigDict(frozen=True)

    person_id: uuid.UUID
    # True when the resume was attached to a Person that existed before this resume.
    matched_existing: bool
    # Set when the email matched one Person and the phone another (the resume went to the email
    # match); the row is in ``identity_conflicts`` for the E6 review queue.
    conflict_id: uuid.UUID | None = None


# ── Search chunks (spec EPIC-06-08 §6.1, E6-02) ──────────────
ChunkSection = Literal["summary", "experience", "project", "education", "skills"]
CHUNK_SECTIONS: Final[tuple[ChunkSection, ...]] = (
    "summary",
    "experience",
    "project",
    "education",
    "skills",
)


class Chunk(BaseModel):
    """One searchable piece of a Person's profile, as ``talent.service.build_chunks`` makes it.

    ``text`` is what is shown, quoted and embedded (at most 1,500 characters; never the
    Person's name, contact details or links). ``search_text`` is ``text`` with technology terms
    normalised (``talent.text``), and ``terms`` the chunk's normalised skill and technology
    terms, space-separated: the two parts of the full-text vector. ``verbatim`` says whether the
    chunk's descriptive text appears in the resume's raw text (spec §6.1). ``ordinal`` is the
    position within the section.
    """

    model_config = ConfigDict(frozen=True)

    section: ChunkSection
    ordinal: int
    label: str
    text: str
    search_text: str
    terms: str
    verbatim: bool

    def content_hash(self, embedding_model: str) -> bytes:
        """SHA-256 of the text and the embedding model's name (spec §6.1): re-indexing embeds
        only the chunks whose hash changed."""
        return chunk_content_hash(self.text, embedding_model)


def chunk_content_hash(text: str, embedding_model: str) -> bytes:
    """SHA-256 of ``text`` and ``embedding_model`` (``gemini-embedding-2@768``), separated by a
    NUL so that no two different pairs give the same input."""
    return hashlib.sha256(f"{embedding_model}\0{text}".encode()).digest()


class StoredProfileChunk(BaseModel):
    """A stored search chunk as the rediscovery agent reads it (E8-04): what it shows the model,
    verifies quotes against and cuts evidence from (``text``), where the chunk comes from
    (``label``, ``verbatim``), and its normalised words for the coverage check (``search_text``,
    ``terms``)."""

    model_config = ConfigDict(frozen=True)

    id: uuid.UUID
    person_id: uuid.UUID
    section: ChunkSection
    ordinal: int
    label: str
    text: str
    search_text: str
    terms: str
    verbatim: bool
