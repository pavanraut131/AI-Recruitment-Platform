"""The talent search's query plans and timing under row-level security (spec EPIC-06-08 §6.4,
E6-04), as ``test_the_list_queries_use_the_indexes`` does for the list queries (ADR 0009: policy
quals can change plans).

A throwaway database holds two agencies in the one HNSW index, as production will:

- the **default agency**: the Faker seed (``app.devtools.seed``, 800 People with real-shaped
  profiles), each Person indexed through ``build_chunks`` with the fake provider's embeddings;
- **another agency**: 3,000 chunks with random vectors and words, generated in SQL.

The statement runs as the application role with the default agency set. The test asserts that
the vector side keeps the HNSW index (``ix_profile_chunks_embedding``) and prints both sides'
plans and the timings (``pytest -s``): the full-text side cannot use the GIN index under RLS
(text-search operators are not leakproof) and filters the agency's chunks instead. The p95 at
50,000 chunks is measured by ``python -m app.devtools.bench_search``, not here.
"""

from __future__ import annotations

import statistics
import time
import uuid
from collections.abc import Iterator

import pytest
from sqlalchemy import Engine, create_engine, select, text
from sqlalchemy.orm import Session, sessionmaker

from app.devtools import seed
from app.modules.ai.fake import FakeAIService
from app.modules.talent import search as search_module
from app.modules.talent.models import Person
from app.modules.talent.schemas import PersonProfile
from app.modules.talent.service import build_chunks
from app.platform.tenancy import bind
from tests import postgres
from tests.default_agency import DEFAULT_AGENCY_ID
from tests.talent.indexing import MODEL, chunk_rows

OTHER_AGENCY = uuid.UUID("00000000-0000-4000-8000-0000000e6040")
OTHER_CHUNKS = 3_000
QUERIES = ("backend engineer Python", "React frontend", "machine learning", "Kafka streaming")
HNSW = "ix_profile_chunks_embedding"

FAKE = FakeAIService()


@pytest.fixture(scope="module")
def engine() -> Iterator[Engine]:
    with postgres.throwaway_database("e6_04", pool_size=2, max_overflow=0) as eng:
        yield eng


@pytest.fixture(scope="module")
def app_engine(engine: Engine) -> Iterator[Engine]:
    """The same database as the application role, under RLS.

    Pooled like the application's engine: with ``NullPool`` every transaction would open a new
    connection, and the timings would measure the login and a cold backend (about 70 ms here)
    instead of the search.
    """
    eng = create_engine(postgres.as_role(engine, postgres.APP_ROLE), pool_size=1, max_overflow=0)
    try:
        yield eng
    finally:
        eng.dispose()


