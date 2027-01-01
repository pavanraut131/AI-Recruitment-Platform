"""hiring and identity: blind review, per campaign and the agency's default (E7-08)

Blind review (spec EPIC-07 §4.6, §8.2, §9.5):

- ``agencies.blind_review_default``: whether a new campaign of the agency is blind unless its
  creator says otherwise (Settings → Agency, ``agency:manage``).
- ``campaigns.blind_review``: whether the campaign's candidates are shown without their identity
  until a person reveals one. Set when the campaign is created (from the agency's default, or
  the creator's choice) and changed with ``campaign:write``; changing the agency's default
  never changes an existing campaign.

Both are ``NOT NULL DEFAULT false``: every existing agency and campaign stays as it is. Reveals
are ``identity_revealed`` events, already allowed by ``ck_application_events_kind`` (E7-03).

Downgrade drops both columns.

Revision ID: e7e08a1b2c3d
Revises: e7d04b6c1f28
Create Date: 2026-12-31 12:00:00.000000
"""

from collections.abc import Sequence

from alembic import op

revision: str = "e7e08a1b2c3d"
down_revision: str | None = "e7d04b6c1f28"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute(
        "ALTER TABLE agencies ADD COLUMN blind_review_default boolean NOT NULL DEFAULT false"
    )
    op.execute("ALTER TABLE campaigns ADD COLUMN blind_review boolean NOT NULL DEFAULT false")


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute("ALTER TABLE campaigns DROP COLUMN blind_review")
    op.execute("ALTER TABLE agencies DROP COLUMN blind_review_default")
