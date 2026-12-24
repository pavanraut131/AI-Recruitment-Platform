"""The checkpoint tables mirror the library (E8-01, spec EPIC-06-08 §7.1): Alembic made what
``setup()`` would, recorded its migrations so ``setup()`` does nothing, and a library upgrade that
adds a migration fails here until a revision mirrors it."""

from __future__ import annotations

import importlib.util
import os
import re
import uuid

import psycopg
import pytest
from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.checkpoint.postgres.base import BasePostgresSaver
from psycopg.rows import dict_row
from sqlalchemy.engine import make_url

from app.modules.agents import checkpointer
from app.modules.agents.tables import (
    CHECKPOINT_DATA_TABLES,
    CHECKPOINT_MIGRATIONS,
    MIRRORED_LIBRARY_MIGRATIONS,
)
from tests import postgres
from tests.agents.helpers import raw_rows

REVISION = postgres.BACKEND_DIR / "alembic" / "versions" / "e8a01d6f3b52_agent_checkpoints.py"


def _revision_module() -> object:
    spec = importlib.util.spec_from_file_location("e8a01d6f3b52", REVISION)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _owner() -> psycopg.Connection[dict[str, object]]:
    url = make_url(os.environ["MIGRATION_DATABASE_URL"]).set(drivername="postgresql")
    return psycopg.connect(
        url.render_as_string(hide_password=False), autocommit=True, row_factory=dict_row
    )


def test_the_library_has_the_migrations_we_mirrored() -> None:
    """Fails when langgraph-checkpoint-postgres adds a migration: write an Alembic revision that
    reproduces it, then raise MIRRORED_LIBRARY_MIGRATIONS."""
    assert len(BasePostgresSaver.MIGRATIONS) == MIRRORED_LIBRARY_MIGRATIONS
    assert _revision_module().LIBRARY_MIGRATIONS == MIRRORED_LIBRARY_MIGRATIONS  # type: ignore[attr-defined]


def test_the_migrations_are_recorded_so_setup_does_nothing() -> None:
    with _owner() as conn:
        versions = [
            row["v"] for row in conn.execute("SELECT v FROM checkpoint_migrations ORDER BY v")
        ]
        assert versions == list(range(MIRRORED_LIBRARY_MIGRATIONS))
        PostgresSaver(conn).setup()  # type: ignore[arg-type]
        after = [row["v"] for row in conn.execute("SELECT v FROM checkpoint_migrations ORDER BY v")]
        assert after == versions


def test_the_application_role_cannot_read_the_bookkeeping(agency: uuid.UUID) -> None:
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        raw_rows(agency, f"SELECT v FROM {CHECKPOINT_MIGRATIONS}")


# Every column the saver's statements name: "INSERT INTO <table> (<columns>)".
_INSERT = re.compile(r"INSERT INTO (\w+) \(([^)]*)\)")


def test_every_column_the_saver_writes_exists(agency: uuid.UUID) -> None:
    named: dict[str, set[str]] = {}
    for sql in (
        BasePostgresSaver.UPSERT_CHECKPOINT_BLOBS_SQL,
        BasePostgresSaver.UPSERT_CHECKPOINTS_SQL,
        BasePostgresSaver.UPSERT_CHECKPOINT_WRITES_SQL,
        BasePostgresSaver.INSERT_CHECKPOINT_WRITES_SQL,
    ):
        match = _INSERT.search(sql)
        assert match, sql
        named.setdefault(match[1], set()).update(c.strip() for c in match[2].split(","))
    assert set(named) == set(CHECKPOINT_DATA_TABLES)

    rows = raw_rows(
        agency,
        "SELECT table_name, column_name, is_generated FROM information_schema.columns "
        "WHERE table_schema = 'public' AND table_name = ANY(%s)",
        list(CHECKPOINT_DATA_TABLES),
    )
    columns: dict[str, set[str]] = {}
    for row in rows:
        columns.setdefault(str(row["table_name"]), set()).add(str(row["column_name"]))
        if row["column_name"] == "agency_id":
            assert row["is_generated"] == "ALWAYS"
    for table, names in named.items():
        assert names <= columns[table], table
        assert "agency_id" in columns[table]


def test_a_thread_id_of_another_shape_fails_the_insert(agency: uuid.UUID) -> None:
    conn = checkpointer.connect(agency)
    try:
        # Not a UUID before the separator: the generated agency_id fails its cast.
        for thread in ("no-agency-prefix:run", ":run"):
            with pytest.raises(psycopg.errors.InvalidTextRepresentation):
                conn.execute(
                    "INSERT INTO checkpoints (thread_id, checkpoint_id, checkpoint) "
                    "VALUES (%s, '1', '{}')",
                    (thread,),
                )
        # The agency alone, or without a run: the shape check.
        for thread in (f"{agency}", f"{agency}:"):
            with pytest.raises(psycopg.errors.CheckViolation, match="ck_checkpoints_thread_id"):
                conn.execute(
                    "INSERT INTO checkpoints (thread_id, checkpoint_id, checkpoint) "
                    "VALUES (%s, '1', '{}')",
                    (thread,),
                )
    finally:
        conn.close()
