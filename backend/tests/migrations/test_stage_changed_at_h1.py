"""H1 migration (``h1a5c2e7d930``): ``applications.stage_changed_at``.

- **At head** (the session database): the column is a nullable ``timestamptz``.
- **Upgrade -> downgrade -> upgrade** on a throwaway database: the upgrade backfills the staged
  applications from ``updated_at`` and leaves the others ``NULL`` (and changes nothing else of
  them); the downgrade drops the column and keeps the rows; upgrading again works, the
  row-level-security catalogue is clean and ``alembic check`` passes.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from alembic import command
from sqlalchemy import Connection, create_engine, inspect, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.platform import rls
from tests.migrations.test_expand_e0_14 import (  # noqa: F401 (scratch_db is a fixture)
    _alembic_config,
    scratch_db,
)
from tests.migrations.test_legacy_map_e2_12 import DEFAULT_AGENCY, DEFAULT_CLIENT

BEFORE = "e2f12a6c9d40"
REVISION = "h1a5c2e7d930"
T1 = datetime(2026, 11, 2, 9, 30, tzinfo=UTC)
T2 = datetime(2026, 12, 1, 17, 0, tzinfo=UTC)


async def test_applications_have_a_nullable_stage_changed_at(db_session: AsyncSession) -> None:
    conn = await db_session.connection()
    columns: dict[str, Any] = await conn.run_sync(
        lambda sync_conn: {c["name"]: c for c in inspect(sync_conn).get_columns("applications")}
    )
    column = columns["stage_changed_at"]
    assert (str(column["type"]), column["nullable"], column["default"]) == (
        "TIMESTAMP",
        True,
        None,
    )
    assert column["type"].timezone is True


def _applications(conn: Connection) -> dict[uuid.UUID, uuid.UUID]:
    """A campaign with a staged application (updated at T1), an offer (T2) and one without a
    stage; returns their ids by stage."""
    campaign = uuid.uuid4()
    conn.execute(
        text(
            "INSERT INTO campaigns (id, title, role, required_skills, status, agency_id, "
            "client_id) VALUES (:id, 'C', 'R', '[]', 'active', :agency, :client)"
        ),
        {"id": campaign, "agency": DEFAULT_AGENCY, "client": DEFAULT_CLIENT},
    )
    ids: dict[Any, uuid.UUID] = {}
    for stage, updated in (("screened", T1), ("offer", T2), (None, T2)):
        ids[stage] = uuid.uuid4()
        conn.execute(
            text(
                "INSERT INTO applications (id, campaign_id, person_id, resume_id, strengths, "
                "weaknesses, missing_skills, agency_id, pipeline_stage, created_at, updated_at) "
                "VALUES (:id, :campaign, :person, :resume, '[]', '[]', '[]', :agency, :stage, "
                ":at, :at)"
            ),
            {
                "id": ids[stage],
                "campaign": campaign,
                "person": uuid.uuid4(),
                "resume": uuid.uuid4(),
                "agency": DEFAULT_AGENCY,
                "stage": stage,
                "at": updated,
            },
        )
    return ids


def _rows(conn: Connection, columns: str) -> dict[uuid.UUID, tuple[Any, ...]]:
    result = conn.execute(text(f"SELECT id, {columns} FROM applications"))
    return {row[0]: tuple(row[1:]) for row in result}


def test_upgrade_backfills_staged_rows_and_downgrade_drops_the_column(scratch_db: str) -> None:  # noqa: F811
    cfg = _alembic_config()
    engine = create_engine(scratch_db)
    try:
        command.upgrade(cfg, BEFORE)
        with engine.begin() as conn:
            ids = _applications(conn)
            before = _rows(conn, "pipeline_stage, updated_at")

        command.upgrade(cfg, REVISION)
        with engine.connect() as conn:
            assert _rows(conn, "pipeline_stage, updated_at") == before  # nothing else changed
            assert _rows(conn, "stage_changed_at") == {
                ids["screened"]: (T1,),
                ids["offer"]: (T2,),
                ids[None]: (None,),
            }
            assert rls.catalogue_problems(conn) == []

        command.downgrade(cfg, BEFORE)
        with engine.connect() as conn:
            names = {c["name"] for c in inspect(conn).get_columns("applications")}
            assert "stage_changed_at" not in names
            assert _rows(conn, "pipeline_stage, updated_at") == before

        command.upgrade(cfg, "head")
        with engine.connect() as conn:
            assert _rows(conn, "stage_changed_at")[ids["offer"]] == (T2,)
            assert rls.catalogue_problems(conn) == []
        command.check(cfg)  # raises if the models and the migrated schema differ
    finally:
        engine.dispose()
