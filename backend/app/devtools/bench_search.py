"""Measure the talent search (E6-04) on a synthetic agency of a realistic size.

Usage (inside the backend container, where the API runs)::

    python -m app.devtools.bench_search [--chunks 50000] [--runs 100] [--budget-ms 300] [--keep]

What it does
    1. As the owner role (``MIGRATION_DATABASE_URL``; its ``maintenance`` policy lets it write
       any agency's rows): deletes what an earlier run left behind, then inserts ``--chunks / 5``
       People and ``--chunks`` profile chunks in the agency :data:`BENCH_AGENCY`, all in the
       ``bench@768`` embedding model, and runs ``ANALYZE``. The chunks fall into
       :data:`TOPICS` topics: every chunk's vector is its topic's random centroid plus noise and
       its text names the topic's skills, so the words and the vectors agree, as they do in real
       profiles (uniformly random vectors would be the worst case for the HNSW graph, not a
       realistic one). Inserting 50,000 chunks into the HNSW index takes a few minutes.
    2. As the application role (``SYNC_DATABASE_URL``), bound to the bench agency, under
       row-level security: ``--runs`` searches through ``talent.search.search_sync`` (the
       ``hnsw.ef_search`` setting, the statement and the rows), each with a topic's words and a
       vector near its centroid. Prints p50, p95 and the slowest, and checks once, with
       ``EXPLAIN``, that the vector side uses the HNSW index.
    3. Deletes the bench agency's chunks and People, unless ``--keep`` (a later run deletes them
       first anyway).

    The query embedding is not part of the measurement: it is a call to the AI provider whose
    time the provider decides. The exit status is 1 when p95 is over ``--budget-ms`` (spec
    EPIC-06-08 §9: 300 ms at 50,000 chunks), and 2 when the plan does not use the index with
    :data:`INDEX_EXPECTED_FROM` chunks or more (on a small table the planner rightly prefers an
    exact scan: at 2,000 chunks it reads them all in a few milliseconds).

Safety
    Refuses to run with ``APP_ENV=production``. It touches only rows of :data:`BENCH_AGENCY`,
    an id no agency has (``agency_id`` is a plain column: no ``agencies`` row is needed).
"""

from __future__ import annotations

import argparse
import statistics
import sys
import time
import uuid
from collections.abc import Sequence

from sqlalchemy import Engine, create_engine, text
from sqlalchemy.orm import Session

from app.modules.talent import search as search_module
from app.platform.config import settings
from app.platform.tenancy import bind

BENCH_AGENCY = uuid.UUID("00000000-0000-4000-8000-0000000be6c4")
BENCH_MODEL = "bench@768"
CHUNKS_PER_PERSON = 5
BATCH = 5_000
HNSW = "ix_profile_chunks_embedding"
INDEX_EXPECTED_FROM = 10_000

# Topic i's words; a chunk of topic i says them, and a query about topic i asks for them.
TOPICS = (
    "python backend services",
    "react frontend components",
    "kafka event streaming",
    "machine learning models",
    "kubernetes cluster operations",
    "payments reconciliation ledger",
    "android mobile apps",
    "data warehouse pipelines",
    "security incident response",
    "golang microservices",
    "postgres query tuning",
    "terraform cloud infrastructure",
    "salesforce crm integration",
    "computer vision research",
    "embedded firmware drivers",
    "product analytics dashboards",
    "ios swift development",
    "devops release automation",
    "natural language processing",
    "accounting audit compliance",
)


class BenchRefused(RuntimeError):
    """The benchmark refuses to run here (``APP_ENV=production``)."""


def ensure_not_production() -> None:
    if settings.APP_ENV.strip().lower() == "production":
        raise BenchRefused("refusing to benchmark: APP_ENV=production")


def _bound(session: Session) -> None:
    """Set the bench agency for this transaction (the owner's policy does not need it; the
    statements below filter on the agency anyway)."""
    session.execute(
        text("SELECT set_config('app.agency_id', :agency, true)"), {"agency": str(BENCH_AGENCY)}
    )


