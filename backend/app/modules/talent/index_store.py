"""The search index's storage (spec EPIC-06-08 §6.7, E6-03): reading what indexing needs and
replacing a Person's chunks. Private to talent: callers use ``talent.service``.

Synchronous (``Session``): indexing runs in Celery workers and the reindex command. Every query
names its agencies explicitly as well as running under row-level security: a session bound to an
agency (a task) sees only that agency, and the owner role's unbound session (the reindex command)
is given the agencies to read.
"""

from __future__ import annotations

import uuid
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import ColumnElement, and_, delete, exists, func, literal, or_, select, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Session

from app.modules.talent.models import Person, ProfileChunk
from app.modules.talent.schemas import CHUNK_SECTIONS, Chunk, PersonProfile, StoredProfileChunk
from app.platform.tenancy import tenant_filter

_PROFILE_LISTS = (
    Person.skills,
    Person.work_experience,
    Person.projects,
    Person.education,
    Person.certifications,
)


@dataclass(frozen=True, slots=True)
class IndexSource:
    """What a Person is indexed from: the profile, the resume it came from, and its version (the
    row's ``updated_at``: a later profile refresh changes it)."""

    person_id: uuid.UUID
    profile: PersonProfile
    latest_resume_id: uuid.UUID | None
    updated_at: datetime


@dataclass(frozen=True, slots=True)
class StoredChunk:
    """A stored chunk, as indexing compares it with a new one."""

    section: str
    ordinal: int
    label: str
    search_text: str
    terms: str
    verbatim: bool
    source_resume_id: uuid.UUID
    embedding_model: str
    content_hash: bytes
    embedding: list[float]


@dataclass(frozen=True, slots=True)
class ReplaceResult:
    """What :func:`replace_chunks` did. ``superseded``: nothing, because the profile changed
    after it was read (a newer indexing is due)."""

    inserted: int = 0
    updated: int = 0
    deleted: int = 0
    kept: int = 0
    superseded: bool = False


def _list(value: Any) -> list[Any]:
    return list(value) if isinstance(value, list) else []


def has_profile() -> ColumnElement[bool]:
    """A Person with something to index: a skill, a job, a project, a degree or a certificate
    (a Person whose extraction found none of them gives no chunk)."""
    empty = literal([], JSONB)
    return or_(*(func.coalesce(column, empty) != empty for column in _PROFILE_LISTS))


def index_source(db: Session, person_id: uuid.UUID) -> IndexSource | None:
    """The Person's profile and source resume, or ``None`` if there is no such Person (in the
    session's agency)."""
    person = db.execute(
        select(Person).where(Person.id == person_id, tenant_filter(db, Person.agency_id))
    ).scalar_one_or_none()
    if person is None:
        return None
    # Built without validation: entries are read leniently by build_chunks (a plain string is a
    # description), and a stored profile must never stop its own indexing.
    profile = PersonProfile.model_construct(
        full_name=person.full_name,
        github_url=person.github_url,
        linkedin_url=person.linkedin_url,
        skills=_list(person.skills),
        education=_list(person.education),
        work_experience=_list(person.work_experience),
        certifications=_list(person.certifications),
        projects=_list(person.projects),
        years_of_experience=person.years_of_experience,
    )
    return IndexSource(person.id, profile, person.latest_resume_id, person.updated_at)


def stored_chunks(db: Session, person_id: uuid.UUID) -> list[StoredChunk]:
    rows = db.execute(
        select(ProfileChunk).where(
            ProfileChunk.person_id == person_id, tenant_filter(db, ProfileChunk.agency_id)
        )
    ).scalars()
    return [
        StoredChunk(
            section=r.section,
            ordinal=r.ordinal,
            label=r.label,
            search_text=r.search_text,
            terms=r.terms,
            verbatim=r.verbatim,
            source_resume_id=r.source_resume_id,
            embedding_model=r.embedding_model,
            content_hash=r.content_hash,
            embedding=r.embedding,
        )
        for r in rows
    ]


def profile_chunks(
    db: Session, person_ids: Collection[uuid.UUID]
) -> dict[uuid.UUID, list[StoredProfileChunk]]:
    """The stored chunks of ``person_ids`` in the session's agency, per Person, in section order
    (summary, experience, projects, education, skills) then ordinal. A Person without chunks is
    left out."""
    if not person_ids:
        return {}
    rows = db.execute(
        select(ProfileChunk).where(
            ProfileChunk.person_id.in_(list(person_ids)), tenant_filter(db, ProfileChunk.agency_id)
        )
    ).scalars()
    order: dict[str, int] = {section: i for i, section in enumerate(CHUNK_SECTIONS)}
    found: dict[uuid.UUID, list[StoredProfileChunk]] = {}
    for r in sorted(rows, key=lambda r: (order.get(r.section, len(order)), r.ordinal, r.id)):
        found.setdefault(r.person_id, []).append(
            StoredProfileChunk(
                id=r.id,
                person_id=r.person_id,
                section=r.section,  # type: ignore[arg-type]  # CHECK-constrained to the sections
                ordinal=r.ordinal,
                label=r.label,
                text=r.text,
                search_text=r.search_text,
                terms=r.terms,
                verbatim=r.verbatim,
            )
        )
    return found


