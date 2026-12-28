"""Sourced applications: a resume's origin and source, an application's sourcing run (E8-05)

Spec EPIC-06-08 §7.6 and §8.3. Approving a suggestion of the rediscovery agent copies the
Person's latest resume into the campaign and creates the application on that copy, in the new
``sourced`` stage (``pipeline_stage`` is free text: no constraint to change). These columns
record where such a resume and application came from:

- ``resumes.origin`` text NOT NULL DEFAULT ``'upload'``: ``upload`` or ``talent_pool`` (a copy
  made by an approval), with a check. The check is validated here (the schema at head has no
  ``NOT VALID`` constraint, E2-02's contract): one scan of ``resumes`` under the lock, a
  comparison per row, short at an agency's size;
- ``resumes.source_resume_id`` uuid NULL: the resume a copy was made from (no foreign key: the
  source may be deleted with its campaign, and the copy stays);
- ``applications.sourced_by_run_id`` uuid NULL: the agent run whose approval created it (no
  foreign key, ADR 0003: ``agent_runs`` is the agents module's).

Every other change is catalog-only in Postgres 16 (a constant default is stored in the catalog,
not written to each row). All run under a brief ACCESS EXCLUSIVE lock; ``lock_timeout`` makes the
migration fail fast behind a long transaction.

Downgrade drops the three columns. Copied resumes and sourced applications stay as ordinary
rows; an application still in ``sourced`` keeps that stage, which older code shows as unknown.

Revision ID: e8c05b1d2a73
Revises: e8b02a4c7d16
Create Date: 2026-12-28 18:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "e8c05b1d2a73"
down_revision: str | None = "e8b02a4c7d16"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

LOCK_TIMEOUT = "5s"
ORIGIN_CHECK = "ck_resumes_origin"


def upgrade() -> None:
    op.execute(f"SET LOCAL lock_timeout = '{LOCK_TIMEOUT}'")
    op.add_column(
        "resumes",
        sa.Column("origin", sa.Text(), nullable=False, server_default=sa.text("'upload'")),
    )
    op.add_column(
        "resumes", sa.Column("source_resume_id", postgresql.UUID(as_uuid=True), nullable=True)
    )
    op.execute(
        f"ALTER TABLE resumes ADD CONSTRAINT {ORIGIN_CHECK} "
        "CHECK (origin IN ('upload', 'talent_pool'))"
    )
    op.add_column(
        "applications",
        sa.Column("sourced_by_run_id", postgresql.UUID(as_uuid=True), nullable=True),
    )


def downgrade() -> None:
    op.execute(f"SET LOCAL lock_timeout = '{LOCK_TIMEOUT}'")
    op.drop_column("applications", "sourced_by_run_id")
    op.drop_constraint(ORIGIN_CHECK, "resumes", type_="check")
    op.drop_column("resumes", "source_resume_id")
    op.drop_column("resumes", "origin")
