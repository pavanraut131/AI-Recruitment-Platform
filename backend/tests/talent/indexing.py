"""Index People for search tests: a Person row and its chunks, embedded with the fake provider,
as the indexing task (E6-03) would store them. Works with an async or a sync session."""

from __future__ import annotations

import uuid

from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from app.modules.ai.fake import FakeAIService
from app.modules.talent.models import Person, ProfileChunk
from app.modules.talent.schemas import Chunk, PersonProfile
from app.modules.talent.service import build_chunks

MODEL = FakeAIService().embedding_model


def profile(name: str, skills: list[str], *experience: str, **fields: object) -> PersonProfile:
    """A profile with ``skills`` and one work entry per ``experience`` description."""
    return PersonProfile(
        full_name=name,
        skills=skills,
        work_experience=[
            {"role": "Engineer", "company": f"Company {i}", "description": description}
            for i, description in enumerate(experience)
        ],
        **fields,  # type: ignore[arg-type]
    )


def _person(agency_id: uuid.UUID, p: PersonProfile) -> Person:
    return Person(
        agency_id=agency_id,
        full_name=p.full_name,
        skills=p.skills,
        work_experience=p.work_experience,
        projects=p.projects,
        education=p.education,
        certifications=p.certifications,
    )


_CHUNK_IDS = uuid.UUID("6e0c5a4e-6c2b-4e0f-9a0e-e6040c0ffee0")


def chunk_rows(
    person: Person, chunks: list[Chunk], model: str = MODEL, *, derived_ids: bool = True
) -> list[ProfileChunk]:
    """The rows ``index_person`` would store, with ids derived from the agency, the name, the
    section, the ordinal and the model (one name per agency in a test's data; data with repeated
    names, such as the seed's, passes ``derived_ids=False`` for random ids).

    Derived, not random: the search breaks ties (equal distances are common with the fake
    provider's embeddings, e.g. every chunk that shares no word with the query) by chunk id, so
    random ids would make the order of equally good matches, and the snapshots, flaky.
    """
    vectors = FakeAIService().embed_documents([c.text for c in chunks])
    return [
        ProfileChunk(
            id=uuid.uuid5(
                _CHUNK_IDS,
                f"{person.agency_id}/{person.full_name}/{c.section}/{c.ordinal}/{model}",
            )
            if derived_ids
            else uuid.uuid4(),
            agency_id=person.agency_id,
            person_id=person.id,
            source_resume_id=uuid.uuid4(),
            section=c.section,
            ordinal=c.ordinal,
            label=c.label,
            text=c.text,
            search_text=c.search_text,
            terms=c.terms,
            embedding=v.values,
            embedding_model=model,
            content_hash=c.content_hash(model),
            verbatim=c.verbatim,
        )
        for c, v in zip(chunks, vectors, strict=True)
    ]


async def index(
    db: AsyncSession, agency_id: uuid.UUID, p: PersonProfile, *, model: str = MODEL
) -> Person:
    person = _person(agency_id, p)
    db.add(person)
    await db.flush()
    db.add_all(chunk_rows(person, build_chunks(p, ""), model))
    await db.flush()
    return person


def index_sync(session: Session, agency_id: uuid.UUID, p: PersonProfile) -> Person:
    person = _person(agency_id, p)
    session.add(person)
    session.flush()
    session.add_all(chunk_rows(person, build_chunks(p, "")))
    session.flush()
    return person
