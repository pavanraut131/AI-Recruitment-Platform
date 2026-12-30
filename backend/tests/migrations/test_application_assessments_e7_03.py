"""E7-03 migration (``e7c03a5b9d42``): assessments, application events, ``low_match``.

Upgrade -> downgrade -> upgrade on a throwaway database: the two tables are created as tenant
tables the application role may only read and add to (append-only, spec EPIC-07 §8.1); the
applications gain ``assessment_id`` and ``reviewer_category``; an application categorised
``rejected`` reads ``low_match``. The downgrade puts ``rejected`` back and drops exactly what the
upgrade added; upgrading again works, the catalogue is clean and ``alembic check`` passes.
"""

from __future__ import annotations

import uuid
from typing import Any

from alembic import command
from sqlalchemy import create_engine, inspect, text

from app.platform import rls
from tests.migrations.test_expand_e0_14 import (  # noqa: F401 (scratch_db is a fixture)
    _alembic_config,
    scratch_db,
)

BEFORE = "e7b02c4d8a31"
REVISION = "e7c03a5b9d42"
TABLES = {"application_assessments", "application_events"}


def _application(conn: Any, category: str) -> str:
    agency, client, campaign, application = (str(uuid.uuid4()) for _ in range(4))
    conn.execute(
        text("INSERT INTO agencies (id, name, slug, status) VALUES (:id, 'A', :id, 'active')"),
        {"id": agency},
    )
    conn.execute(
        text("INSERT INTO clients (id, agency_id, name, status) VALUES (:c, :a, 'C', 'active')"),
        {"c": client, "a": agency},
    )
    conn.execute(
        text(
            "INSERT INTO campaigns (id, agency_id, client_id, title, role, required_skills, "
            "status) VALUES (:id, :a, :c, 'T', 'R', '[]', 'active')"
        ),
        {"id": campaign, "a": agency, "c": client},
    )
    conn.execute(
        text(
            "INSERT INTO applications (id, agency_id, campaign_id, person_id, resume_id, "
            "category, strengths, weaknesses, missing_skills) "
            "VALUES (:id, :a, :c, :p, :r, :category, '[]', '[]', '[]')"
        ),
        {
            "id": application,
            "a": agency,
            "c": campaign,
            "p": str(uuid.uuid4()),
            "r": str(uuid.uuid4()),
            "category": category,
        },
    )
    return application


def _categories(conn: Any) -> dict[str, str]:
    return dict(conn.execute(text("SELECT id::text, category FROM applications")).all())


def _granted(conn: Any, table: str) -> set[str]:
    return {
        privilege
        for privilege in ("SELECT", "INSERT", "UPDATE", "DELETE")
        if conn.scalar(
            text("SELECT has_table_privilege(:role, :table, :privilege)"),
            {"role": rls.APP_ROLE, "table": table, "privilege": privilege},
        )
    }


def test_upgrade_adds_the_tables_and_low_match_and_downgrade_undoes_them(scratch_db: str) -> None:  # noqa: F811
    cfg = _alembic_config()
    engine = create_engine(scratch_db)
    try:
        command.upgrade(cfg, BEFORE)
        with engine.begin() as conn:
            tables = set(inspect(conn).get_table_names())
            columns = {c["name"] for c in inspect(conn).get_columns("applications")}
            rejected, weak = _application(conn, "rejected"), _application(conn, "weak_match")

        command.upgrade(cfg, REVISION)
        with engine.connect() as conn:
            assert set(inspect(conn).get_table_names()) - tables == TABLES
            added = {c["name"] for c in inspect(conn).get_columns("applications")} - columns
            assert added == {"assessment_id", "reviewer_category"}
            assert _categories(conn) == {rejected: "low_match", weak: "weak_match"}
            assert set(rls.tenant_tables(conn)) >= TABLES
            assert all(_granted(conn, table) == {"SELECT", "INSERT"} for table in TABLES)
            assert rls.catalogue_problems(conn) == []

        command.downgrade(cfg, BEFORE)
        with engine.connect() as conn:
            assert set(inspect(conn).get_table_names()) == tables
            assert {c["name"] for c in inspect(conn).get_columns("applications")} == columns
            assert _categories(conn) == {rejected: "rejected", weak: "weak_match"}

        command.upgrade(cfg, "head")
        with engine.connect() as conn:
            assert rls.catalogue_problems(conn) == []
        command.check(cfg)  # raises if the models and the migrated schema differ
    finally:
        engine.dispose()
