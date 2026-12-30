"""hiring: application_assessments, application_events, low_match (E7-03)

Scores computed from verified verdicts (spec EPIC-07 §6, §8):

- ``application_assessments``: one row per score of an application, with the campaign brief it
  judged (``brief_id``), the verified verdicts and their quotes, the score's parts, the model,
  the prompt version and the tokens. ``requested_by_user_id`` is the user who asked for a
  rescore, ``NULL`` for an upload.
- ``application_events``: a person's actions on an application (§9.1). E7-03 writes
  ``rescore_requested``; E7-06 the others.
- Both refer to their application by ``(agency_id, application_id) -> applications(agency_id,
  id) ON DELETE CASCADE``, so ``applications`` gains ``UNIQUE (agency_id, id)``; an assessment
  refers to its brief the same way. **Row-level security:** ``enable_tenant_rls``. **Grants:**
  narrowed to ``SELECT, INSERT`` (append-only, like ``agent_decisions``); deleting an application
  still removes them, since a cascade runs as the table's owner.
- ``applications.assessment_id``: the newest assessment (``(agency_id, assessment_id) ->
  application_assessments``), ``NULL`` for a score made before E7-03.
  ``applications.reviewer_category``: a person's category, kept apart from the AI's (§9.2).
- **The category ``rejected`` becomes ``low_match``** (§6.4): the AI never rejects.

New columns are nullable with no default: adding them rewrites nothing. The rename updates the
rows with ``category = 'rejected'``.

Downgrade drops the tables and columns (the assessments and events are lost) and renames
``low_match`` back to ``rejected``.

Revision ID: e7c03a5b9d42
Revises: e7b02c4d8a31
Create Date: 2026-12-30 10:00:00.000000
"""

from collections.abc import Sequence

from alembic import op

from app.platform.rls import APP_ROLE, enable_tenant_rls

revision: str = "e7c03a5b9d42"
down_revision: str | None = "e7b02c4d8a31"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLES = ("application_assessments", "application_events")
EVENT_KINDS = (
    "stage_changed",
    "category_changed",
    "flag_dismissed",
    "identity_revealed",
    "rescore_requested",
)


def _application_fk(table: str) -> str:
    return (
        f"CONSTRAINT fk_{table}_agency_id_application_id_applications "
        "FOREIGN KEY (agency_id, application_id) "
        "REFERENCES applications (agency_id, id) ON DELETE CASCADE"
    )


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute(
        "ALTER TABLE applications ADD CONSTRAINT uq_applications_agency_id_id "
        "UNIQUE (agency_id, id)"
    )
    op.execute(
        f"""
        CREATE TABLE application_assessments (
            id uuid NOT NULL,
            agency_id uuid NOT NULL,
            application_id uuid NOT NULL,
            resume_id uuid NOT NULL,
            brief_id uuid NOT NULL,
            score double precision NOT NULL,
            category varchar(30) NOT NULL,
            must_score double precision,
            nice_score double precision,
            years_score double precision,
            years_of_experience double precision,
            verdicts jsonb NOT NULL,
            quotes integer NOT NULL DEFAULT 0,
            quotes_dropped integer NOT NULL DEFAULT 0,
            model text NOT NULL,
            prompt_version text NOT NULL DEFAULT '',
            input_tokens integer NOT NULL DEFAULT 0,
            output_tokens integer NOT NULL DEFAULT 0,
            requested_by_user_id uuid,
            created_at timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (id),
            CONSTRAINT uq_application_assessments_agency_id_id UNIQUE (agency_id, id),
            {_application_fk("application_assessments")},
            CONSTRAINT fk_application_assessments_agency_id_brief_id_campaign_briefs
                FOREIGN KEY (agency_id, brief_id)
                REFERENCES campaign_briefs (agency_id, id) ON DELETE CASCADE
        )
        """
    )
    op.execute(
        "CREATE INDEX ix_application_assessments_agency_id_application_id "
        "ON application_assessments (agency_id, application_id)"
    )
    kinds = ", ".join(f"'{k}'" for k in EVENT_KINDS)
    op.execute(
        f"""
        CREATE TABLE application_events (
            id bigint GENERATED ALWAYS AS IDENTITY,
            agency_id uuid NOT NULL,
            application_id uuid NOT NULL,
            kind text NOT NULL,
            actor_user_id uuid NOT NULL,
            from_value text,
            to_value text,
            reason text,
            detail jsonb NOT NULL DEFAULT '{{}}'::jsonb,
            ai_category varchar(30),
            occurred_at timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (id),
            CONSTRAINT ck_application_events_kind CHECK (kind IN ({kinds})),
            {_application_fk("application_events")}
        )
        """
    )
    op.execute(
        "CREATE INDEX ix_application_events_agency_id_application_id "
        "ON application_events (agency_id, application_id)"
    )
    for table in TABLES:
        for statement in enable_tenant_rls(table):
            op.execute(statement)
        # Append-only by grant (spec §8.1), like agent_decisions: a correction is a new row.
        op.execute(f"REVOKE UPDATE, DELETE ON {table} FROM {APP_ROLE}")

    op.execute("ALTER TABLE applications ADD COLUMN assessment_id uuid")
    op.execute("ALTER TABLE applications ADD COLUMN reviewer_category varchar(30)")
    op.execute(
        "ALTER TABLE applications ADD CONSTRAINT "
        "fk_applications_agency_id_assessment_id_application_assessments "
        "FOREIGN KEY (agency_id, assessment_id) REFERENCES application_assessments (agency_id, id)"
    )
    op.execute("UPDATE applications SET category = 'low_match' WHERE category = 'rejected'")


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute("UPDATE applications SET category = 'rejected' WHERE category = 'low_match'")
    op.execute(
        "ALTER TABLE applications DROP CONSTRAINT IF EXISTS "
        "fk_applications_agency_id_assessment_id_application_assessments"
    )
    op.execute("ALTER TABLE applications DROP COLUMN IF EXISTS reviewer_category")
    op.execute("ALTER TABLE applications DROP COLUMN IF EXISTS assessment_id")
    for table in reversed(TABLES):
        op.execute(f"DROP TABLE IF EXISTS {table}")
    op.execute("ALTER TABLE applications DROP CONSTRAINT IF EXISTS uq_applications_agency_id_id")
