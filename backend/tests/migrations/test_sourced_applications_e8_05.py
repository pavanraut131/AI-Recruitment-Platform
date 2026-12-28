"""E8-05 migration (``e8c05b1d2a73``): a resume's origin and source, an application's run.

Upgrade -> downgrade -> upgrade on a throwaway database: existing resumes read as uploads, the
check refuses an unknown origin, the new columns are nullable; the downgrade drops exactly the
three columns and the check; upgrading again works, the catalogue is clean and ``alembic check``
passes.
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

BEFORE = "e8b02a4c7d16"
REVISION = "e8c05b1d2a73"
AGENCY = "5b0a7c7e-0d3f-4c55-9f43-0b2b8f0d6d11"


def _columns(conn: Any, table: str) -> dict[str, dict[str, Any]]:
    return {c["name"]: c for c in inspect(conn).get_columns(table)}


def _resume(conn: Any, **values: Any) -> str:
    resume_id = str(uuid.uuid4())
    names = ["id", "agency_id", "campaign_id", "original_filename", "storage_path",
             "file_size_bytes", "status", "retry_count", *values]  # fmt: skip
    conn.execute(
        text(
            f"INSERT INTO resumes ({', '.join(names)}) VALUES ({', '.join(':' + n for n in names)})"
        ),
        {
            "id": resume_id,
            "agency_id": AGENCY,
            "campaign_id": str(uuid.uuid4()),
            "original_filename": "cv.pdf",
            "storage_path": f"agencies/{AGENCY}/cv-{resume_id}.pdf",
            "file_size_bytes": 1000,
            "status": "done",
            "retry_count": 0,
            **values,
        },
    )
    return resume_id


def test_upgrade_adds_the_columns_and_downgrade_drops_only_them(scratch_db: str) -> None:  # noqa: F811
    cfg = _alembic_config()
    engine = create_engine(scratch_db)
    try:
        command.upgrade(cfg, BEFORE)
        with engine.begin() as conn:
            before = {t: set(_columns(conn, t)) for t in ("resumes", "applications")}
            uploaded = _resume(conn)

        command.upgrade(cfg, REVISION)
        with engine.connect() as conn:
            resumes, applications = _columns(conn, "resumes"), _columns(conn, "applications")
            assert set(resumes) - before["resumes"] == {"origin", "source_resume_id"}
            assert set(applications) - before["applications"] == {"sourced_by_run_id"}
            assert not resumes["origin"]["nullable"]
            assert resumes["source_resume_id"]["nullable"]
            assert applications["sourced_by_run_id"]["nullable"]
            # An existing resume reads as an upload; a copy names its source.
            assert (
                conn.scalar(text("SELECT origin FROM resumes WHERE id = :id"), {"id": uploaded})
                == "upload"
            )
            _resume(conn, origin="talent_pool", source_resume_id=uploaded)
            with pytest.raises(IntegrityError, match="ck_resumes_origin"), conn.begin_nested():
                _resume(conn, origin="scraped")
            assert rls.catalogue_problems(conn) == []
            conn.rollback()

        command.downgrade(cfg, BEFORE)
        with engine.connect() as conn:
            assert {t: set(_columns(conn, t)) for t in before} == before
            checks = {c["name"] for c in inspect(conn).get_check_constraints("resumes")}
            assert "ck_resumes_origin" not in checks

        command.upgrade(cfg, "head")
        with engine.connect() as conn:
            assert rls.catalogue_problems(conn) == []
        command.check(cfg)  # raises if the models and the migrated schema differ
    finally:
        engine.dispose()
