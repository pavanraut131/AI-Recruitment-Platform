"""ingestion.ai_usage_daily: what indexing used, per agency, day and model (E6-03)

A new table only (spec EPIC-06-08 §8.3, §11.4), owned by ``ingestion`` and under agency
row-level security. Nothing existing changes.

- ``ai_usage_daily``: one row per ``(agency_id, day, model)`` (the primary key), with the tokens
  counted so far that day: ``embedding_tokens``, ``input_tokens``, ``output_tokens``, and
  ``requests``, the provider calls (free-tier limits are counted in requests per minute and per
  day, so the count is kept next to the tokens). ``day`` is the UTC date. Indexing People
  (``ingestion.index_person``) adds to it after every embedding call, with an
  ``INSERT … ON CONFLICT DO UPDATE``; the agent's usage is in its own tables (E8).
- **Row-level security:** ``enable_tenant_rls``. **Grants:** none here: E2-04's default privileges
  give ``hireflow_app`` ``SELECT, INSERT, UPDATE, DELETE`` on tables the owner creates.

Downgrade drops the table: the counts are lost (nothing else reads them yet).

Revision ID: e6c03f7b2d64
Revises: e6g07c4a8e15
Create Date: 2026-12-12 18:00:00.000000
"""

from collections.abc import Sequence

from alembic import op

from app.platform.rls import enable_tenant_rls

revision: str = "e6c03f7b2d64"
down_revision: str | None = "e6g07c4a8e15"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE = "ai_usage_daily"


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute(
        f"""
        CREATE TABLE {TABLE} (
            agency_id uuid NOT NULL,
            day date NOT NULL,
            model text NOT NULL,
            embedding_tokens bigint NOT NULL DEFAULT 0,
            input_tokens bigint NOT NULL DEFAULT 0,
            output_tokens bigint NOT NULL DEFAULT 0,
            requests integer NOT NULL DEFAULT 0,
            updated_at timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (agency_id, day, model),
            CONSTRAINT ck_{TABLE}_counts CHECK (
                embedding_tokens >= 0 AND input_tokens >= 0 AND output_tokens >= 0
                AND requests >= 0
            )
        )
        """
    )
    for statement in enable_tenant_rls(TABLE):
        op.execute(statement)


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute(f"DROP TABLE IF EXISTS {TABLE}")
