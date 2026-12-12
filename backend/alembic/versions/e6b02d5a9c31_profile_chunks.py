"""talent.profile_chunks: the search index of People's profiles (E6-02)

A new table only (spec EPIC-06-08 §8.1, ADR 0013), owned by ``talent`` and under agency
row-level security. Nothing existing changes, so the upgrade takes no lock on a table in use.

- ``profile_chunks``: one row per search chunk of a Person's current profile
  (``talent.chunks.build_chunks``): ``section`` and ``ordinal`` (unique per Person), the
  ``label`` the UI shows as the source, the ``text`` shown, quoted and embedded (1 to 1,500
  characters), its term-normalised ``search_text`` and ``terms``, a **generated** ``tsv``
  (``terms`` unstemmed with weight A, ``search_text`` stemmed with weight B), the
  ``embedding`` as ``halfvec(768)`` stored ``PLAIN`` (never TOASTed), the ``embedding_model``
  that made it, a ``content_hash`` (SHA-256 of the text and the model) and ``verbatim``.
- **Foreign key:** ``(agency_id, person_id) -> people(agency_id, id) ON DELETE CASCADE``, so
  erasing a Person erases its chunks (as E2-02 did for talent's other tables).
  ``source_resume_id`` is ingestion's resume: no foreign key (ADR 0003).
- **Indexes:** HNSW on ``embedding`` (``halfvec_cosine_ops``, ``m`` 16, ``ef_construction``
  64: pgvector's defaults), GIN on ``tsv``, and the unique ``(agency_id, person_id, section,
  ordinal)``, whose leading columns serve the per-Person lookups and the cascade.
- **Row-level security:** ``enable_tenant_rls``. **Grants:** none here: E2-04's default
  privileges give ``hireflow_app`` ``SELECT, INSERT, UPDATE, DELETE`` on tables the owner
  creates.

**The ``vector`` extension** must exist in the database first, and only a superuser can create
it (pgvector is not a trusted extension; ``hireflow_owner``, which runs the migrations, is not a
superuser). ``docker/postgres/roles.sql`` creates it: on a new volume through the init script,
and in the test and CI databases. A volume created before E6-02 needs it once, by hand (README,
"Upgrading an existing database"); without it this upgrade stops with that command instead of a
bare "type halfvec does not exist".

Downgrade drops the table (and its policies and indexes with it); the chunks are lost, and
re-indexing (E6-03) rebuilds them. The extension stays: it is the superuser's.

Revision ID: e6b02d5a9c31
Revises: h1a5c2e7d930
Create Date: 2026-12-12 12:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from app.platform.rls import enable_tenant_rls

revision: str = "e6b02d5a9c31"
down_revision: str | None = "h1a5c2e7d930"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE = "profile_chunks"

MISSING_EXTENSION = """\
The pgvector extension ("vector") is not installed in database {database}, and the migration \
role ({role}) cannot create it: only a superuser can. Create it once, then run the migrations \
again. With the Compose stack:

    docker compose exec postgres sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" \
-c "CREATE EXTENSION IF NOT EXISTS vector"'

(or re-run the roles script, which now creates it: make db-roles). Elsewhere, as a superuser \
connected to {database}: CREATE EXTENSION IF NOT EXISTS vector;"""

NOT_AVAILABLE = """\
The pgvector extension ("vector") is not available on this Postgres server, so the \
profile_chunks table cannot be created. Run Postgres from the pgvector image \
(pgvector/pgvector:1.0.0-pg16-bookworm, as docker-compose.yml does), then create the \
extension as a superuser: CREATE EXTENSION IF NOT EXISTS vector;"""


def _require_vector_extension() -> None:
    """Stop with an actionable message unless the ``vector`` extension is installed here."""
    bind = op.get_bind()
    if bind.execute(sa.text("SELECT 1 FROM pg_extension WHERE extname = 'vector'")).scalar():
        return
    database, role = bind.execute(sa.text("SELECT current_database(), current_user")).one()
    available = bind.execute(
        sa.text("SELECT 1 FROM pg_available_extensions WHERE name = 'vector'")
    ).scalar()
    message = MISSING_EXTENSION if available else NOT_AVAILABLE
    raise RuntimeError(message.format(database=database, role=role))


def upgrade() -> None:
    _require_vector_extension()
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute(
        f"""
        CREATE TABLE {TABLE} (
            id uuid NOT NULL,
            agency_id uuid NOT NULL,
            person_id uuid NOT NULL,
            source_resume_id uuid NOT NULL,
            section text NOT NULL,
            ordinal smallint NOT NULL,
            label text NOT NULL,
            text text NOT NULL,
            search_text text NOT NULL,
            terms text NOT NULL,
            tsv tsvector GENERATED ALWAYS AS (
                setweight(to_tsvector('simple'::regconfig, terms), 'A') ||
                setweight(to_tsvector('english'::regconfig, search_text), 'B')
            ) STORED,
            embedding halfvec(768) NOT NULL,
            embedding_model text NOT NULL,
            content_hash bytea NOT NULL,
            verbatim boolean NOT NULL,
            created_at timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (id),
            CONSTRAINT uq_{TABLE}_agency_id_person_id_section_ordinal
                UNIQUE (agency_id, person_id, section, ordinal),
            CONSTRAINT ck_{TABLE}_section
                CHECK (section IN ('summary', 'experience', 'project', 'education', 'skills')),
            CONSTRAINT ck_{TABLE}_text CHECK (char_length(text) BETWEEN 1 AND 1500),
            CONSTRAINT fk_{TABLE}_agency_id_person_id_people
                FOREIGN KEY (agency_id, person_id) REFERENCES people (agency_id, id)
                ON DELETE CASCADE
        )
        """
    )
    # Never TOASTed: a vector is read whole by every distance computation (spec §6.2).
    op.execute(f"ALTER TABLE {TABLE} ALTER COLUMN embedding SET STORAGE PLAIN")
    op.execute(
        f"CREATE INDEX ix_{TABLE}_embedding ON {TABLE} "
        "USING hnsw (embedding halfvec_cosine_ops) WITH (m = 16, ef_construction = 64)"
    )
    op.execute(f"CREATE INDEX ix_{TABLE}_tsv ON {TABLE} USING gin (tsv)")
    for statement in enable_tenant_rls(TABLE):
        op.execute(statement)


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute(f"DROP TABLE IF EXISTS {TABLE}")
