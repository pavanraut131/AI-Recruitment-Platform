"""``profile_chunks`` on the real database (spec EPIC-06-08 §8.1, E6-02).

- The table is §8.1's: ``halfvec(768)`` stored ``PLAIN``, the generated ``tsv``, HNSW and GIN.
- Chunks round-trip through the ORM with their vector (asyncpg and psycopg2), and go with their
  Person (``ON DELETE CASCADE``).
- **"C++" finds C++ and not C** (§6.3): through ``build_chunks``, the generated ``tsv`` and
  ``websearch_to_tsquery`` on the normalised query, as the search will run it. The
  un-normalised query shows the problem the normalisation solves.

Everything runs as the application role, bound to the default agency, in a rolled-back
transaction. Agency isolation of the table is in ``tests/tenancy/test_isolation.py``.
"""

from __future__ import annotations

import math
import uuid

import pytest
from sqlalchemy import delete, func, select, text
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from app.modules.ai.fake import FakeAIService
from app.modules.talent.models import EMBEDDING_DIMENSIONS, Person, ProfileChunk
from app.modules.talent.schemas import Chunk, PersonProfile
from app.modules.talent.service import build_chunks
from app.modules.talent.text import normalise_terms
from app.modules.talent.vector import to_text
from app.platform.config import Settings, settings
from tests.default_agency import DEFAULT_AGENCY_ID

MODEL = "fake-hash@768"


async def _person(db: AsyncSession, profile: PersonProfile) -> Person:
    person = Person(
        agency_id=DEFAULT_AGENCY_ID,
        full_name=profile.full_name,
        skills=profile.skills,
        work_experience=profile.work_experience,
        projects=profile.projects,
        education=profile.education,
        certifications=profile.certifications,
    )
    db.add(person)
    await db.flush()
    return person


def _rows(person: Person, chunks: list[Chunk]) -> list[ProfileChunk]:
    vectors = FakeAIService().embed_documents([c.text for c in chunks])
    return [
        ProfileChunk(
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
            embedding_model=v.model,
            content_hash=c.content_hash(v.model),
            verbatim=c.verbatim,
        )
        for c, v in zip(chunks, vectors, strict=True)
    ]


async def _index(db: AsyncSession, profile: PersonProfile, raw_text: str = "") -> Person:
    person = await _person(db, profile)
    db.add_all(_rows(person, build_chunks(profile, raw_text)))
    await db.flush()
    return person


# ── The table ────────────────────────────────────────────────
async def test_the_table_is_the_specs(db_session: AsyncSession) -> None:
    columns = dict(
        (
            await db_session.execute(
                text(
                    "SELECT attname, format_type(atttypid, atttypmod) || ' ' || attstorage::text || "
                    "' ' || attgenerated::text FROM pg_attribute "
                    "WHERE attrelid = 'profile_chunks'::regclass AND attnum > 0 "
                    "AND attname IN ('embedding', 'tsv')"
                )
            )
        )
        .tuples()
        .all()
    )
    assert columns == {"embedding": "halfvec(768) p ", "tsv": "tsvector x s"}
    indexes = dict(
        (
            await db_session.execute(
                text(
                    "SELECT indexname, indexdef FROM pg_indexes WHERE tablename = 'profile_chunks'"
                )
            )
        )
        .tuples()
        .all()
    )
    assert indexes["ix_profile_chunks_embedding"].endswith(
        "USING hnsw (embedding halfvec_cosine_ops) WITH (m='16', ef_construction='64')"
    )
    assert indexes["ix_profile_chunks_tsv"].endswith("USING gin (tsv)")
    assert indexes["uq_profile_chunks_agency_id_person_id_section_ordinal"].endswith(
        "(agency_id, person_id, section, ordinal)"
    )
    assert set(indexes) == {
        "profile_chunks_pkey",
        "ix_profile_chunks_embedding",
        "ix_profile_chunks_tsv",
        "uq_profile_chunks_agency_id_person_id_section_ordinal",
    }