def replace_chunks(
    db: Session,
    person_id: uuid.UUID,
    *,
    source_resume_id: uuid.UUID,
    embedding_model: str,
    chunks: Sequence[tuple[Chunk, Sequence[float]]],
    profile_version: datetime,
) -> ReplaceResult | None:
    """Make the Person's stored chunks exactly ``chunks`` (each with its vector), in the caller's
    transaction (flushes; the caller commits): rows that are already identical are kept, rows at
    the same ``(section, ordinal)`` with anything different are updated, new positions are
    inserted and positions no longer there are deleted.

    The Person's row is locked first (``FOR NO KEY UPDATE``, as a profile refresh does), so two
    indexings of one Person run one after the other. ``None`` when the Person no longer exists;
    ``superseded`` (nothing written) when its ``updated_at`` is no longer ``profile_version``.
    """
    person = db.execute(
        select(Person)
        .where(Person.id == person_id, tenant_filter(db, Person.agency_id))
        .with_for_update(key_share=True)
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()
    if person is None:
        return None
    if person.updated_at != profile_version:
        return ReplaceResult(superseded=True)

    existing = {
        (row.section, row.ordinal): row
        for row in db.execute(
            select(ProfileChunk).where(
                ProfileChunk.person_id == person_id, ProfileChunk.agency_id == person.agency_id
            )
        ).scalars()
    }
    inserted = updated = kept = 0
    wanted: set[tuple[str, int]] = set()
    for chunk, vector in chunks:
        key = (chunk.section, chunk.ordinal)
        wanted.add(key)
        values = {
            "label": chunk.label,
            "text": chunk.text,
            "search_text": chunk.search_text,
            "terms": chunk.terms,
            "verbatim": chunk.verbatim,
            "source_resume_id": source_resume_id,
            "embedding_model": embedding_model,
            "content_hash": chunk.content_hash(embedding_model),
        }
        row = existing.get(key)
        if row is None:
            db.add(
                ProfileChunk(
                    agency_id=person.agency_id,
                    person_id=person_id,
                    section=chunk.section,
                    ordinal=chunk.ordinal,
                    embedding=list(vector),
                    **values,
                )
            )
            inserted += 1
        elif all(getattr(row, name) == value for name, value in values.items()):
            kept += 1
        else:
            for name, value in values.items():
                setattr(row, name, value)
            row.embedding = list(vector)  # the stored one again when the text is unchanged
            updated += 1
    stale = [row.id for key, row in existing.items() if key not in wanted]
    if stale:
        db.execute(delete(ProfileChunk).where(ProfileChunk.id.in_(stale)))
    db.flush()
    return ReplaceResult(inserted=inserted, updated=updated, deleted=len(stale), kept=kept)


def embedding_column_dimensions(db: Session) -> int:
    """The size of ``profile_chunks.embedding`` in this database (``halfvec(N)``'s ``N``)."""
    return int(
        db.execute(
            text(
                "SELECT atttypmod FROM pg_attribute "
                "WHERE attrelid = 'profile_chunks'::regclass AND attname = 'embedding'"
            )
        ).scalar_one()
    )


def _filters(
    agency_ids: Collection[uuid.UUID], model: str, only_missing: bool, from_model: str | None
) -> list[ColumnElement[bool]]:
    def chunk_of_person(*conditions: ColumnElement[bool]) -> ColumnElement[bool]:
        return exists().where(
            ProfileChunk.agency_id == Person.agency_id,
            ProfileChunk.person_id == Person.id,
            *conditions,
        )

    filters = [Person.agency_id.in_(list(agency_ids)), has_profile()]
    if only_missing:
        filters.append(~chunk_of_person(ProfileChunk.embedding_model == model))
    if from_model is not None:
        filters.append(chunk_of_person(ProfileChunk.embedding_model == from_model))
    return filters


def people_to_index(
    db: Session,
    *,
    agency_ids: Collection[uuid.UUID],
    model: str,
    only_missing: bool = False,
    from_model: str | None = None,
    after: uuid.UUID | None = None,
    limit: int | None = None,
) -> list[tuple[uuid.UUID, uuid.UUID]]:
    """``(person_id, agency_id)`` of the People of these agencies that have a profile, ordered by
    id (from after ``after``, at most ``limit``). ``only_missing``: without a chunk of ``model``;
    ``from_model``: with a chunk of ``from_model``."""
    if not agency_ids:
        return []
    statement = select(Person.id, Person.agency_id).where(
        *_filters(agency_ids, model, only_missing, from_model)
    )
    if after is not None:
        statement = statement.where(Person.id > after)
    statement = statement.order_by(Person.id)
    if limit is not None:
        statement = statement.limit(limit)
    return [(person_id, agency_id) for person_id, agency_id in db.execute(statement).all()]


@dataclass(frozen=True, slots=True)
class IndexGaps:
    """People of one agency the index is missing (the daily check)."""

    without_chunks: int
    other_model_only: int
    sample: list[uuid.UUID]


def index_gaps(db: Session, agency_id: uuid.UUID, *, model: str, sample: int = 5) -> IndexGaps:
    """How many of the agency's People with a profile have no chunk at all, and how many have
    chunks only of another model than ``model``; a few ids of the first."""
    any_chunk = exists().where(
        ProfileChunk.agency_id == Person.agency_id, ProfileChunk.person_id == Person.id
    )
    this_model = exists().where(
        ProfileChunk.agency_id == Person.agency_id,
        ProfileChunk.person_id == Person.id,
        ProfileChunk.embedding_model == model,
    )
    base = and_(Person.agency_id == agency_id, has_profile())
    count = select(func.count()).select_from(Person)
    without = db.execute(count.where(base, ~any_chunk)).scalar_one()
    other = db.execute(count.where(base, any_chunk, ~this_model)).scalar_one()
    ids = (
        db.execute(select(Person.id).where(base, ~any_chunk).order_by(Person.id).limit(sample))
        .scalars()
        .all()
    )
    return IndexGaps(int(without), int(other), list(ids))
