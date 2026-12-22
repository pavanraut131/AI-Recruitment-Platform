"""E6-03 migration (``e6c03f7b2d64``): ``ai_usage_daily``.

Upgrade -> downgrade -> upgrade on a throwaway database: the table arrives under row-level
security with its primary key ``(agency_id, day, model)`` and its non-negative counts; the
downgrade drops it and nothing else; upgrading again works, the row-level-security catalogue is
clean and ``alembic check`` passes.
"""

from __future__ import annotations

import pytest
from alembic import command
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import IntegrityError

from app.platform import rls
from tests.migrations.test_expand_e0_14 import (  # noqa: F401 (scratch_db is a fixture)
    _alembic_config,
    scratch_db,
)
from tests.migrations.test_legacy_map_e2_12 import DEFAULT_AGENCY

BEFORE = "e6g07c4a8e15"
REVISION = "e6c03f7b2d64"
INSERT = text(
    "INSERT INTO ai_usage_daily (agency_id, day, model, embedding_tokens, requests) "
    "VALUES (:agency, '2026-12-12', 'fake-hash', :tokens, 1)"
)


def test_upgrade_creates_the_table_and_downgrade_drops_only_it(scratch_db: str) -> None:  # noqa: F811
    cfg = _alembic_config()
    engine = create_engine(scratch_db)
    try:
        command.upgrade(cfg, BEFORE)
        command.upgrade(cfg, REVISION)
        with engine.connect() as conn:
            assert rls.catalogue_problems(conn) == []
            assert "ai_usage_daily" in rls.tenant_tables(conn)
            assert inspect(conn).get_pk_constraint("ai_usage_daily")["constrained_columns"] == [
                "agency_id",
                "day",
                "model",
            ]
            conn.execute(INSERT, {"agency": DEFAULT_AGENCY, "tokens": 10})
            # One row per agency, day and model.
            with pytest.raises(IntegrityError), conn.begin_nested():
                conn.execute(INSERT, {"agency": DEFAULT_AGENCY, "tokens": 5})
            with pytest.raises(IntegrityError, match="ck_ai_usage_daily_counts"):
                conn.execute(text("UPDATE ai_usage_daily SET embedding_tokens = -1"))
            conn.rollback()

        command.downgrade(cfg, BEFORE)
        with engine.connect() as conn:
            assert "ai_usage_daily" not in inspect(conn).get_table_names()
            assert rls.catalogue_problems(conn) == []

        command.upgrade(cfg, "head")
        with engine.connect() as conn:
            assert conn.scalar(text("SELECT count(*) FROM ai_usage_daily")) == 0
            assert rls.catalogue_problems(conn) == []
        command.check(cfg)  # raises if the models and the migrated schema differ
    finally:
        engine.dispose()
