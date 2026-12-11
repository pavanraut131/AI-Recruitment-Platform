"""applications.stage_changed_at: when an application entered its current stage (H1)

Home v2 (``docs/specs/HOME-v2.md`` §3) shows candidates stuck in a stage for 7+ days and offers
waiting for 5+ days, which needs to know when the stage last changed. ``updated_at`` cannot say:
notes, a category override and a re-scored resume move it too.

Upgrade adds the nullable column (a catalog-only change in Postgres 16, under a brief ACCESS
EXCLUSIVE lock; ``lock_timeout`` makes it fail fast behind a long transaction) and backfills the
rows that have a stage from ``updated_at``, the best estimate there is: the stage changed at the
latest then. Rows without a stage keep ``NULL`` (the column is ``NULL`` while there is no stage).
The backfill is one ``UPDATE`` of the staged rows only, run as the owner role, which row-level
security lets see every agency; no trigger touches ``updated_at``.

Downgrade drops the column (the backfilled and recorded times are lost; the pre-H1 code never
read them).

Revision ID: h1a5c2e7d930
Revises: e2f12a6c9d40
Create Date: 2026-12-11 12:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "h1a5c2e7d930"
down_revision: str | None = "e2f12a6c9d40"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

LOCK_TIMEOUT = "5s"


def upgrade() -> None:
    op.execute(f"SET LOCAL lock_timeout = '{LOCK_TIMEOUT}'")
    op.add_column(
        "applications",
        sa.Column("stage_changed_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.execute(
        "UPDATE applications SET stage_changed_at = updated_at WHERE pipeline_stage IS NOT NULL"
    )


def downgrade() -> None:
    op.execute(f"SET LOCAL lock_timeout = '{LOCK_TIMEOUT}'")
    op.drop_column("applications", "stage_changed_at")
