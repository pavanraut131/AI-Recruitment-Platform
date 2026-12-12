"""E6-02 migration (``e6b02d5a9c31``): ``profile_chunks``.

- **Upgrade -> downgrade -> upgrade** on a throwaway database: the table arrives under
  row-level security with its indexes and its cascade from ``people``; the downgrade drops it
  and nothing else (the People stay, the extension stays); upgrading again works, the
  row-level-security catalogue is clean and ``alembic check`` passes.
- **Without the ``vector`` extension** (a volume created before E6-02, where ``roles.sql`` never
  ran the ``CREATE EXTENSION``) the upgrade stops with the one command that fixes it, and the
  migration role cannot create the extension itself. Once a superuser has, it goes through.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator

import pytest
from alembic import command
from sqlalchemy import Engine, create_engine, inspect, text
from sqlalchemy.exc import ProgrammingError

from app.platform import rls
from tests import postgres
from tests.migrations.test_expand_e0_14 import (  # noqa: F401 (scratch_db is a fixture)
    _alembic_config,
    scratch_db,
)
from tests.migrations.test_legacy_map_e2_12 import DEFAULT_AGENCY

BEFORE = "h1a5c2e7d930"
REVISION = "e6b02d5a9c31"
VECTOR = "[" + ",".join(["0.5"] * 768) + "]"


@pytest.fixture
def superuser(scratch_db: str) -> Iterator[Engine]:  # noqa: F811
    """The container's superuser on the scratch database: only to drop and create the
    extension, as an operator would."""
    engine = create_engine(postgres.admin_url(scratch_db), isolation_level="AUTOCOMMIT")
    try:
        yield engine
    finally:
        engine.dispose()


def _person_with_a_chunk(engine: Engine) -> uuid.UUID:
    person = uuid.uuid4()
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO people (id, full_name, skills, education, work_experience, "
                "certifications, projects, agency_id) "
                "VALUES (:id, 'P', '[]', '[]', '[]', '[]', '[]', :agency)"
            ),
            {"id": person, "agency": DEFAULT_AGENCY},
        )
        conn.execute(
            text(
                "INSERT INTO profile_chunks (id, agency_id, person_id, source_resume_id, section, "
                "ordinal, label, text, search_text, terms, embedding, embedding_model, "
                "content_hash, verbatim) VALUES (:id, :agency, :person, :resume, 'skills', 0, "
                "'Skills', 'Skills: C++.', 'Skills: cplusplus.', 'cplusplus', "
                "CAST(:vector AS halfvec(768)), 'fake-hash@768', '\\x00', false)"
            ),
            {
                "id": uuid.uuid4(),
                "agency": DEFAULT_AGENCY,
                "person": person,
                "resume": uuid.uuid4(),
                "vector": VECTOR,
            },
        )
    return person


def test_upgrade_creates_the_table_and_downgrade_drops_only_it(scratch_db: str) -> None:  # noqa: F811
    cfg = _alembic_config()
    engine = create_engine(scratch_db)
    try:
        command.upgrade(cfg, BEFORE)
        command.upgrade(cfg, REVISION)
        person = _person_with_a_chunk(engine)
        with engine.connect() as conn:
            assert rls.catalogue_problems(conn) == []
            assert "profile_chunks" in rls.tenant_tables(conn)
            assert conn.scalar(text("SELECT tsv FROM profile_chunks")) == (
                "'cplusplus':1A,3B 'skill':2B"
            )
            # The cascade: the Person's chunks go with it.
            conn.execute(text("DELETE FROM people WHERE id = :id"), {"id": person})
            assert conn.scalar(text("SELECT count(*) FROM profile_chunks")) == 0
            conn.rollback()

        command.downgrade(cfg, BEFORE)
        with engine.connect() as conn:
            assert "profile_chunks" not in inspect(conn).get_table_names()
            assert conn.scalar(text("SELECT count(*) FROM people")) == 1
            assert conn.scalar(text("SELECT count(*) FROM pg_extension WHERE extname = 'vector'"))
            assert rls.catalogue_problems(conn) == []

        command.upgrade(cfg, "head")
        with engine.connect() as conn:
            assert conn.scalar(text("SELECT count(*) FROM profile_chunks")) == 0
            assert rls.catalogue_problems(conn) == []
        command.check(cfg)  # raises if the models and the migrated schema differ
    finally:
        engine.dispose()


def test_without_the_extension_the_upgrade_says_how_to_add_it(
    scratch_db: str,  # noqa: F811
    superuser: Engine,
) -> None:
    cfg = _alembic_config()
    command.upgrade(cfg, BEFORE)
    with superuser.connect() as conn:
        conn.execute(text("DROP EXTENSION vector"))

    with pytest.raises(RuntimeError) as raised:
        command.upgrade(cfg, REVISION)
    message = str(raised.value)
    assert 'The pgvector extension ("vector") is not installed in database' in message
    assert "the migration role (hireflow_owner) cannot create it" in message
    assert (
        'docker compose exec postgres sh -c \'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" '
        '-c "CREATE EXTENSION IF NOT EXISTS vector"\'' in message
    )

    # The owner role really can't (pgvector is not a trusted extension).
    owner = create_engine(scratch_db)
    try:
        with owner.connect() as conn, pytest.raises(ProgrammingError, match="permission denied"):
            conn.execute(text("CREATE EXTENSION vector"))
    finally:
        owner.dispose()

    # What the message says, as the superuser; then the upgrade goes through.
    with superuser.connect() as conn:
        conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
    command.upgrade(cfg, REVISION)
    engine = create_engine(scratch_db)
    try:
        with engine.connect() as conn:
            assert rls.catalogue_problems(conn) == []
    finally:
        engine.dispose()
