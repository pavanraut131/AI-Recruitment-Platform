"""E6-07 migration (``e6g07c4a8e15``): ``agencies.features`` and ``agencies.demo``.

Upgrade -> downgrade -> upgrade on a throwaway database: existing agencies get no flags and are
not demo ones; the checks refuse an unknown flag and the agent without search; the downgrade
drops both columns and nothing else; upgrading again works, the row-level-security catalogue is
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

BEFORE = "e6b02d5a9c31"
REVISION = "e6g07c4a8e15"


def test_upgrade_adds_the_flags_and_downgrade_drops_them(scratch_db: str) -> None:  # noqa: F811
    cfg = _alembic_config()
    engine = create_engine(scratch_db)
    try:
        command.upgrade(cfg, BEFORE)
        command.upgrade(cfg, REVISION)
        with engine.connect() as conn:
            assert conn.execute(
                text("SELECT features, demo FROM agencies WHERE id = :id"), {"id": DEFAULT_AGENCY}
            ).one() == ([], False)
            assert rls.catalogue_problems(conn) == []
            assert "agencies" not in rls.tenant_tables(conn)  # still global (spec §6.4)
            for features in (["typo"], ["talent_rediscovery"]):
                with pytest.raises(IntegrityError, match="ck_agencies_features"):
                    conn.execute(text("UPDATE agencies SET features = :f"), {"f": features})
                conn.rollback()
            conn.execute(
                text("UPDATE agencies SET features = :f, demo = true"),
                {"f": ["semantic_search", "talent_rediscovery"]},
            )
            conn.commit()

        command.downgrade(cfg, BEFORE)
        with engine.connect() as conn:
            columns = {c["name"] for c in inspect(conn).get_columns("agencies")}
            assert not {"features", "demo"} & columns
            assert conn.scalar(text("SELECT count(*) FROM agencies")) == 1
            assert rls.catalogue_problems(conn) == []

        command.upgrade(cfg, "head")
        with engine.connect() as conn:
            assert conn.execute(text("SELECT features, demo FROM agencies")).one() == ([], False)
            assert rls.catalogue_problems(conn) == []
        command.check(cfg)  # raises if the models and the migrated schema differ
    finally:
        engine.dispose()
