"""ingestion: resume_integrity, a resume's check for hidden text and instructions (E7-04)

Integrity checks at extraction (spec EPIC-07 §7, §8.1):

- ``resume_integrity``: one row per resume checked. ``checked`` is false for a scanned PDF read
  by OCR, or a seeded resume with no PDF, with the ``reason``; ``flags`` lists what a person
  should look at (hidden text, instructions aimed at the AI) with up to three excerpts each;
  ``hidden_text`` is what was removed from ``resumes.raw_text``, at most 2,000 characters.
- It refers to its resume by ``(agency_id, resume_id) -> resumes(agency_id, id) ON DELETE
  CASCADE``, so ``resumes`` gains ``UNIQUE (agency_id, id)``. **Row-level security:**
  ``enable_tenant_rls``, with the usual grants (a check is written once; the backfill and the
  guard before rescoring write the rows of resumes stored earlier).

Resumes stored before this migration have no row; ``python -m
app.modules.ingestion.check_integrity`` checks them (§7.4), and rescoring and the agent's copy
check one that has none before it reaches a model.

Downgrade drops the table (the checks are lost; the text already removed from ``raw_text`` stays
removed) and the unique constraint.

Revision ID: e7d04b6c1f28
Revises: e7c03a5b9d42
Create Date: 2026-12-30 16:00:00.000000
"""

from collections.abc import Sequence

from alembic import op

from app.platform.rls import enable_tenant_rls

revision: str = "e7d04b6c1f28"
down_revision: str | None = "e7c03a5b9d42"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute("ALTER TABLE resumes ADD CONSTRAINT uq_resumes_agency_id_id UNIQUE (agency_id, id)")
    op.execute(
        """
        CREATE TABLE resume_integrity (
            resume_id uuid NOT NULL,
            agency_id uuid NOT NULL,
            checked boolean NOT NULL,
            reason text,
            flags jsonb NOT NULL DEFAULT '[]'::jsonb,
            hidden_text text,
            created_at timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (resume_id),
            CONSTRAINT ck_resume_integrity_reason CHECK (checked OR reason IS NOT NULL),
            CONSTRAINT fk_resume_integrity_agency_id_resume_id_resumes
                FOREIGN KEY (agency_id, resume_id)
                REFERENCES resumes (agency_id, id) ON DELETE CASCADE
        )
        """
    )
    for statement in enable_tenant_rls("resume_integrity"):
        op.execute(statement)


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute("DROP TABLE resume_integrity")
    op.execute("ALTER TABLE resumes DROP CONSTRAINT uq_resumes_agency_id_id")