@pytest.fixture(scope="module")
def indexed(engine: Engine) -> int:
    """Seed, index and ``ANALYZE``; the default agency's number of chunks."""
    sessions = sessionmaker(bind=engine)
    with sessions() as db:
        bind(db, DEFAULT_AGENCY_ID)
        seed.generate(db, people=800, campaigns=15, seed=42)
        db.commit()
    with sessions() as db:
        bind(db, DEFAULT_AGENCY_ID)
        count = 0
        for person in db.scalars(select(Person)):
            profile = PersonProfile(
                full_name=person.full_name,
                skills=person.skills or [],
                work_experience=person.work_experience or [],
                projects=person.projects or [],
                education=person.education or [],
                certifications=person.certifications or [],
            )
            rows = chunk_rows(person, build_chunks(profile, ""), derived_ids=False)  # names repeat
            db.add_all(rows)
            count += len(rows)
        db.commit()
    with engine.begin() as conn:  # the owner role: another agency's rows, then statistics
        conn.execute(
            text(
                "INSERT INTO people (id, agency_id, full_name, skills, education, "
                "work_experience, certifications, projects) "
                "SELECT gen_random_uuid(), :agency, 'Other ' || g, '[]', '[]', '[]', '[]', '[]' "
                "FROM generate_series(1, :n) g"
            ),
            {"agency": OTHER_AGENCY, "n": OTHER_CHUNKS // 3},
        )
        conn.execute(
            text(
                """
                INSERT INTO profile_chunks (id, agency_id, person_id, source_resume_id, section,
                    ordinal, label, text, search_text, terms, embedding, embedding_model,
                    content_hash, verbatim)
                SELECT gen_random_uuid(), :agency, p.id, gen_random_uuid(), 'experience', o,
                       'Experience', w, w, '',
                       -- Correlated (o >= 0 is always true): a new vector for every row.
                       (SELECT array_agg(random() - 0.5) FROM generate_series(1, 768) d
                        WHERE o >= 0)::halfvec,
                       :model, sha256(w::bytea), false
                FROM people p, generate_series(0, 2) o,
                     LATERAL (SELECT (ARRAY['Python backend services', 'React frontend apps',
                        'Kafka streaming', 'machine learning models'])[1 + (abs(hashtext(
                        p.id::text || o)) % 4)] AS w) words
                WHERE p.agency_id = :agency
                """
            ),
            {"agency": OTHER_AGENCY, "model": MODEL},
        )
        conn.execute(text("ANALYZE people, profile_chunks"))
    return count


def _app_session(app_engine: Engine) -> Session:
    session = Session(app_engine)
    bind(session, DEFAULT_AGENCY_ID)  # every transaction sets app.agency_id
    return session


def _params(session: Session, query: str) -> dict[str, object]:
    vector = FAKE.embed_query(query).values
    return search_module.parameters(session, query, vector, model=MODEL, k=20)


def test_the_vector_side_uses_hnsw_under_rls(app_engine: Engine, indexed: int) -> None:
    assert indexed > 2_000  # the seed's profiles give several chunks each
    explain = search_module.statement("EXPLAIN (ANALYZE, BUFFERS) ")
    for query in QUERIES:
        with _app_session(app_engine) as session:
            session.execute(search_module.SET_EF_SEARCH)
            assert session.scalar(text("SELECT current_setting('app.agency_id')")) == str(
                DEFAULT_AGENCY_ID
            )
            plan = "\n".join(session.scalars(explain, _params(session, query)))
        print(f"\n### talent search {query!r} ({indexed} chunks in the agency)\n{plan}")
        assert f"Index Scan using {HNSW}" in plan, plan
        # The text side filters the agency's rows (the GIN index is not usable under RLS).
        assert "@@" in plan


def test_results_and_timing(app_engine: Engine, indexed: int) -> None:
    """Client time is measured with the server's own figure next to it.

    From the Windows host through Docker Desktop's port proxy, a statement over about 8 KB
    (this one carries the 768 numbers of the query vector) waits about 40 ms in the proxy: a
    padded ``SELECT 1`` of the same size does too. Inside the compose network, where the API runs,
    that wait is not there, so the server's planning plus execution time is the figure to compare
    with the budget, and ``app.devtools.bench_search`` measures the whole call in the stack.
    """
    explain = search_module.statement("EXPLAIN (ANALYZE, FORMAT JSON) ")
    durations: list[float] = []
    server: list[float] = []
    for query in QUERIES:
        with _app_session(app_engine) as session:
            params = _params(session, query)
            session.execute(search_module.SEARCH, params).all()  # warm-up, not counted
            session.rollback()
            for _ in range(10):
                started = time.perf_counter()
                session.execute(search_module.SET_EF_SEARCH)
                rows = session.execute(search_module.SEARCH, params).all()
                durations.append((time.perf_counter() - started) * 1000)
                session.execute(search_module.SET_EF_SEARCH)
                (report,) = session.scalar(explain, params)
                server.append(report["Planning Time"] + report["Execution Time"])
                session.rollback()
            assert rows
            people = {row.person_id for row in rows}
            # The default agency's People only, never the other agency's.
            other = session.scalar(
                text("SELECT count(*) FROM people WHERE id = ANY(:ids)"), {"ids": list(people)}
            )
            assert other == len(people)

    def p50_p95(values: list[float]) -> str:
        return f"p50 {statistics.median(values):.1f} ms, p95 {statistics.quantiles(values, n=20)[-1]:.1f} ms"

    print(
        f"\n### talent search timing, {indexed} chunks: server {p50_p95(server)}; "
        f"client {p50_p95(durations)}"
    )
