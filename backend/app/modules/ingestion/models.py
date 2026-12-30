"""ingestion ORM models: ``Resume`` (the ``resumes`` table).

Private to the ingestion module: other modules and ``app.api`` use
``app.modules.ingestion.service`` instead.

``resumes.campaign_id`` refers to hiring's ``campaigns`` table. It is a plain UUID, with no ORM
relationship to ``Campaign`` and, since the contract migration (E0-20), no foreign key either
(ADR 0003: cross-module links are ids). Deleting a campaign therefore does not delete its resumes
in the database: ``app.api`` has ingestion delete them, in the same transaction
(``service.delete_campaign_resumes``), and their stored PDFs after the commit.

``resumes.person_id`` refers to talent's ``people`` table: a plain UUID with no foreign key
(ADR 0003). It, ``extracted`` and ``processing_step`` were added by the E0-14 expand migration as
nullable columns (a metadata-only ``ADD COLUMN`` in Postgres, no table rewrite). The upload
pipeline (``tasks.process_candidate_ai``) writes them since E0-16; the backfill (E0-17) filled
them for the resumes processed before. Since the read switch (E0-19) ``extracted`` is also what
the legacy candidate endpoints show as the candidate's name, contacts and profile.

**Tenancy (EPIC-02).** ``resumes.agency_id`` (identity's agency, ``NOT NULL``) and
``uploaded_by_user_id`` (identity's user, from E2-05) are plain UUIDs with no foreign key
(ADR 0003), added by the E2-01 expand migration; E2-02 backfilled ``agency_id``, made it
``NOT NULL`` and added the index ``(agency_id, campaign_id)`` (a campaign's resumes). The upload
sets ``agency_id`` from its session (``app.platform.tenancy``).

``ai_usage_daily`` (E6-03, migration ``e6c03f7b2d64``; spec EPIC-06-08 §8.3, §11.4): what indexing
People for talent search used with the AI provider, per agency, UTC day and model, under agency
row-level security. ``ingestion.indexing`` adds to it after every embedding call.

**Sourced copies (E8-05, migration ``e8c05b1d2a73``; spec EPIC-06-08 §7.6).** Approving a
suggestion of the rediscovery agent copies the Person's latest resume into the campaign: a new row
with ``origin = 'talent_pool'`` and ``source_resume_id`` (the resume it was copied from; a plain
id, the source may be deleted with its campaign while the copy stays), the source's text,
extraction, upload time and Person, and its own PDF under the campaign. So a campaign owns every
resume of its applications, and deleting one never touches another campaign's.

**Integrity (E7-04, migration ``e7d04b6c1f28``; spec EPIC-07 §7, §8.1).** ``resume_integrity``
holds one row per resume checked for hidden text and instructions aimed at the AI: whether its
text layer was checked (``checked`` is false for a scan read by OCR, or a seeded resume with no
PDF, with the ``reason``), its flags and the hidden text removed from ``resumes.raw_text`` (at
most 2,000 characters). It refers to its resume by ``(agency_id, resume_id) -> resumes(agency_id,
id) ON DELETE CASCADE``, so ``resumes`` gained ``UNIQUE (agency_id, id)``; it is under agency
row-level security. A talent-pool copy gets a copy of its source's row.
"""

import uuid
from datetime import date, datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.platform.database import Base


class ResumeOrigin(str):
    upload = "upload"
    talent_pool = "talent_pool"


class ResumeStatus(str):
    pending = "pending"
    extracting = "extracting"
    processing = "processing"
    done = "done"
    failed = "failed"


