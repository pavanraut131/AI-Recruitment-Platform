"""E8-02 migration (``e8b02a4c7d16``): the ``agent_*`` tables.

Upgrade -> downgrade -> upgrade on a throwaway database: the four tables arrive under row-level
security, ``agent_decisions`` is append-only for the application role, one active run per
campaign is enforced, deleting a run removes its records (the decisions too); the downgrade drops
the four tables and nothing else; upgrading again works, the catalogue is clean and ``alembic
check`` passes.
"""

from __future__ import annotations

import uuid

import pytest
from alembic import command
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import IntegrityError

from app.platform import rls
from tests.migrations.test_expand_e0_14 import (  # noqa: F401 (scratch_db is a fixture)
    _alembic_config,
    scratch_db,
)

BEFORE = "e8a01d6f3b52"
REVISION = "e8b02a4c7d16"
TABLES = {"agent_runs", "agent_suggestions", "agent_decisions", "agent_steps"}

AGENCY = "5b0a7c7e-0d3f-4c55-9f43-0b2b8f0d6d11"


def _run(conn: object, status: str, campaign: str) -> str:
    run_id = str(uuid.uuid4())
    conn.execute(  # type: ignore[attr-defined]
        text(
            "INSERT INTO agent_runs (id, agency_id, campaign_id, kind, status, thread_id, "
            "started_by_user_id) VALUES (:id, :agency, :campaign, 'rediscovery', :status, "
            ":thread, :user)"
        ),
        {
            "id": run_id,
            "agency": AGENCY,
            "campaign": campaign,
            "status": status,
            "thread": f"{AGENCY}:{run_id}",
            "user": str(uuid.uuid4()),
        },
    )
    return run_id


def test_upgrade_creates_the_tables_and_downgrade_drops_only_them(scratch_db: str) -> None:  # noqa: F811
    cfg = _alembic_config()
    engine = create_engine(scratch_db)
    try:
        command.upgrade(cfg, BEFORE)
        with engine.connect() as conn:
            before = set(inspect(conn).get_table_names())

        command.upgrade(cfg, REVISION)
        with engine.connect() as conn:
            assert set(inspect(conn).get_table_names()) - before == TABLES
            assert rls.catalogue_problems(conn) == []
            assert set(rls.tenant_tables(conn)) >= TABLES
            granted = {
                privilege
                for privilege in ("SELECT", "INSERT", "UPDATE", "DELETE")
                if conn.scalar(
                    text("SELECT has_table_privilege(:role, 'agent_decisions', :privilege)"),
                    {"role": rls.APP_ROLE, "privilege": privilege},
                )
            }
            assert granted == {"SELECT", "INSERT"}

            # One active run per campaign; a finished one does not count. (As the owner: its
            # maintenance policy lets it write any agency's rows.)
            campaign = str(uuid.uuid4())
            _run(conn, "completed", campaign)
            run_id = _run(conn, "awaiting_approval", campaign)
            with (
                pytest.raises(IntegrityError, match="uq_agent_runs_active_campaign"),
                conn.begin_nested(),
            ):
                _run(conn, "queued", campaign)

            # Deleting the run removes its suggestions and decisions.
            suggestion = str(uuid.uuid4())
            conn.execute(
                text(
                    "INSERT INTO agent_suggestions (id, agency_id, run_id, person_id, rank, "
                    "status) VALUES (:id, :agency, :run, :person, 1, 'pending')"
                ),
                {"id": suggestion, "agency": AGENCY, "run": run_id, "person": str(uuid.uuid4())},
            )
            conn.execute(
                text(
                    "INSERT INTO agent_decisions (id, agency_id, run_id, suggestion_id, decision, "
                    "decided_by_user_id) VALUES (:id, :agency, :run, :suggestion, 'approve', "
                    ":user)"
                ),
                {
                    "id": str(uuid.uuid4()),
                    "agency": AGENCY,
                    "run": run_id,
                    "suggestion": suggestion,
                    "user": str(uuid.uuid4()),
                },
            )
            conn.execute(text("DELETE FROM agent_runs WHERE id = :id"), {"id": run_id})
            assert conn.scalar(text("SELECT count(*) FROM agent_decisions")) == 0
            assert conn.scalar(text("SELECT count(*) FROM agent_suggestions")) == 0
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
