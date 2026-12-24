"""E8-01 migration (``e8a01d6f3b52``): LangGraph's checkpoint tables.

Upgrade -> downgrade -> upgrade on a throwaway database: the three data tables arrive under
row-level security with their generated ``agency_id``, ``checkpoint_migrations`` is global and
filled, the application role has no privilege on it; the downgrade drops the four tables and
nothing else; upgrading again works, the catalogue is clean and ``alembic check`` passes (the
library's tables are left out of the model comparison).
"""

from __future__ import annotations

from alembic import command
from sqlalchemy import create_engine, inspect, text

from app.modules.agents.tables import (
    CHECKPOINT_DATA_TABLES,
    MIRRORED_LIBRARY_MIGRATIONS,
    UNMODELLED_TABLES,
)
from app.platform import rls
from tests.migrations.test_expand_e0_14 import (  # noqa: F401 (scratch_db is a fixture)
    _alembic_config,
    scratch_db,
)

BEFORE = "e6c03f7b2d64"
REVISION = "e8a01d6f3b52"


def test_upgrade_creates_the_tables_and_downgrade_drops_only_them(scratch_db: str) -> None:  # noqa: F811
    cfg = _alembic_config()
    engine = create_engine(scratch_db)
    try:
        command.upgrade(cfg, BEFORE)
        with engine.connect() as conn:
            before = set(inspect(conn).get_table_names())

        command.upgrade(cfg, REVISION)
        with engine.connect() as conn:
            assert set(inspect(conn).get_table_names()) - before == UNMODELLED_TABLES
            assert rls.catalogue_problems(conn) == []
            assert set(CHECKPOINT_DATA_TABLES) <= set(rls.tenant_tables(conn))
            assert "checkpoint_migrations" in rls.GLOBAL_TABLES
            assert conn.scalar(text("SELECT count(*) FROM checkpoint_migrations")) == (
                MIRRORED_LIBRARY_MIGRATIONS
            )
            assert not conn.scalar(
                text("SELECT has_table_privilege(:role, 'checkpoint_migrations', 'SELECT')"),
                {"role": rls.APP_ROLE},
            )
            # The agency comes from the thread id (the owner's maintenance policy lets it write).
            conn.execute(
                text(
                    "INSERT INTO checkpoints (thread_id, checkpoint_id, checkpoint) VALUES "
                    "('5b0a7c7e-0d3f-4c55-9f43-0b2b8f0d6d11:run', '1', '{}')"
                )
            )
            assert str(conn.scalar(text("SELECT agency_id FROM checkpoints"))) == (
                "5b0a7c7e-0d3f-4c55-9f43-0b2b8f0d6d11"
            )
            conn.rollback()

        command.downgrade(cfg, BEFORE)
        with engine.connect() as conn:
            assert set(inspect(conn).get_table_names()) == before
            assert rls.catalogue_problems(conn) == []

        command.upgrade(cfg, "head")
        with engine.connect() as conn:
            assert rls.catalogue_problems(conn) == []
        command.check(cfg)  # raises if the models and the migrated schema differ
    finally:
        engine.dispose()
