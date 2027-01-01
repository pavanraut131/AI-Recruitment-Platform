"""hiring ORM models: ``Client``, ``Campaign``, ``CampaignBrief``, ``Application``,
``ApplicationAssessment`` and ``ApplicationEvent``.

Tables ``clients`` (E2-01), ``campaigns`` and ``applications`` (created by the E0-14 expand
migration). The upload pipeline writes ``applications`` through ``service.upsert_application``;
the API reads and writes them since the read switch (E0-19). The legacy ``candidates`` table was
dropped by the contract migration (E0-20, spec §6.1 phase 5), and ``legacy_candidate_map`` (the
ids of legacy candidates merged into an application, read only by ``/api/v1``) with v1 in E2-12.

Private to the hiring module: other modules use ``app.modules.hiring.service`` instead.

Cross-module references are plain UUIDs, with no foreign key and no ORM relationship (ADR 0003):
``applications.person_id`` (talent) and ``applications.resume_id`` (ingestion). No foreign key
crosses a module boundary any more (E0-20 dropped the last one, ``resumes.campaign_id ->
campaigns.id``; ``tests/test_no_cross_module_foreign_keys.py`` checks the whole schema).
``applications.campaign_id`` is a same-module foreign key (``ON DELETE CASCADE``), which the
database applies on a campaign delete; the campaign's resumes are deleted by ingestion in the
same transaction (``app.api.v2``, ``DELETE /campaigns/{id}``).

**Tenancy (EPIC-02).** ``clients``, ``campaigns`` and ``applications`` carry ``agency_id``
(``NOT NULL``): identity's agency, a plain UUID with no foreign key (ADR 0003). Added by the
E2-01 expand migration, backfilled and contracted by E2-02 (``e2b02c7a4d19``). Within hiring the
database keeps the agency consistent with **composite foreign keys** to ``UNIQUE(agency_id,
id)`` targets: a campaign's client is of the campaign's agency (``(agency_id, client_id) ->
clients``), and an application's campaign of the application's (``(agency_id, campaign_id) ->
campaigns``, ``ON DELETE CASCADE``, which replaced the single-column key). Every insert sets the
agency of its session (``app.platform.tenancy``); ``campaigns.client_id``
(``NOT NULL``) is the client the campaign is run for (E2-06: chosen by the request, or the
caller's default client), and ``Campaign.client`` loads it with the campaign.
``campaigns.created_by_user_id`` refers to identity's users (E2-05), also without a foreign key.
"""

import enum
import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKeyConstraint,
    Identity,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.platform.database import Base


class CampaignStatus(str, enum.Enum):
    active = "active"
    closed = "closed"
    archived = "archived"


class ClientStatus(str, enum.Enum):
    active = "active"
    # Archived, never deleted: campaigns refer to their client by id (spec §3.1).
    archived = "archived"