class Resume(Base):
    __tablename__ = "resumes"
    __table_args__ = (
        # A campaign's resumes, within the agency (lists, counts, the campaign delete).
        Index("ix_resumes_agency_id_campaign_id", "agency_id", "campaign_id"),
        # Added by e8c05b1d2a73 (E8-05): an upload, or a talent-pool copy made by an approval.
        CheckConstraint("origin IN ('upload', 'talent_pool')", name="ck_resumes_origin"),
        # Added by e7d04b6c1f28 (E7-04): the target of resume_integrity's composite foreign key.
        UniqueConstraint("agency_id", "id", name="uq_resumes_agency_id_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    # Hiring-owned campaign (no foreign key, ADR 0003).
    campaign_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    original_filename: Mapped[str] = mapped_column(String(500), nullable=False)
    file_hash: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    storage_path: Mapped[str] = mapped_column(String(1000), nullable=False)
    file_size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="pending", nullable=False)
    retry_count: Mapped[int] = mapped_column(Integer, default=0)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    celery_task_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    uploaded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    # Person/Application split (spec §4, §5.1). All nullable, so existing rows are left as they are.
    # Talent-owned Person this resume resolved to (no foreign key, ADR 0003). Indexed for "resumes
    # of this person" and the spec §6.3 verification.
    person_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), nullable=True, index=True
    )
    # Snapshot of the AI extraction for this file; when set, extraction is skipped on retry.
    extracted: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    # extract_text | extract_profile | resolve_person | score | save: the current step while
    # processing, the failed step after a failure. No CHECK constraint: adding one to an existing
    # table scans it under an exclusive lock, and the values are owned by the pipeline code.
    processing_step: Mapped[str | None] = mapped_column(String(20), nullable=True)
    # The text extracted from the PDF (step ``extract_text``), read by the AI step. Added by the
    # E0-19 expand migration: until the read switch it lived on the legacy candidate
    # (``candidates.raw_text``; the contract migration copied what was left there onto the
    # resume before dropping the table). Never part of an API response.
    raw_text: Mapped[str | None] = mapped_column(Text, nullable=True)

    # Tenancy: identity's agency (no foreign key); see the module docstring.
    agency_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    # identity's user who uploaded the file; NULL before sign-in exists (E2-05).
    uploaded_by_user_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)

    # Where the resume came from (E8-05): an upload, or a copy made by an agent approval.
    origin: Mapped[str] = mapped_column(
        Text, nullable=False, default=ResumeOrigin.upload, server_default=text("'upload'")
    )
    # The resume a talent-pool copy was made from (no foreign key; see the module docstring).
    source_resume_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)


class AiUsageDaily(Base):
    """The AI provider's usage by indexing and by reading campaign briefs, per agency, UTC day
    and model (spec EPIC-06-08 §8.3, EPIC-07 §5). ``requests`` counts provider calls: free-tier
    limits are in requests per minute and per day. ``input_tokens`` / ``output_tokens`` are for
    generation calls (the briefs, E7-02; the agent's usage is in its own tables, E8)."""

    __tablename__ = "ai_usage_daily"
    __table_args__ = (
        CheckConstraint(
            "embedding_tokens >= 0 AND input_tokens >= 0 AND output_tokens >= 0 AND requests >= 0",
            name="ck_ai_usage_daily_counts",
        ),
    )

    # Tenancy: identity's agency (no foreign key, ADR 0003).
    agency_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    day: Mapped[date] = mapped_column(Date, primary_key=True)
    # The provider's model name (gemini-embedding-2, fake-hash), as ai.Usage reports it.
    model: Mapped[str] = mapped_column(Text, primary_key=True)
    embedding_tokens: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, server_default=text("0")
    )
    input_tokens: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, server_default=text("0")
    )
    output_tokens: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, server_default=text("0")
    )
    requests: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class ResumeIntegrity(Base):
    """A resume's integrity check (E7-04, spec EPIC-07 §7): see the module docstring. ``flags``
    is a list of ``{"kind": "hidden_text" | "instructions", "excerpts": [{"text", "page",
    "hidden"}]}``, at most three excerpts each (``page`` is null for text read by OCR)."""

    __tablename__ = "resume_integrity"
    __table_args__ = (
        ForeignKeyConstraint(
            ["agency_id", "resume_id"],
            ["resumes.agency_id", "resumes.id"],
            name="fk_resume_integrity_agency_id_resume_id_resumes",
            ondelete="CASCADE",
        ),
        CheckConstraint("checked OR reason IS NOT NULL", name="ck_resume_integrity_reason"),
    )

    resume_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    agency_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    checked: Mapped[bool] = mapped_column(Boolean, nullable=False)
    # Why it wasn't checked: "scanned" (read by OCR) or "seeded" (a seeded resume, no PDF).
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    flags: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, nullable=False, default=list, server_default=text("'[]'::jsonb")
    )
    hidden_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