def test_the_column_has_the_embedding_settings_dimensions() -> None:
    # The model's column, the setting's default and the vectors the fake makes all agree (the
    # migration spells out 768; test_the_table_is_the_specs reads it from the catalogue).
    assert EMBEDDING_DIMENSIONS == Settings.model_fields["EMBEDDING_DIMENSIONS"].default == 768
    assert settings.EMBEDDING_DIMENSIONS == EMBEDDING_DIMENSIONS
    assert len(FakeAIService().embed_query("x").values) == EMBEDDING_DIMENSIONS


async def test_vector_extension_is_pgvector_1(db_session: AsyncSession) -> None:
    version = await db_session.scalar(
        text("SELECT extversion FROM pg_extension WHERE extname = 'vector'")
    )
    assert version is not None and version.split(".")[0] == "1"


# ── Writing and reading ──────────────────────────────────────
PROFILE = PersonProfile(
    full_name="Tamsin Okonkwo",
    skills=["Python", "C++"],
    work_experience=[
        {"role": "Engineer", "company": "Finch Pay", "description": "Built C++ trading code."}
    ],
)


async def test_chunks_round_trip_with_their_vector(db_session: AsyncSession) -> None:
    person_id = (await _index(db_session, PROFILE, "Built C++ trading code.")).id
    db_session.expire_all()
    rows = (
        await db_session.scalars(
            select(ProfileChunk)
            .where(ProfileChunk.person_id == person_id)
            .order_by(ProfileChunk.section, ProfileChunk.ordinal)
        )
    ).all()
    chunks = build_chunks(PROFILE, "Built C++ trading code.")
    assert [(r.section, r.text, r.verbatim) for r in rows] == [
        (c.section, c.text, c.verbatim) for c in chunks
    ]
    expected = FakeAIService().embed_documents([c.text for c in chunks])
    for row, vector in zip(rows, expected, strict=True):
        assert len(row.embedding) == EMBEDDING_DIMENSIONS
        # halfvec keeps about three significant digits.
        assert all(
            math.isclose(a, b, rel_tol=2e-3, abs_tol=1e-4)
            for a, b in zip(row.embedding, vector.values, strict=True)
        )
        assert row.embedding_model == MODEL
        assert row.content_hash == chunks[rows.index(row)].content_hash(MODEL)
    # The generated vector: the skill as an unstemmed A term, the prose stemmed as B.
    tsv = await db_session.scalar(
        select(ProfileChunk.tsv).where(
            ProfileChunk.person_id == person_id, ProfileChunk.section == "experience"
        )
    )
    assert tsv == (
        "'built':5B 'code':8B 'cplusplus':1A,6B 'engin':2B 'finch':3B 'pay':4B 'trade':7B"
    )


def test_the_sync_driver_reads_and_writes_vectors_too(sync_session: Session) -> None:
    person = Person(agency_id=DEFAULT_AGENCY_ID, full_name="Sync Person")
    sync_session.add(person)
    sync_session.flush()
    [row] = _rows(person, build_chunks(PersonProfile(skills=["Go"]), "Go"))
    sync_session.add(row)
    sync_session.flush()
    sync_session.expire_all()
    stored = sync_session.get_one(ProfileChunk, row.id)
    assert len(stored.embedding) == EMBEDDING_DIMENSIONS
    distance = sync_session.scalar(
        text("SELECT embedding <=> CAST(:v AS halfvec(768)) FROM profile_chunks WHERE id = :id"),
        {"v": to_text(FakeAIService().embed_query("Skills: Go.").values), "id": row.id},
    )
    assert distance is not None and distance < 1e-3


def test_a_vector_of_another_size_is_refused_before_the_database() -> None:
    process = ProfileChunk.__table__.c.embedding.type.bind_processor(None)
    with pytest.raises(ValueError, match="expected 768 dimensions, not 3"):
        process([0.1, 0.2, 0.3])


async def test_chunks_go_with_their_person(db_session: AsyncSession) -> None:
    person = await _index(db_session, PROFILE)
    count = select(func.count()).select_from(ProfileChunk)
    assert await db_session.scalar(count.where(ProfileChunk.person_id == person.id)) == 2
    await db_session.execute(delete(Person).where(Person.id == person.id))
    assert await db_session.scalar(count.where(ProfileChunk.person_id == person.id)) == 0