def clean(owner: Engine) -> int:
    """Delete the bench agency's chunks and People; the number of chunks deleted."""
    with Session(owner) as session, session.begin():
        _bound(session)
        deleted = session.scalar(
            text(
                "WITH gone AS (DELETE FROM profile_chunks WHERE agency_id = :agency RETURNING 1) "
                "SELECT count(*) FROM gone"
            ),
            {"agency": BENCH_AGENCY},
        )
        session.execute(
            text("DELETE FROM people WHERE agency_id = :agency"), {"agency": BENCH_AGENCY}
        )
    return int(deleted or 0)


def populate(owner: Engine, chunks: int) -> None:
    """Insert ``chunks`` chunks of ``chunks / CHUNKS_PER_PERSON`` People, then ``ANALYZE``."""
    people = max(1, chunks // CHUNKS_PER_PERSON)
    with Session(owner) as session, session.begin():
        _bound(session)
        session.execute(
            text(
                "INSERT INTO people (id, agency_id, full_name, skills, education, "
                "work_experience, certifications, projects) "
                "SELECT gen_random_uuid(), :agency, 'Bench person ' || g, "
                "'[]', '[]', '[]', '[]', '[]' FROM generate_series(1, :n) g"
            ),
            {"agency": BENCH_AGENCY, "n": people},
        )
        _scratch_tables(session)
    for start in range(0, chunks, BATCH):
        size = min(BATCH, chunks - start)
        with Session(owner) as session, session.begin():
            _bound(session)
            session.execute(
                text(
                    """
                    INSERT INTO profile_chunks (id, agency_id, person_id, source_resume_id,
                        section, ordinal, label, text, search_text, terms, embedding,
                        embedding_model, content_hash, verbatim)
                    SELECT gen_random_uuid(), :agency, p.id, gen_random_uuid(), 'experience',
                           g % :per_person, 'Experience', words.w, words.w, words.w,
                           (SELECT array_agg(c.v[d] + (random() - 0.5) * 0.6 ORDER BY d)
                            FROM generate_series(1, 768) d)::halfvec,
                           :model, sha256((g::text || words.w)::bytea), false
                    FROM generate_series(:start, :stop) g
                    JOIN bench_people_n p ON p.n = g / :per_person
                    JOIN bench_centroids c ON c.topic = g % :topics
                    CROSS JOIN LATERAL (
                        SELECT 'Built ' || (:words)[c.topic + 1] || ' for team ' || (g % 97)
                            AS w
                    ) words
                    """
                ),
                {
                    "agency": BENCH_AGENCY,
                    "per_person": CHUNKS_PER_PERSON,
                    "model": BENCH_MODEL,
                    "start": start,
                    "stop": start + size - 1,
                    "topics": len(TOPICS),
                    "words": list(TOPICS),
                },
            )
        print(f"  {start + size:,} / {chunks:,} chunks", flush=True)
    with owner.connect() as connection:
        connection.execute(text("ANALYZE people"))
        connection.execute(text("ANALYZE profile_chunks"))
        connection.commit()


def _scratch_tables(session: Session) -> None:
    """Per-topic random centroids and the bench People numbered from 0, in two unlogged tables
    the run drops at the end (``_drop_scratch``), whatever happens."""
    session.execute(
        text(
            "CREATE UNLOGGED TABLE IF NOT EXISTS bench_centroids AS "
            "SELECT t AS topic, array_agg(random() - 0.5 ORDER BY d) AS v "
            "FROM generate_series(0, :topics - 1) t, generate_series(1, 768) d GROUP BY t"
        ),
        {"topics": len(TOPICS)},
    )
    session.execute(
        text(
            "CREATE UNLOGGED TABLE IF NOT EXISTS bench_people_n AS "
            "SELECT id, row_number() OVER (ORDER BY id) - 1 AS n "
            "FROM people WHERE agency_id = :agency"
        ),
        {"agency": BENCH_AGENCY},
    )


def _drop_scratch(owner: Engine) -> None:
    with owner.begin() as connection:
        connection.execute(text("DROP TABLE IF EXISTS bench_centroids, bench_people_n"))


def _query_vectors(owner: Engine, runs: int) -> list[tuple[str, list[float]]]:
    """``runs`` queries: a topic's words and a vector near its centroid."""
    with owner.connect() as connection:
        rows = connection.execute(
            text(
                "SELECT r, c.topic, (SELECT array_agg(c.v[d] + (random() - 0.5) * 0.6 ORDER BY d) "
                "FROM generate_series(1, 768) d) AS v "
                "FROM generate_series(0, :runs - 1) r "
                "JOIN bench_centroids c ON c.topic = r % :topics ORDER BY r"
            ),
            {"runs": runs, "topics": len(TOPICS)},
        ).all()
    return [(TOPICS[row.topic], [float(x) for x in row.v]) for row in rows]


def _percentile(values: list[float], q: int) -> float:
    return statistics.quantiles(values, n=100, method="inclusive")[q - 1]


def measure(app: Engine, queries: list[tuple[str, list[float]]]) -> tuple[list[float], str]:
    """Run every query as the application role; the durations (ms) and one ``EXPLAIN``."""
    durations: list[float] = []
    with Session(app) as session:
        bind(session, BENCH_AGENCY)
        words, vector = queries[0]
        search_module.search_sync(session, words, vector, model=BENCH_MODEL, k=20)  # warm-up
        session.rollback()
        for words, vector in queries:
            started = time.perf_counter()
            hits = search_module.search_sync(session, words, vector, model=BENCH_MODEL, k=20)
            durations.append((time.perf_counter() - started) * 1000)
            session.rollback()
            if not hits:
                raise RuntimeError(f"no results for {words!r}: the bench data is missing")
        words, vector = queries[0]
        session.execute(search_module.SET_EF_SEARCH)
        explain = search_module.statement("EXPLAIN ")
        plan = "\n".join(
            session.scalars(
                explain,
                search_module.parameters(session, words, vector, model=BENCH_MODEL, k=20),
            )
        )
        session.rollback()
    return durations, plan


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m app.devtools.bench_search",
        description="Measure the talent search on a synthetic agency (E6-04).",
    )
    parser.add_argument("--chunks", type=int, default=50_000, help="chunks to index")
    parser.add_argument("--runs", type=int, default=100, help="searches to time")
    parser.add_argument("--budget-ms", type=float, default=300.0, help="p95 budget")
    parser.add_argument("--keep", action="store_true", help="keep the bench rows afterwards")
    args = parser.parse_args(argv)
    if args.chunks < CHUNKS_PER_PERSON or args.runs < 2:
        parser.error("--chunks must be at least 5 and --runs at least 2")
    try:
        ensure_not_production()
    except BenchRefused as exc:
        print(exc, file=sys.stderr)
        return 1

    owner = create_engine(settings.migration_database_url, pool_size=1, max_overflow=0)
    app = create_engine(settings.SYNC_DATABASE_URL, pool_size=1, max_overflow=0)
    try:
        leftover = clean(owner)
        if leftover:
            print(f"deleted {leftover:,} chunks an earlier run left")
        _drop_scratch(owner)
        print(f"inserting {args.chunks:,} chunks in agency {BENCH_AGENCY} ...", flush=True)
        started = time.perf_counter()
        populate(owner, args.chunks)
        print(f"inserted and analysed in {time.perf_counter() - started:.0f} s")
        durations, plan = measure(app, _query_vectors(owner, args.runs))
    finally:
        _drop_scratch(owner)
        if not args.keep:
            clean(owner)
        owner.dispose()
        app.dispose()

    p50, p95 = statistics.median(durations), _percentile(durations, 95)
    uses_index = f"Index Scan using {HNSW}" in plan
    print(
        f"talent search, {args.chunks:,} chunks, {len(durations)} runs: "
        f"p50 {p50:.1f} ms, p95 {p95:.1f} ms, slowest {max(durations):.1f} ms "
        f"(budget p95 {args.budget_ms:.0f} ms); HNSW index used: {'yes' if uses_index else 'NO'}"
    )
    if not uses_index and args.chunks >= INDEX_EXPECTED_FROM:
        print(plan, file=sys.stderr)
        return 2
    return 0 if p95 <= args.budget_ms else 1


if __name__ == "__main__":
    raise SystemExit(main())
