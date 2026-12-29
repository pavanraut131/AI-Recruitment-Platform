"""hiring: campaign_briefs, a campaign's brief per version (E7-02)

The requirements a campaign's resumes are judged against (spec EPIC-07 §5): its role, description
and required skills read by the ``brief_job`` prompt into must-haves, nice-to-haves, minimum
years and protected requirements set aside, stored as a new version each time those three
change.

- ``campaign_briefs``: one row per version, ``(agency_id, campaign_id, version)`` unique.
  ``source_hash`` is the hash of the role, description and skills it was read from, so an edit
  that changes none of them makes no version. ``model`` is ``fallback`` for a brief built by code
  when reading failed with no earlier version (spec §5.2). It refers to its campaign by the
  composite foreign key ``(agency_id, campaign_id) -> campaigns(agency_id, id) ON DELETE
  CASCADE``. **Row-level security:** ``enable_tenant_rls``; E2-04's default privileges give
  ``hireflow_app`` ``SELECT, INSERT, UPDATE, DELETE``.
- ``campaigns.brief_status``: ``reading`` while a version is being read, ``ready``, ``failed``;
  ``NULL`` for a campaign never read (those made before E7-02, until
  ``python -m app.modules.ingestion.backfill_briefs``).
- ``agent_runs.brief_id``: the campaign brief a run judged against (a plain id: another
  module's row, ADR 0003); ``NULL`` for a run that read its own.

New columns are nullable with no default: adding them rewrites nothing.

Downgrade drops the table and the columns: the briefs are lost (they can be read again).

Revision ID: e7b02c4d8a31
Revises: e8c05b1d2a73
Create Date: 2026-12-29 16:00:00.000000
"""

from collections.abc import Sequence

from alembic import op

from app.platform.rls import enable_tenant_rls

revision: str = "e7b02c4d8a31"
down_revision: str | None = "e8c05b1d2a73"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

BRIEF_STATUSES = ("reading", "ready", "failed")


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute(
        """
        CREATE TABLE campaign_briefs (
            id uuid NOT NULL,
            agency_id uuid NOT NULL,
            campaign_id uuid NOT NULL,
            version integer NOT NULL,
            brief jsonb NOT NULL,
            source_hash text NOT NULL,
            model text NOT NULL,
            prompt_version text NOT NULL DEFAULT '',
            input_tokens integer NOT NULL DEFAULT 0,
            output_tokens integer NOT NULL DEFAULT 0,
            created_at timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (id),
            CONSTRAINT uq_campaign_briefs_agency_id_id UNIQUE (agency_id, id),
            CONSTRAINT uq_campaign_briefs_agency_id_campaign_id_version
                UNIQUE (agency_id, campaign_id, version),
            CONSTRAINT ck_campaign_briefs_version CHECK (version >= 1),
            CONSTRAINT fk_campaign_briefs_agency_id_campaign_id_campaigns
                FOREIGN KEY (agency_id, campaign_id)
                REFERENCES campaigns (agency_id, id) ON DELETE CASCADE
        )
        """
    )
    for statement in enable_tenant_rls("campaign_briefs"):
        op.execute(statement)
    statuses = ", ".join(f"'{s}'" for s in BRIEF_STATUSES)
    op.execute("ALTER TABLE campaigns ADD COLUMN brief_status text")
    op.execute(
        "ALTER TABLE campaigns ADD CONSTRAINT ck_campaigns_brief_status "
        f"CHECK (brief_status IN ({statuses}))"
    )
    op.execute("ALTER TABLE agent_runs ADD COLUMN brief_id uuid")


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute("ALTER TABLE agent_runs DROP COLUMN IF EXISTS brief_id")
    op.execute("ALTER TABLE campaigns DROP CONSTRAINT IF EXISTS ck_campaigns_brief_status")
    op.execute("ALTER TABLE campaigns DROP COLUMN IF EXISTS brief_status")
    op.execute("DROP TABLE IF EXISTS campaign_briefs")