@pytest.mark.parametrize(
    ("change", "constraint"),
    [
        ({"section": "hobbies"}, "ck_profile_chunks_section"),
        ({"text": ""}, "ck_profile_chunks_text"),
        ({"text": "x" * 1501}, "ck_profile_chunks_text"),
        ({"ordinal": 0}, "uq_profile_chunks_agency_id_person_id_section_ordinal"),
        ({"person_id": uuid.uuid4()}, "fk_profile_chunks_agency_id_person_id_people"),
    ],
)
async def test_the_constraints_hold(
    db_session: AsyncSession, change: dict[str, object], constraint: str
) -> None:
    person = await _index(db_session, PROFILE)
    [row] = _rows(person, build_chunks(PROFILE, "")[:1])
    if "ordinal" not in change:
        row.ordinal = 99
    for name, value in change.items():
        setattr(row, name, value)
    with pytest.raises(IntegrityError, match=constraint):
        async with db_session.begin_nested():
            db_session.add(row)
            await db_session.flush()


# ── Full text: what "C++" becomes ────────────────────────────
MATCHES = text(
    "SELECT DISTINCT p.full_name FROM profile_chunks c JOIN people p ON p.id = c.person_id "
    "WHERE c.tsv @@ (websearch_to_tsquery('english', :q) || websearch_to_tsquery('simple', :q)) "
    "ORDER BY 1"
)


@pytest.fixture
async def pool(db_session: AsyncSession) -> None:
    await _index(
        db_session,
        PersonProfile(
            full_name="Avery Stone",
            skills=["C++", "Go"],
            work_experience=[{"role": "Engineer", "description": "Low-latency C++ engines."}],
        ),
    )
    await _index(
        db_session,
        PersonProfile(
            full_name="Blair Moss",
            skills=["C", "Embedded"],
            work_experience=[{"role": "Engineer", "description": "Firmware in C for sensors."}],
        ),
    )
    await _index(
        db_session,
        PersonProfile(
            full_name="Casey Reed",
            skills=["C#", ".NET", "CI/CD"],
            work_experience=[{"role": "Engineer", "description": "Going live every week."}],
        ),
    )


async def _found(db: AsyncSession, query: str) -> list[str]:
    return list((await db.scalars(MATCHES, {"q": query})).all())


@pytest.mark.usefixtures("pool")
async def test_cplusplus_finds_cplusplus_and_not_c(db_session: AsyncSession) -> None:
    assert await _found(db_session, normalise_terms("C++")) == ["Avery Stone"]
    assert await _found(db_session, normalise_terms("C")) == ["Blair Moss"]
    assert await _found(db_session, normalise_terms("C#")) == ["Casey Reed"]
    assert await _found(db_session, normalise_terms(".NET")) == ["Casey Reed"]
    assert await _found(db_session, normalise_terms("ci/cd")) == ["Casey Reed"]
    # Without the normalisation, Postgres reads "C++" and "C#" as "c": the C developer.
    assert await _found(db_session, "C++") == ["Blair Moss"]
    assert await _found(db_session, "C#") == ["Blair Moss"]


@pytest.mark.usefixtures("pool")
async def test_the_skill_go_is_golang_and_never_going(db_session: AsyncSession) -> None:
    assert await _found(db_session, normalise_terms("Go", skill=True)) == ["Avery Stone"]
    assert await _found(db_session, "golang") == ["Avery Stone"]
    # "Going live" is stemmed to "go" in the prose part, never to the skill's term.
    assert await _found(db_session, "going") == ["Casey Reed"]


@pytest.mark.usefixtures("pool")
async def test_user_input_never_breaks_the_query(db_session: AsyncSession) -> None:
    for query in ('"C++', "C++ -C#", "or", "&|!():*", "", "c++ OR c#"):
        try:
            await _found(db_session, normalise_terms(query))
        except DBAPIError as exc:  # pragma: no cover - the assertion's message
            pytest.fail(f"{query!r}: {exc}")
    assert await _found(db_session, normalise_terms("C++ or C#")) == ["Avery Stone", "Casey Reed"]
