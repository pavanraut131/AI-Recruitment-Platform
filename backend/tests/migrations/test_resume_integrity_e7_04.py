"""E7-04 migration (``e7d04b6c1f28``): ``resume_integrity`` and ``UNIQUE (agency_id, id)`` on
resumes.

Upgrade -> downgrade -> upgrade on a throwaway database: the table is created as a tenant table
with the usual grants, refers to its resume by ``(agency_id, resume_id)`` and goes with it; a
record that wasn't checked needs a reason. The downgrade drops exactly what the upgrade added;
upgrading again works, the catalogue is clean and ``alembic check`` passes.
"""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from alembic import command
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import IntegrityError

from app.platform import rls
from tests.migrations.test_expand_e0_14 import (  # noqa: F401 (scratch_db is a fixture)
    _alembic_config,
    scratch_db,
)

BEFORE = "e7c03a5b9d42"
REVISION = "e7d04b6c1f28"


def _resume(conn: Any) -> tuple[str, str]:
    agency, resume = str(uuid.uuid4()), str(uuid.uuid4())
    conn.execute(
        text("INSERT INTO agencies (id, name, slug, status) VALUES (:id, 'A', :id, 'active')"),
        {"id": agency},
    )
    conn.execute(
        text(
            "INSERT INTO resumes (id, agency_id, campaign_id, original_filename, storage_path, "
            "file_size_bytes, status, retry_count) "
            "VALUES (:id, :a, :c, 'cv.pdf', 'k', 1, 'done', 0)"
        ),
        {"id": resume, "a": agency, "c": str(uuid.uuid4())},
    )
    return agency, resume


def _record(conn: Any, agency: str, resume: str, checked: bool, reason: str | None) -> None:
    conn.execute(
        text(
            "INSERT INTO resume_integrity (resume_id, agency_id, checked, reason) "
            "VALUES (:r, :a, :checked, :reason)"
        ),
        {"r": resume, "a": agency, "checked": checked, "reason": reason},
    )


def _unique_constraints(conn: Any) -> set[str]:
    return {c["name"] for c in inspect(conn).get_unique_constraints("resumes")}


def test_upgrade_adds_resume_integrity_and_downgrade_removes_it(scratch_db: str) -> None:  # noqa: F811
    cfg = _alembic_config()
    engine = create_engine(scratch_db)
    try:
        command.upgrade(cfg, BEFORE)
        with engine.connect() as conn:
            tables = set(inspect(conn).get_table_names())
            uniques = _unique_constraints(conn)

        command.upgrade(cfg, REVISION)
        with engine.begin() as conn:
            assert set(inspect(conn).get_table_names()) - tables == {"resume_integrity"}
            assert _unique_constraints(conn) - uniques == {"uq_resumes_agency_id_id"}
            assert "resume_integrity" in rls.tenant_tables(conn)
            assert rls.catalogue_problems(conn) == []
            agency, resume = _resume(conn)
            _record(conn, agency, resume, True, None)
            conn.execute(text("DELETE FROM resumes WHERE id = :id"), {"id": resume})
            assert conn.scalar(text("SELECT count(*) FROM resume_integrity")) == 0  # cascaded
        with engine.connect() as conn, pytest.raises(IntegrityError):
            agency, resume = _resume(conn)
            _record(conn, agency, resume, False, None)  # not checked needs a reason
        with engine.connect() as conn, pytest.raises(IntegrityError):
            _record(conn, str(uuid.uuid4()), str(uuid.uuid4()), True, None)  # no such resume

        command.downgrade(cfg, BEFORE)
        with engine.connect() as conn:
            assert set(inspect(conn).get_table_names()) == tables
            assert _unique_constraints(conn) == uniques

        command.upgrade(cfg, "head")
        with engine.connect() as conn:
            assert rls.catalogue_problems(conn) == []
        command.check(cfg)  # raises if the models and the migrated schema differ
    finally:
        engine.dispose()