class Client(Base):
    """An agency's customer; every campaign is run for one client (spec §3.1, §3.3).

    Created by the E2-01 expand migration with the default agency's client ("General", which
    every campaign before E2 is run for). A new table, so ``agency_id`` is ``NOT NULL``
    and its unique constraints include it from the start: a client name is unique per agency
    (case-insensitively), and ``(agency_id, id)`` is the target of the composite foreign key
    from ``campaigns`` that E2-02 adds.
    """

    __tablename__ = "clients"
    __table_args__ = (
        UniqueConstraint("agency_id", "id", name="uq_clients_agency_id_id"),
        Index("uq_clients_agency_id_lower_name", "agency_id", text("lower(name)"), unique=True),
        CheckConstraint("status IN ('active', 'archived')", name="ck_clients_status"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    # identity's agency (no foreign key, ADR 0003).
    agency_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, default=ClientStatus.active.value
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


class Campaign(Base):
    __tablename__ = "campaigns"
    __table_args__ = (
        # Target of the composite foreign key from applications.
        UniqueConstraint("agency_id", "id", name="uq_campaigns_agency_id_id"),
        # The client is one of the campaign's agency's clients.
        ForeignKeyConstraint(
            ["agency_id", "client_id"],
            ["clients.agency_id", "clients.id"],
            name="fk_campaigns_agency_id_client_id_clients",
        ),
        # The agency's campaign lists (by status, most recently updated first).
        Index("ix_campaigns_agency_id_status_updated_at", "agency_id", "status", "updated_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    role: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[str | None] = mapped_column(String(5000), nullable=True)
    required_skills: Mapped[list[Any]] = mapped_column(JSONB, default=list)
    status: Mapped[str] = mapped_column(
        String(20), default=CampaignStatus.active.value, nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    # Tenancy: identity's agency (no foreign key) and hiring's client; see the module docstring.
    agency_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    client_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    # The brief's state (E7-02, spec EPIC-07 §5.2): ``reading`` while a version is being read,
    # ``ready``, ``failed``; NULL for a campaign never read (made before E7-02).
    brief_status: Mapped[str | None] = mapped_column(Text, nullable=True)
    # identity's user who created the campaign (no foreign key, ADR 0003); NULL for campaigns
    # created before sign-in existed (E2-05) or by a request without a user (/api/v1 until
    # E2-12, the development fallback owner until E2-11).
    created_by_user_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    # Blind review (E7-08, spec EPIC-07 §4.6): candidates are shown without their identity until
    # a person reveals one. Set at creation from the agency's default unless the creator chose.
    blind_review: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false")
    )

    # The client, loaded with the campaign by an inner join on its primary key (the v2 Campaign
    # shows its name; no query of its own). Read-only: a campaign moves to another client by
    # ``client_id``.
    client: Mapped[Client] = relationship(
        Client,
        primaryjoin="Campaign.client_id == Client.id",
        foreign_keys="Campaign.client_id",
        viewonly=True,
        lazy="joined",
        innerjoin=True,
    )


class CampaignBrief(Base):
    """One version of a campaign's brief (E7-02, spec EPIC-07 §5, §8.1): the ``JobBrief`` read
    from its role, description and required skills (``source_hash``). ``model`` is
    ``fallback`` for a brief built by code (§5.2)."""

    __tablename__ = "campaign_briefs"
    __table_args__ = (
        UniqueConstraint("agency_id", "id", name="uq_campaign_briefs_agency_id_id"),
        UniqueConstraint(
            "agency_id",
            "campaign_id",
            "version",
            name="uq_campaign_briefs_agency_id_campaign_id_version",
        ),
        CheckConstraint("version >= 1", name="ck_campaign_briefs_version"),
        ForeignKeyConstraint(
            ["agency_id", "campaign_id"],
            ["campaigns.agency_id", "campaigns.id"],
            name="fk_campaign_briefs_agency_id_campaign_id_campaigns",
            ondelete="CASCADE",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    agency_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    campaign_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    brief: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    source_hash: Mapped[str] = mapped_column(Text, nullable=False)
    model: Mapped[str] = mapped_column(Text, nullable=False)
    prompt_version: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    input_tokens: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    output_tokens: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class Application(Base):
    """A Person's application to one campaign (ADR 0002, spec §4).

    ``UNIQUE(campaign_id, person_id)``: a re-application to the same campaign updates the row.
    Applications backfilled from legacy candidates (E0-17) reuse the candidate's id. The
    scoring, insight and recruiter columns have the types and nullability the legacy
    ``candidates`` columns had, so the compatibility layer (spec §7) builds the legacy responses
    unchanged.
    """

    __tablename__ = "applications"
    __table_args__ = (
        # Also serves lookups by campaign_id (leading column), so no separate index for it; the
        # cascade from a campaign delete uses it too.
        UniqueConstraint("campaign_id", "person_id", name="uq_applications_campaign_id_person_id"),
        # The target of the assessments' and events' composite foreign keys (E7-03).
        UniqueConstraint("agency_id", "id", name="uq_applications_agency_id_id"),
        # The campaign is of the application's agency.
        ForeignKeyConstraint(
            ["agency_id", "campaign_id"],
            ["campaigns.agency_id", "campaigns.id"],
            ondelete="CASCADE",
            name="fk_applications_agency_id_campaign_id_campaigns",
        ),
        # The current assessment (E7-03): one of the application's own, which point back here,
        # so the key is added after both tables.
        ForeignKeyConstraint(
            ["agency_id", "assessment_id"],
            ["application_assessments.agency_id", "application_assessments.id"],
            name="fk_applications_agency_id_assessment_id_application_assessments",
            use_alter=True,
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    # Same-module key to campaigns, with the agency (see __table_args__).
    campaign_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    # Talent-owned Person (no foreign key, ADR 0003). Indexed for "applications of this person".
    person_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False, index=True)
    # Ingestion-owned resume submitted for this application (no foreign key, ADR 0003). Indexed
    # for resume -> application lookups (dual write, deletes, the spec §6.3 verification).
    resume_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False, index=True)
    # When ``resume_id`` was uploaded: ingestion's ``resumes.uploaded_at``, copied here because
    # hiring may not read that table. It decides whether a later resume replaces the scoring
    # (``service.upsert_application``). Added by the E0-16 expand migration, hence nullable; a
    # row without it counts as older than any resume.
    resume_uploaded_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    # AI insights
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    strengths: Mapped[list[Any]] = mapped_column(JSONB, default=list)
    weaknesses: Mapped[list[Any]] = mapped_column(JSONB, default=list)
    missing_skills: Mapped[list[Any]] = mapped_column(JSONB, default=list)
    recommendation: Mapped[str | None] = mapped_column(Text, nullable=True)
    score: Mapped[float | None] = mapped_column(Float, nullable=True)
    score_breakdown: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    category: Mapped[str | None] = mapped_column(String(30), nullable=True)

    # Recruiter workflow fields
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    pipeline_stage: Mapped[str | None] = mapped_column(String(30), nullable=True)
    # When the application entered its current ``pipeline_stage`` (H1): set by every stage
    # change (``service.update_application_v2``, ``service.bulk_applications``), ``NULL`` while
    # it has no stage. Home's "stuck in a stage" and "offers waiting" read it. Added by the H1
    # migration, which backfilled it from ``updated_at`` for the rows that had a stage.
    stage_changed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # The agent run whose approval created this application in the ``sourced`` stage (E8-05,
    # ``service.create_sourced_application``); NULL for an upload. The agents module's id, with
    # no foreign key (ADR 0003): the run may be purged while the application stays.
    sourced_by_run_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    # The newest assessment (E7-03, spec EPIC-07 §8.2): the score's verdicts and evidence. NULL
    # for a score made before E7-03 (``strengths``… hold it) or none. A composite foreign key
    # ``(agency_id, assessment_id) -> application_assessments``, added by the migration only:
    # the two tables refer to each other.
    assessment_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    # A person's category, next to the AI's ``category`` (spec §9.2). Written from E7-06.
    reviewer_category: Mapped[str | None] = mapped_column(String(30), nullable=True)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    # Tenancy: identity's agency (no foreign key); see the module docstring.
    agency_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)


class ApplicationAssessment(Base):
    """One score of an application (E7-03, spec EPIC-07 §6, §8.1): the verified verdicts on the
    campaign's brief ``brief_id`` and the score computed from them. Append-only (``SELECT``,
    ``INSERT`` for the application role): a rescore is a new row, and the application points to
    the newest (``applications.assessment_id``)."""

    __tablename__ = "application_assessments"
    __table_args__ = (
        UniqueConstraint("agency_id", "id", name="uq_application_assessments_agency_id_id"),
        ForeignKeyConstraint(
            ["agency_id", "application_id"],
            ["applications.agency_id", "applications.id"],
            name="fk_application_assessments_agency_id_application_id_applications",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["agency_id", "brief_id"],
            ["campaign_briefs.agency_id", "campaign_briefs.id"],
            name="fk_application_assessments_agency_id_brief_id_campaign_briefs",
            ondelete="CASCADE",
        ),
        Index(
            "ix_application_assessments_agency_id_application_id",
            "agency_id",
            "application_id",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    agency_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    application_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    # Ingestion's resume (no foreign key, ADR 0003).
    resume_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    brief_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    score: Mapped[float] = mapped_column(Float, nullable=False)
    category: Mapped[str] = mapped_column(String(30), nullable=False)
    must_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    nice_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    years_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    years_of_experience: Mapped[float | None] = mapped_column(Float, nullable=True)
    verdicts: Mapped[list[Any]] = mapped_column(JSONB, nullable=False)
    quotes: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    quotes_dropped: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    model: Mapped[str] = mapped_column(Text, nullable=False)
    prompt_version: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    input_tokens: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    output_tokens: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    # Identity's user who asked for a rescore; NULL for an upload.
    requested_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class ApplicationEvent(Base):
    """A person's action on an application (spec EPIC-07 §8.1, §9.1). Append-only. E7-03 writes
    ``rescore_requested``; E7-06 the rest (stage and category changes, …)."""

    __tablename__ = "application_events"
    __table_args__ = (
        ForeignKeyConstraint(
            ["agency_id", "application_id"],
            ["applications.agency_id", "applications.id"],
            name="fk_application_events_agency_id_application_id_applications",
            ondelete="CASCADE",
        ),
        CheckConstraint(
            "kind IN ('stage_changed', 'category_changed', 'flag_dismissed', "
            "'identity_revealed', 'rescore_requested')",
            name="ck_application_events_kind",
        ),
        Index(
            "ix_application_events_agency_id_application_id",
            "agency_id",
            "application_id",
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    agency_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    application_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    actor_user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    from_value: Mapped[str | None] = mapped_column(Text, nullable=True)
    to_value: Mapped[str | None] = mapped_column(Text, nullable=True)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    detail: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    ai_category: Mapped[str | None] = mapped_column(String(30), nullable=True)
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
