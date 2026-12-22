"""agencies.features and agencies.demo: per-agency feature flags and the demo marker (E6-07)

Spec EPIC-06-08 §8.3, §10.6 and §13.

- ``features text[] NOT NULL DEFAULT '{}'``: the agency's feature flags, ``semantic_search``
  (indexing, backfill, the search endpoint and UI) and ``talent_rediscovery`` (the agent). Two
  checks: only those two values, and ``talent_rediscovery`` only together with
  ``semantic_search``. Every existing agency starts with none.
- ``demo boolean NOT NULL DEFAULT false``: the agency holds fictional demo data only. Set by
  ``app.devtools.seed_demo`` (and the golden-set generator, E6-05), never by the API or an
  operator command; the paid-tier guard lets a flag be turned on without ``AI_PAID_TIER`` only
  for such an agency. Every existing agency starts as not a demo one: running ``seed_demo``
  again marks R2's two demo agencies.

``agencies`` is identity's global table (no row-level security, spec §6.4), and E2-04's grants
already cover new columns. Adding a column with a constant default and the two checks is a
catalogue change plus one scan of a table of a few rows, under a brief ACCESS EXCLUSIVE lock;
``lock_timeout`` makes it fail fast behind a long transaction (sign-in reads this table).

Downgrade drops both columns (and the checks with them): the flags and the marker are lost.

Revision ID: e6g07c4a8e15
Revises: e6b02d5a9c31
Create Date: 2026-12-12 15:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "e6g07c4a8e15"
down_revision: str | None = "e6b02d5a9c31"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

LOCK_TIMEOUT = "5s"
TABLE = "agencies"


def upgrade() -> None:
    op.execute(f"SET LOCAL lock_timeout = '{LOCK_TIMEOUT}'")
    op.add_column(
        TABLE,
        sa.Column(
            "features",
            postgresql.ARRAY(sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::text[]"),
        ),
    )
    op.add_column(
        TABLE,
        sa.Column("demo", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.create_check_constraint(
        "ck_agencies_features_known",
        TABLE,
        "features <@ ARRAY['semantic_search', 'talent_rediscovery']::text[]",
    )
    op.create_check_constraint(
        "ck_agencies_features_rediscovery_needs_search",
        TABLE,
        "NOT ('talent_rediscovery' = ANY (features)) OR 'semantic_search' = ANY (features)",
    )


def downgrade() -> None:
    op.execute(f"SET LOCAL lock_timeout = '{LOCK_TIMEOUT}'")
    op.drop_constraint("ck_agencies_features_rediscovery_needs_search", TABLE, type_="check")
    op.drop_constraint("ck_agencies_features_known", TABLE, type_="check")
    op.drop_column(TABLE, "demo")
    op.drop_column(TABLE, "features")
