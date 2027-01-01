"""hiring service: the public interface of the hiring module.

Clients, campaigns and applications: the ``/api/v2`` use cases (EPIC-01 spec §6, EPIC-02 §8),
which return the resources of ``schemas_v2``, job description parsing, and what the other modules
need (the upload pipeline's campaign lookups and application upsert, the verification's reads).
Other modules (``ingestion``) and the composition layer (``app.api.v2``) may import this module
and ``schemas_v2``, never ``models`` or ``repository`` (import-linter enforces it).

Business rules live here: the application filters (the ones on the extraction snapshot are
evaluated by ingestion), the field sources of an application and its CSV row, the stats
aggregation and the clients' rules. Job descriptions are parsed by the ``ai`` module. Errors are
raised as :class:`HiringError` subclasses carrying the user-facing ``detail``; the routers map
them to status codes.

An application's fields (EPIC-00 spec §7)
-----------------------------------------
An application is one row per (campaign, Person). Its resource is built from two sources, field
by field:

- the **application** (hiring): ``id``, ``campaign_id``, ``resume_id``, the scoring and
  insights, ``category``, ``notes``, ``pipeline_stage``, ``created_at``, ``updated_at``;
- the **extraction snapshot of the application's current resume** (``resumes.extracted``,
  ingestion): name, contact details, URLs, skills and years of experience. These are
  per-resume facts. The Person's profile is deliberately not used: it follows the person's newest
  resume across *all* campaigns, so it can differ from what this application was scored on.

Deletes remove the application and every resume of its person in its campaign, and the resumes'
stored PDFs. Until E2-12 the ``/api/v1`` candidate endpoints served the same applications in the
pre-E0 "candidate" shape and also resolved the ids of legacy candidates merged by the E0
backfill (``legacy_candidate_map``); both were removed with v1.

Cross-module boundaries (E0-10)
-------------------------------
Hiring never reads or writes another module's tables. Where a use case needs another module,
the data crosses this interface instead:

1. **Resume tallies** (the campaigns' counts, Insights, the stats): the use cases take them as
   an argument or through a :class:`ResumeTallies` port (``ingestion.resume_tallies(db)``);
   ``app.api.v2`` composes the endpoint.
2. **Resume extractions** (E0-19): the application resources, the list's profile filters and
   name sort, the export, and the Insights' top skills read the resumes' extraction snapshots
   through a :class:`ResumeProfiles` port (ingestion's ``resume_profiles(db)``).
3. **Deleting applications** (``DELETE /applications/{id}``, the bulk ``delete``) also deletes
   resumes. :func:`delete_application_v2` and :func:`bulk_applications` delete the applications
   (flush, don't commit) and return what ingestion needs to delete their resumes;
   ``app.api.v2`` has ingestion delete them and commits both in one transaction, then has
   ingestion delete the stored PDFs.
4. **Deleting a campaign** (E0-20): :func:`delete_campaign` deletes the campaign and, by the
   same-module foreign key, its applications (flush, don't commit); ``app.api.v2`` has ingestion
   delete the campaign's resumes in the same transaction and their PDFs after the commit. No
   foreign key links ``resumes`` to ``campaigns`` (ADR 0003).
5. **The upload pipeline** (``app.modules.ingestion``) checks campaigns through
   :func:`campaign_exists` / :func:`get_campaign_source` and writes applications through
   :func:`upsert_application`, each score with its assessment (:class:`NewAssessment`, E7-03):
   the ``ai`` module's verified verdicts (``CheckedAssessment``, public) and the score
   :func:`compute_score` made from them. Rescores go through :func:`record_rescore`. The
   verification command
   (``app.modules.ingestion.verify_people_applications``) reads applications through
   :func:`application_refs`.
6. **A candidate's current role** (``PersonRef.current_role``, H1) is talent's reading of a work
   history (``talent.service.current_role``, a pure function), applied to the application's
   resume snapshot; hiring keeps no second copy of the rule.

Tenancy (EPIC-02)
-----------------
The session is bound to an agency (``app.platform.tenancy``, E2-03): the repository filters
every query to it, and every insert takes its ``agency_id`` from it (:func:`_new_campaign`,
:func:`upsert_application`).

**Clients (E2-06, spec §3.1, §8).** The agency's customers: listed, created, renamed and archived
here (never deleted: campaigns refer to them). Every campaign is run for one client: the one its
create request names, which must be an active client in the caller's scope, else the caller's
default client (:func:`_campaign_client`); an update may move it to another such client.

**Client scoping (E2-06, spec §5.3).** The use cases that list or fetch campaign data take an
``AccessScope``: :func:`check_scope` checks its agency, and the repository keeps every query to
its clients. Lists (campaigns, a campaign's applications, Home, stats, Insights, clients) show
only what the scope covers; a single campaign, application or client outside it is
:class:`NotFoundError` (a 404, as for another agency's), so nothing confirms that it exists. The
talent pool stays agency-wide (``talent``), but a Person's applications to campaigns outside the
scope are left out (:func:`person_applications`, :func:`people_activity`). A request's
``client_id`` filter narrows the scope (``AccessScope.restricted_to``), never widens it.

Rows written before E2-01 get their agency from the tenancy backfill
(``app.modules.ingestion.backfill_tenancy``, E2-02) through :func:`fill_tenancy_batch`; it and
the verification's reads (:func:`application_refs`, :func:`campaign_tenancy`,
:func:`client_agencies`, :func:`agency_census`) read **every agency** on purpose (operator
commands: unbound sessions as the owner role, ``app.platform.maintenance``).
"""

import csv
import dataclasses
import hashlib
import io
import json
import re
import uuid
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Any, Final, Protocol

import structlog
from sqlalchemy import ColumnElement, any_, false, func, or_
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from app.modules.ai import service as ai_service
from app.modules.ai.schemas import MAX_MUST_HAVES, CheckedAssessment, JobBrief, Requirement
from app.modules.hiring import repository
from app.modules.hiring import schemas_v2 as v2
from app.modules.hiring.models import (
    Application,
    ApplicationAssessment,
    Campaign,
    CampaignBrief,
    Client,
    ClientStatus,
)
from app.modules.hiring.scoring import ComputedScore
from app.modules.hiring.scoring import compute_score as compute_score
from app.modules.talent import service as talent_service
from app.platform.celery_app import AGENCY_ID_ARG, BRIEF_TASK, RESCORE_TASK, celery_app
from app.platform.sql import LIKE_ESCAPE, escape_like, uuid_array
from app.platform.tenancy import AccessScope, AnySession, agency_id_of, require_scope

logger = structlog.get_logger()

PROCESSING_STATUSES = ("pending", "extracting", "processing")
TERMINAL_FAILED_STATUSES = ("failed", "quota_exceeded")


# ── Errors ────────────────────────────────────────────────────
class HiringError(Exception):
    """A hiring operation failed; ``detail`` is the message returned to the client."""

    def __init__(self, detail: str) -> None:
        super().__init__(detail)
        self.detail = detail


class NotFoundError(HiringError):
    """The campaign, application or client does not exist, or is outside the caller's scope (the
    same answer, spec §5.3)."""


class InvalidInputError(HiringError):
    """The request is invalid in a way its schema cannot check (e.g. clients that cannot be
    granted)."""


class InvalidFieldError(InvalidInputError):
    """A request body field the service rejects (``field``): a 422 naming it."""

    def __init__(self, field: str, detail: str) -> None:
        super().__init__(detail)
        self.field = field


class ConflictError(HiringError):
    """The change conflicts with existing data (a client name taken in the agency)."""


class JDParseError(HiringError):
    """The job description could not be parsed (AI provider not configured, or the call or its
    answer failed)."""


# ── Tenancy ───────────────────────────────────────────────────
def check_scope(db: AsyncSession, scope: AccessScope) -> None:
    """``scope`` must be of the session's agency (``TenantMismatch`` otherwise). The use case
    then keeps to the scope's clients (spec §5.3)."""
    require_scope(db, scope)


async def campaign_ids_in_scope(db: AsyncSession, scope: AccessScope) -> list[uuid.UUID] | None:
    """The campaigns ``scope`` covers, for another module's lists of campaign-owned rows
    (ingestion's resumes): ``None`` when it covers every client (no filter needed, no query),
    else their ids (one query)."""
    check_scope(db, scope)
    if scope.all_clients:
        return None
    return await repository.campaign_ids_in(db, scope)


# ── Clients ───────────────────────────────────────────────────
def client_resource(client: Client) -> v2.Client:
    return v2.Client(
        id=client.id,
        name=client.name,
        status=v2.ClientStatus(client.status),
        created_at=client.created_at,
        updated_at=client.updated_at,
    )


@dataclass(frozen=True)
class ClientQuery:
    """The client list filters: any of ``statuses``; ``q`` contained in the name."""

    statuses: Sequence[str] = ()
    q: str | None = None


async def list_clients(
    db: AsyncSession, scope: AccessScope, query: ClientQuery, offset: int, limit: int
) -> tuple[list[v2.Client], int]:
    """A page of the clients in ``scope``, by name, and how many match: two queries."""
    check_scope(db, scope)
    clients, total = await repository.find_clients(
        db, scope, query.statuses, query.q, offset=offset, limit=limit
    )
    return [client_resource(c) for c in clients], total


async def _require_client(db: AsyncSession, scope: AccessScope, client_id: uuid.UUID) -> Client:
    client = await repository.get_client(db, scope, client_id)
    if client is None:
        raise NotFoundError("Client not found")
    return client


async def get_client(db: AsyncSession, scope: AccessScope, client_id: uuid.UUID) -> v2.Client:
    """The client (404 outside the agency or the scope)."""
    check_scope(db, scope)
    return client_resource(await _require_client(db, scope, client_id))


DUPLICATE_CLIENT = "A client with this name already exists"


async def create_client(
    db: AsyncSession, scope: AccessScope, payload: v2.ClientCreate
) -> v2.Client:
    """A new active client of the agency. A name the agency already uses (ignoring case, any
    status) is a :class:`ConflictError`. Flushes, does not commit: the caller records the
    audit event in the same transaction and commits."""
    check_scope(db, scope)
    if await repository.client_named(db, payload.name) is not None:
        raise ConflictError(DUPLICATE_CLIENT)
    client = Client(
        id=uuid.uuid4(),
        agency_id=agency_id_of(db),
        name=payload.name,
        status=ClientStatus.active.value,
    )
    try:
        await repository.flush_client(db, client)
    except repository.DuplicateClientName:
        raise ConflictError(DUPLICATE_CLIENT) from None
    logger.info("client_created", client_id=str(client.id))
    return client_resource(client)


@dataclass(frozen=True)
class ClientChange:
    """An updated client and what changed: ``field -> (old, new)`` (empty: nothing did)."""

    client: v2.Client
    changes: Mapping[str, tuple[str, str]]


async def update_client(
    db: AsyncSession, scope: AccessScope, client_id: uuid.UUID, payload: v2.ClientUpdate
) -> ClientChange:
    """Rename, archive or restore the client (only the fields sent; 404 outside the agency or
    the scope; a name taken by another client is a :class:`ConflictError`). Archiving keeps its
    campaigns as they are. Flushes, does not commit: the caller records the audit event and
    commits."""
    check_scope(db, scope)
    client = await _require_client(db, scope, client_id)
    sent = payload.model_dump(exclude_unset=True, mode="json")
    changes = {
        name: (getattr(client, name), value)
        for name, value in sent.items()
        if getattr(client, name) != value
    }
    if "name" in changes and await repository.client_named(
        db, changes["name"][1], other_than=client.id
    ):
        raise ConflictError(DUPLICATE_CLIENT)
    for name, (_, value) in changes.items():
        setattr(client, name, value)
    if changes:
        try:
            await repository.flush_client(db, client)
        except repository.DuplicateClientName:
            raise ConflictError(DUPLICATE_CLIENT) from None
        logger.info("client_updated", client_id=str(client.id), fields=sorted(changes))
    return ClientChange(client_resource(client), changes)


GENERAL_CLIENT = "General"


async def ensure_first_client(db: AsyncSession) -> bool:
    """Give the session's agency a client named "General" if it has no client at all (spec §15
    Q7's name for migrated data; the E2-06 migration did the same for every agency then).
    Returns whether it created one. Flushes; the caller commits. For the development seed."""
    if await repository.count_clients(db):
        return False
    await repository.flush_client(
        db,
        Client(id=uuid.uuid4(), agency_id=agency_id_of(db), name=GENERAL_CLIENT, status="active"),
    )
    return True


# ── Clients of team members and invitations (E2-07) ──────────
async def client_refs(
    db: AsyncSession, scope: AccessScope, client_ids: Collection[uuid.UUID]
) -> dict[uuid.UUID, v2.ClientRef]:
    """The clients in ``scope`` with these ids, archived ones included (a member keeps access to
    an archived client's campaigns), by id: the names of a member's or an invitation's clients.
    Ids of no such client are left out."""
    check_scope(db, scope)
    rows = await repository.clients_by_ids(db, scope, sorted(set(client_ids)))
    return {client.id: v2.ClientRef.model_validate(client) for client in rows}


async def check_grantable_clients(
    db: AsyncSession, scope: AccessScope, client_ids: Collection[uuid.UUID]
) -> None:
    """Every id must be an **active** client in ``scope`` (the granting user's own: nobody
    grants access to a client they cannot see), else :class:`InvalidInputError` (the same
    message whether a client is archived, outside the scope, another agency's or unknown)."""
    check_scope(db, scope)
    wanted = set(client_ids)
    rows = await repository.clients_by_ids(db, scope, sorted(wanted))
    active = {client.id for client in rows if client.status == ClientStatus.active.value}
    if wanted - active:
        raise InvalidInputError("Choose clients of this agency that are not archived")


# ── Campaigns ─────────────────────────────────────────────────
def _new_campaign(
    db: AsyncSession,
    fields: Mapping[str, Any],
    client_id: uuid.UUID,
    created_by: uuid.UUID | None = None,
) -> Campaign:
    """A campaign to insert, in the session's agency, run for ``client_id``."""
    return Campaign(
        **fields, agency_id=agency_id_of(db), client_id=client_id, created_by_user_id=created_by
    )


async def _require_campaign(
    db: AsyncSession, scope: AccessScope, campaign_id: uuid.UUID
) -> Campaign:
    campaign = await repository.get_campaign(db, scope, campaign_id)
    if not campaign:
        raise NotFoundError("Campaign not found")
    return campaign


async def delete_campaign(db: AsyncSession, scope: AccessScope, campaign_id: uuid.UUID) -> None:
    """Delete the campaign and its applications (``applications.campaign_id ON DELETE
    CASCADE``).

    Flushes but does not commit: the caller (``app.api.v2``) has ingestion delete the campaign's
    resumes in the same transaction and commits. Raises :class:`NotFoundError` for an unknown
    campaign or one outside the scope.
    """
    check_scope(db, scope)
    campaign = await _require_campaign(db, scope, campaign_id)
    await repository.delete_campaign(db, campaign)
    logger.info("campaign_deleted", id=str(campaign_id))


# ── The filters on the extraction snapshot ────────────────────
@dataclass(frozen=True)
class ProfileFilters:
    """The list filters that read a resume's extraction snapshot (``resumes.extracted``), which
    ingestion evaluates (B2): ``search`` is contained in the name or the email, ``skill`` in any
    one skill, both case-insensitively and with LIKE wildcards taken literally;
    ``min_experience`` is inclusive and never matches an unknown experience; ``flagged`` keeps
    resumes whose integrity check raised a flag (E7-05)."""

    search: str | None = None
    skill: str | None = None
    min_experience: float | None = None
    flagged: bool = False

    @property
    def active(self) -> bool:
        return (
            bool(self.search) or bool(self.skill) or self.min_experience is not None or self.flagged
        )


# ── Resume extractions (ingestion's data, E0-19) ──────────────
@dataclass(frozen=True)
class ResumeOwner:
    """The campaign a resume was uploaded to and the Person it resolved to (``None`` until it
    is resolved)."""

    campaign_id: uuid.UUID
    person_id: uuid.UUID | None


class ResumeProfiles(Protocol):
    """What the application use cases need from ingestion's ``resumes`` (``app.api.v2`` passes
    ``ingestion.service.resume_profiles(db)``). Unknown resume ids are left out of every answer."""

    async def extractions(
        self, resume_ids: Sequence[uuid.UUID]
    ) -> Mapping[uuid.UUID, Mapping[str, Any] | None]:
        """``resumes.extracted`` of each resume (``None``: not extracted)."""
        ...

    async def matching(
        self, resume_ids: Sequence[uuid.UUID], filters: ProfileFilters
    ) -> Collection[uuid.UUID]:
        """The resumes among ``resume_ids`` whose extraction matches ``filters``."""
        ...

    async def skill_lists(self, resume_ids: Sequence[uuid.UUID]) -> Mapping[uuid.UUID, Any]:
        """The extracted ``skills`` of each resume."""
        ...

    async def names(self, resume_ids: Sequence[uuid.UUID]) -> Mapping[uuid.UUID, str | None]:
        """The extracted ``name`` of each resume (the v2 list's ``sort=name``)."""
        ...

    async def flagged(self) -> Collection[uuid.UUID]:
        """Every resume of the agency whose integrity check raised a flag (Home, E7-05):
        few, since a flag is an exception."""
        ...


# ── An application's fields from its resume's extraction (EPIC-00 spec §7) ──
# From the extraction snapshot of the application's current resume (the pre-E0-19 pipeline
# copied the same ``ExtractionResult`` onto the legacy candidate). A missing snapshot reads as no
# values and empty lists.
_SNAPSHOT_VALUES = ("name", "email", "phone", "github_url", "linkedin_url")
_SNAPSHOT_LISTS = ("skills", "education", "work_experience", "certifications", "projects")


def _profile(extracted: Mapping[str, Any] | None) -> dict[str, Any]:
    snapshot = extracted or {}
    profile: dict[str, Any] = {name: snapshot.get(name) for name in _SNAPSHOT_VALUES}
    for name in _SNAPSHOT_LISTS:
        value = snapshot.get(name)
        profile[name] = value if value is not None else []
    years = snapshot.get("years_of_experience")
    # A float in the resources; JSON may hold it as an integer.
    profile["years_of_experience"] = float(years) if years is not None else None
    return profile


async def _snapshots(
    profiles: ResumeProfiles, applications: Sequence[Application]
) -> Mapping[uuid.UUID, Mapping[str, Any] | None]:
    """The extraction of every application's current resume, in one lookup (no N+1)."""
    if not applications:
        return {}
    return await profiles.extractions([a.resume_id for a in applications])


# ── The CSV export ────────────────────────────────────────────
# The columns of the pre-E1 export, which v2's keeps (EPIC-01 spec §6).
CSV_FIELDS = [
    "Name",
    "Email",
    "Phone",
    "Score",
    "Category",
    "Pipeline Stage",
    "Years Experience",
    "Skills",
    "Missing Skills",
    "Strengths",
    "Recommendation",
    "LinkedIn URL",
    "GitHub URL",
]


def _join(values: Sequence[Any] | None) -> str:
    return " | ".join(str(v) for v in (values or []))


def render_applications_csv(
    rows: Iterable[tuple[Application, Mapping[str, Any] | None]],
    hidden: Collection[uuid.UUID] = frozenset(),
) -> str:
    """Each ``(application, its current resume's extraction)`` as one CSV line. The ``hidden``
    ones (blind review, E7-08) have their label for a name and no email, phone or links."""
    output = io.StringIO()
    writer = csv.DictWriter(output, fieldnames=CSV_FIELDS)
    writer.writeheader()
    for application, extracted in rows:
        profile = _profile(extracted)
        if application.id in hidden:
            profile = {**profile, "name": blind_label(application.id)} | dict.fromkeys(
                ("email", "phone", "linkedin_url", "github_url")
            )
        years = profile["years_of_experience"]
        writer.writerow(
            {
                "Name": profile["name"] or "",
                "Email": profile["email"] or "",
                "Phone": profile["phone"] or "",
                "Score": f"{application.score:.0f}" if application.score is not None else "",
                "Category": effective_category(application) or "",
                "Pipeline Stage": application.pipeline_stage or "",
                "Years Experience": f"{years:.1f}" if years is not None else "",
                "Skills": _join(profile["skills"]),
                "Missing Skills": _join(application.missing_skills),
                "Strengths": _join(application.strengths),
                "Recommendation": application.recommendation or "",
                "LinkedIn URL": profile["linkedin_url"] or "",
                "GitHub URL": profile["github_url"] or "",
            }
        )
    return output.getvalue()


@dataclass(frozen=True)
class DeletedApplication:
    """A deleted application: ingestion deletes its resume and every other resume of its Person
    in its campaign (``ingestion.service.delete_application_resumes``)."""

    id: uuid.UUID
    campaign_id: uuid.UUID
    person_id: uuid.UUID
    resume_id: uuid.UUID


async def _delete_applications(
    db: AsyncSession, applications: Sequence[Application]
) -> list[DeletedApplication]:
    deleted = [
        DeletedApplication(
            id=a.id, campaign_id=a.campaign_id, person_id=a.person_id, resume_id=a.resume_id
        )
        for a in applications
    ]
    for application in applications:
        await repository.delete_application(db, application)
    await repository.flush(db)
    return deleted


# ══ /api/v2 resources (E1-02, EPIC-01 spec §6) ════════════════
# The v2 use cases return the resources of ``schemas_v2``. They fixed the bugs the pre-E1 API
# recorded: unknown campaigns are a 404 (B7), the export applies every list filter (B8),
# ``avg_score`` is the mean over the scored applications (B9), and invalid values are rejected by
# the request schema (422) before they get here (B5, B10).
STRONG_MATCH = v2.ApplicationCategory.strong_match.value
REJECTED_STAGE = v2.PipelineStage.rejected_manual.value
TOP_SKILLS = 10


@dataclass(frozen=True)
class ResumeTally:
    """What ingestion reports about the resumes of a campaign (or of all campaigns): counts by
    status, how many were uploaded in the last 24 hours, and the latest change to any of them."""

    by_status: Mapping[str, int] = dataclasses.field(default_factory=dict)
    uploaded_last_24h: int = 0
    last_updated_at: datetime | None = None


class ResumeTallies(Protocol):
    """The resume tallies of several campaigns (``app.api.v2`` passes
    ``ingestion.service.resume_tallies(db)``)."""

    async def by_campaign(
        self, campaign_ids: Sequence[uuid.UUID]
    ) -> Mapping[uuid.UUID, ResumeTally]:
        """One tally per campaign that has resumes (one query); others are left out."""
        ...


def _status(value: str) -> v2.CampaignStatus:
    return v2.CampaignStatus(value)


def _category(value: str | None) -> v2.ApplicationCategory | None:
    return v2.ApplicationCategory(value) if value is not None else None


def _stage(value: str | None) -> v2.PipelineStage | None:
    return v2.PipelineStage(value) if value is not None else None


def _campaign_ref(campaign: Campaign) -> v2.CampaignRef:
    return v2.CampaignRef(id=campaign.id, title=campaign.title, status=_status(campaign.status))


def resume_counts(tally: ResumeTally) -> v2.ResumeCounts:
    by_status = tally.by_status
    return v2.ResumeCounts(
        total=sum(by_status.values()),
        pending=by_status.get("pending", 0),
        extracting=by_status.get("extracting", 0),
        processing=by_status.get("processing", 0),
        done=by_status.get("done", 0),
        failed=by_status.get("failed", 0),
        quota_exceeded=by_status.get("quota_exceeded", 0),
    )


@dataclass(frozen=True)
class ApplicationTally:
    """A campaign's applications: by stage (``None``: no stage yet), how many are strong
    matches, and the latest change to any of them."""

    by_stage: Mapping[str | None, int] = dataclasses.field(default_factory=dict)
    strong_matches: int = 0
    last_updated_at: datetime | None = None

    @property
    def count(self) -> int:
        return sum(self.by_stage.values())


def _application_tallies(
    rows: Iterable[repository.ApplicationTallyRow],
) -> dict[uuid.UUID, ApplicationTally]:
    """One tally per campaign from the per-(campaign, stage) rows."""
    stages: dict[uuid.UUID, dict[str | None, int]] = {}
    strong: dict[uuid.UUID, int] = {}
    latest: dict[uuid.UUID, datetime] = {}
    for cid, stage, count, n_strong, updated in rows:
        stages.setdefault(cid, {})[stage] = count
        strong[cid] = strong.get(cid, 0) + n_strong
        if updated is not None and (cid not in latest or updated > latest[cid]):
            latest[cid] = updated
    return {
        cid: ApplicationTally(by_stage, strong.get(cid, 0), latest.get(cid))
        for cid, by_stage in stages.items()
    }


def stage_counts(stages: Mapping[str | None, int]) -> v2.StageCounts:
    """Applications by stage (``None``: unreviewed; unknown stages are left out)."""
    return v2.StageCounts(
        unreviewed=stages.get(None, 0),
        sourced=stages.get("sourced", 0),
        screened=stages.get("screened", 0),
        phone_call=stages.get("phone_call", 0),
        technical=stages.get("technical", 0),
        offer=stages.get("offer", 0),
        hired=stages.get("hired", 0),
        rejected_manual=stages.get("rejected_manual", 0),
    )


def campaign_resource(
    campaign: Campaign,
    applications: ApplicationTally | None,
    resumes: ResumeTally,
) -> v2.Campaign:
    """The v2 ``Campaign``, given its applications' tally and its resume tally. The last
    activity is the latest change to the campaign, any of its applications or any of its
    resumes."""
    tally = applications or ApplicationTally()
    count, strong, latest_application = tally.count, tally.strong_matches, tally.last_updated_at
    by_status = resumes.by_status
    changes = [campaign.updated_at, latest_application, resumes.last_updated_at]
    return v2.Campaign(
        id=campaign.id,
        title=campaign.title,
        role=campaign.role,
        description=campaign.description,
        required_skills=campaign.required_skills or [],
        status=_status(campaign.status),
        client=v2.ClientRef(id=campaign.client.id, name=campaign.client.name),
        blind_review=campaign.blind_review,
        created_at=campaign.created_at,
        updated_at=campaign.updated_at,
        last_activity_at=max(t for t in changes if t is not None),
        counts=v2.CampaignCounts(
            resumes=sum(by_status.values()),
            in_progress=sum(by_status.get(s, 0) for s in PROCESSING_STATUSES),
            failed=sum(by_status.get(s, 0) for s in TERMINAL_FAILED_STATUSES),
            new_resumes_24h=resumes.uploaded_last_24h,
            applications=count,
            strong_matches=strong,
            by_stage=stage_counts(tally.by_stage),
        ),
    )


async def _campaign_resources(
    db: AsyncSession, campaigns: Sequence[Campaign], tallies: ResumeTallies
) -> list[v2.Campaign]:
    """Every campaign's resource, with two grouped queries whatever their number (no N+1)."""
    ids = [c.id for c in campaigns]
    if not ids:
        return []
    applications = _application_tallies(await repository.application_tallies(db, ids, STRONG_MATCH))
    resumes = await tallies.by_campaign(ids)
    return [
        campaign_resource(c, applications.get(c.id), resumes.get(c.id, ResumeTally()))
        for c in campaigns
    ]


# ── v2: campaigns ─────────────────────────────────────────────
@dataclass(frozen=True)
class CampaignQuery:
    """The campaign list filters: any of ``statuses``; ``q`` contained in the title or the role
    (case-insensitive, wildcards literal)."""

    statuses: Sequence[str] = ()
    q: str | None = None


def _campaign_clauses(query: CampaignQuery) -> list[ColumnElement[bool]]:
    clauses: list[ColumnElement[bool]] = []
    if query.statuses:
        clauses.append(Campaign.status.in_(list(query.statuses)))
    if query.q:
        pattern = f"%{escape_like(query.q)}%"
        clauses.append(
            or_(
                Campaign.title.ilike(pattern, escape=LIKE_ESCAPE),
                Campaign.role.ilike(pattern, escape=LIKE_ESCAPE),
            )
        )
    return clauses


async def list_campaigns_page(
    db: AsyncSession,
    scope: AccessScope,
    query: CampaignQuery,
    offset: int,
    limit: int,
    tallies: ResumeTallies,
) -> tuple[list[v2.Campaign], int]:
    """A page of the campaigns in ``scope``, newest first, and how many match: four queries."""
    check_scope(db, scope)
    campaigns, total = await repository.find_campaigns(
        db, scope, _campaign_clauses(query), offset=offset, limit=limit
    )
    return await _campaign_resources(db, campaigns, tallies), total


NO_DEFAULT_CLIENT = "Choose a client: there is no active client you can use"


async def _campaign_client(
    db: AsyncSession, scope: AccessScope, client_id: uuid.UUID | None
) -> Client:
    """The client a campaign may be run for: ``client_id``, which must be an active client in
    ``scope``; ``None`` is the caller's default client, the oldest active client in ``scope``.
    Anything else is an :class:`InvalidFieldError` on ``client_id`` (a client outside the scope
    reads like an unknown one)."""
    if client_id is None:
        default = await repository.default_client(db, scope)
        if default is None:
            raise InvalidFieldError("client_id", NO_DEFAULT_CLIENT)
        return default
    client = await repository.get_client(db, scope, client_id)
    if client is None:
        raise InvalidFieldError("client_id", "Unknown client")
    if client.status != ClientStatus.active.value:
        raise InvalidFieldError("client_id", "This client is archived")
    return client


BRIEF_SOURCE_FIELDS: Final = frozenset({"role", "description", "required_skills"})


async def create_campaign_v2(
    db: AsyncSession,
    scope: AccessScope,
    payload: v2.CampaignCreate,
    created_by: uuid.UUID | None = None,
    *,
    blind_by_default: bool = False,
) -> v2.Campaign:
    """Create a campaign for the client the payload names (or the caller's default client,
    :func:`_campaign_client`), recording who created it. It is blind as the payload says, else
    as the agency's default (``blind_by_default``, E7-08). A new campaign has no resumes or
    applications yet, so its counts are zero without asking ingestion."""
    check_scope(db, scope)
    client = await _campaign_client(db, scope, payload.client_id)
    fields = payload.model_dump(mode="json", exclude={"client_id"})
    if fields["blind_review"] is None:
        fields["blind_review"] = blind_by_default
    campaign = _new_campaign(db, fields, client.id, created_by)
    campaign.brief_status = BRIEF_READING  # read from the start (E7-02)
    campaign = await repository.add_campaign(db, campaign)
    enqueue_brief(campaign.agency_id, campaign.id)
    logger.info("campaign_created", id=str(campaign.id), title=campaign.title)
    return campaign_resource(campaign, None, ResumeTally())


async def get_campaign_v2(
    db: AsyncSession, scope: AccessScope, campaign_id: uuid.UUID, tallies: ResumeTallies
) -> v2.Campaign:
    check_scope(db, scope)
    campaign = await _require_campaign(db, scope, campaign_id)
    (resource,) = await _campaign_resources(db, [campaign], tallies)
    return resource


async def update_campaign_v2(
    db: AsyncSession,
    scope: AccessScope,
    campaign_id: uuid.UUID,
    payload: v2.CampaignUpdate,
    tallies: ResumeTallies,
) -> v2.Campaign:
    """Apply the fields the client sent (unset fields are left alone). A new ``client_id`` must
    be an active client in ``scope``, like the campaign itself (spec §8.3)."""
    check_scope(db, scope)
    campaign = await _require_campaign(db, scope, campaign_id)
    changes = payload.model_dump(exclude_unset=True, mode="json")
    if "client_id" in changes:
        moved_to = uuid.UUID(changes["client_id"])
        if moved_to == campaign.client_id:
            del changes["client_id"]
        else:
            changes["client_id"] = (await _campaign_client(db, scope, moved_to)).id
    for name, value in changes.items():
        setattr(campaign, name, value)
    # A new role, description or skills makes a new brief version (E7-02).
    read = bool(changes.keys() & BRIEF_SOURCE_FIELDS) and await _read_brief_if_needed(
        db, campaign, retry=False
    )
    await repository.commit_and_refresh(db, campaign)
    if read:
        enqueue_brief(campaign.agency_id, campaign.id)
    logger.info("campaign_updated", id=str(campaign_id), fields=sorted(changes))
    (resource,) = await _campaign_resources(db, [campaign], tallies)
    return resource


async def campaign_insights(
    db: AsyncSession,
    scope: AccessScope,
    campaign_id: uuid.UUID,
    resumes: ResumeTally,
    profiles: ResumeProfiles,
) -> v2.CampaignStats:
    """The Insights numbers of one campaign (404 for an unknown one): resume counts by status,
    application counts by category and stage, the mean score, a score histogram and the top
    skills (from each application's current resume, oldest application first so equal counts
    keep a stable order), flagged when the campaign requires them. Six queries."""
    check_scope(db, scope)
    campaign = await _require_campaign(db, scope, campaign_id)
    category_rows = await repository.category_score_rows(db, scope, campaign_id)
    stages = await repository.stage_counts(db, scope, campaign_id)
    buckets = await repository.score_buckets(db, campaign_id)
    resume_ids = await repository.campaign_resume_ids(db, campaign_id)
    skills = await profiles.skill_lists(resume_ids) if resume_ids else {}
    return v2.CampaignStats(
        resumes=resume_counts(resumes),
        applications=application_counts(category_rows, stages),
        avg_score=mean_score(category_rows),
        score_histogram=[
            v2.ScoreBucket(min=i * 10, max=(i + 1) * 10, count=buckets.get(i, 0)) for i in range(10)
        ],
        top_skills=top_skills(
            (skills.get(rid) for rid in resume_ids), campaign.required_skills or []
        ),
    )


def application_counts(
    category_rows: Iterable[tuple[str | None, int, int, float | None]],
    stages: Mapping[str | None, int],
) -> v2.ApplicationCounts:
    """Application counts by category and by stage (unknown values count in the total only)."""
    rows = list(category_rows)
    by_category = {category: count for category, count, _, _ in rows}
    return v2.ApplicationCounts(
        total=sum(count for _, count, _, _ in rows),
        by_category=v2.CategoryCounts(
            strong_match=by_category.get("strong_match", 0),
            moderate_match=by_category.get("moderate_match", 0),
            weak_match=by_category.get("weak_match", 0),
            low_match=by_category.get("low_match", 0),
        ),
        by_stage=stage_counts(stages),
    )


def mean_score(category_rows: Iterable[tuple[str | None, int, int, float | None]]) -> float | None:
    """The mean over every scored application, to 2 decimals (the pre-E1 ``avg_score`` was a mean
    of per-category means that also dropped a 0 mean: B9)."""
    scored = 0
    total = 0.0
    for _, _, n_scored, score_sum in category_rows:
        scored += n_scored
        total += score_sum or 0.0
    return round(total / scored, 2) if scored else None


def top_skills(
    skill_lists: Iterable[list[str] | None], required: Sequence[str]
) -> list[v2.SkillCount]:
    """The :data:`TOP_SKILLS` most frequent skills, each flagged when it is one of ``required``
    (compared case-insensitively). On equal counts a required skill comes first, then first-seen
    order: so a required skill is not cut off by an optional one exactly as common (walkthrough
    2026-12-28, B6)."""
    counts: dict[str, int] = {}
    for skills in skill_lists:
        for skill in skills or []:
            counts[skill] = counts.get(skill, 0) + 1
    wanted = {skill.casefold() for skill in required}

    def rank(item: tuple[str, int]) -> tuple[int, bool]:
        skill, count = item
        return -count, skill.casefold() not in wanted

    ranked = sorted(counts.items(), key=rank)[:TOP_SKILLS]
    return [
        v2.SkillCount(skill=skill, count=count, required=skill.casefold() in wanted)
        for skill, count in ranked
    ]


async def workspace_stats(
    db: AsyncSession, scope: AccessScope, resumes: ResumeTally
) -> v2.WorkspaceStats:
    """Counts across every campaign in ``scope``, given their resumes' tally (from ingestion):
    three queries."""
    check_scope(db, scope)
    campaign_counts = await repository.campaign_status_counts(db, scope)
    category_rows = await repository.category_score_rows(db, scope)
    stages = await repository.stage_counts(db, scope)
    return v2.WorkspaceStats(
        campaigns=v2.CampaignStatusCounts(
            total=sum(campaign_counts.values()),
            active=campaign_counts.get("active", 0),
            closed=campaign_counts.get("closed", 0),
            archived=campaign_counts.get("archived", 0),
        ),
        resumes=resume_counts(resumes),
        applications=application_counts(category_rows, stages),
    )


async def parse_job_description_v2(payload: v2.JobDescription) -> v2.ParsedJobDescription:
    """Extract role title, seniority and skills from a job description with the AI service."""
    try:
        result = await ai_service.get_ai_service().parse_job_description(payload.job_description)
        return v2.ParsedJobDescription(
            role_title=result.role_title, seniority=result.seniority, skills=result.skills
        )
    except ai_service.AIConfigurationError as e:
        raise JDParseError(str(e)) from e
    except Exception as e:
        logger.error("jd_parse_failed", error=str(e))
        raise JDParseError("Failed to parse job description") from e


# ── v2: applications ──────────────────────────────────────────
@dataclass(frozen=True)
class ApplicationQuery:
    """The application list (and export) filters of one campaign. Empty means "don't filter";
    ``categories`` / ``stages`` match any of their values; ``q``, ``skill`` and
    ``min_experience`` read the extraction snapshot (:class:`ProfileFilters`); ``ids`` restricts
    to these applications (the export of a selection). ``second_look`` (E7-05, spec EPIC-07
    §4.3): undecided weak and low matches missing exactly one must-have or with one without
    evidence. ``flagged`` (§7.3): the resume has an integrity flag nobody has dismissed."""

    campaign_id: uuid.UUID
    q: str | None = None
    categories: Sequence[str] = ()
    stages: Sequence[str] = ()
    min_score: float | None = None
    max_score: float | None = None
    skill: str | None = None
    min_experience: float | None = None
    ids: Sequence[uuid.UUID] = ()
    second_look: bool = False
    flagged: bool = False
    sort: v2.ApplicationSort = v2.ApplicationSort.score_desc
    blind: bool = False
    """The campaign is blind (E7-08): ``q`` searches the labels ("Candidate 4F2A", or 4F2A)
    instead of names and emails, and ``sort=name`` sorts by label, so neither reveals anyone."""

    def profile(self) -> ProfileFilters:
        return ProfileFilters(
            search=None if self.blind else (self.q or None),
            skill=self.skill or None,
            min_experience=self.min_experience,
            flagged=self.flagged,
        )


# Scores sort unscored last in both directions; every order ends with the id, so pages are
# stable. ``name`` is not here: the name is in ingestion's snapshot (see _application_page).
_V2_ORDERS: dict[v2.ApplicationSort, tuple[ColumnElement[Any], ...]] = {
    v2.ApplicationSort.score_desc: (Application.score.desc().nullslast(), Application.id.asc()),
    v2.ApplicationSort.score: (Application.score.asc().nullslast(), Application.id.asc()),
    v2.ApplicationSort.updated_at_desc: (Application.updated_at.desc(), Application.id.asc()),
    v2.ApplicationSort.updated_at: (Application.updated_at.asc(), Application.id.asc()),
}


def _application_clauses(query: ApplicationQuery) -> list[ColumnElement[bool]]:
    clauses: list[ColumnElement[bool]] = [Application.campaign_id == query.campaign_id]
    if query.blind and query.q:
        prefix = label_search(query.q)
        if prefix is None:
            clauses.append(false())
        elif prefix:
            clauses.append(repository.label_prefix(prefix))
    if query.categories:
        clauses.append(repository.effective_category().in_(list(query.categories)))
    if query.stages:
        clauses.append(Application.pipeline_stage.in_(list(query.stages)))
    if query.min_score is not None:
        clauses.append(Application.score >= query.min_score)
    if query.max_score is not None:
        clauses.append(Application.score <= query.max_score)
    if query.ids:
        clauses.append(Application.id == any_(uuid_array(query.ids)))
    if query.second_look:
        clauses.append(repository.second_look())
    if query.flagged:
        # The flag itself is ingestion's (ProfileFilters.flagged); dismissals are hiring's.
        clauses.append(repository.without_event(EVENT_FLAG_DISMISSED))
    return clauses


def _name_order(name: str | None, application_id: uuid.UUID) -> tuple[bool, str, uuid.UUID]:
    """Name ascending (case-insensitive), unnamed last, then the id."""
    return (name is None, (name or "").casefold(), application_id)


async def _application_page(
    db: AsyncSession,
    query: ApplicationQuery,
    profiles: ResumeProfiles,
    *,
    offset: int | None,
    limit: int | None,
) -> tuple[Sequence[Application], int]:
    """The applications matching ``query`` in its order (one page, or all without
    ``offset``/``limit``) and how many match in all.

    Without profile filters and with an order on hiring's columns: a count and the page (2
    queries). Otherwise the matching ``(id, resume_id)`` pairs are read first; ingestion keeps
    those whose snapshot matches the profile filters, and for ``sort=name`` gives the resumes'
    names, by which the pairs are sorted here; then the page is read (at most 4 queries, however
    many rows).
    """
    clauses = _application_clauses(query)
    profile_filters = query.profile()
    by_name = query.sort is v2.ApplicationSort.name and not query.blind
    if not profile_filters.active and not by_name:
        total = await repository.count_where(db, clauses)
        if not total:
            return [], 0
        order = _V2_ORDERS.get(query.sort, BY_LABEL)
        page = await repository.page_of_applications(db, clauses, order, offset=offset, limit=limit)
        return page, total

    pairs = await repository.application_resume_pairs(db, clauses)
    if profile_filters.active and pairs:
        matched = set(await profiles.matching([rid for _, rid in pairs], profile_filters))
        pairs = [pair for pair in pairs if pair[1] in matched]
    if not pairs:
        return [], 0
    if not by_name:
        clauses.append(Application.id == any_(uuid_array([aid for aid, _ in pairs])))
        page = await repository.page_of_applications(
            db, clauses, _V2_ORDERS.get(query.sort, BY_LABEL), offset=offset, limit=limit
        )
        return page, len(pairs)
    names = await profiles.names([rid for _, rid in pairs])
    pairs.sort(key=lambda pair: _name_order(names.get(pair[1]), pair[0]))
    start = offset or 0
    window = pairs[start : start + limit if limit is not None else None]
    found = {a.id: a for a in await repository.applications_by_id(db, [aid for aid, _ in window])}
    return [found[aid] for aid, _ in window if aid in found], len(pairs)


def _person_ref(
    application: Application, extracted: Mapping[str, Any] | None, *, hidden: bool = False
) -> v2.PersonRef:
    snapshot = extracted or {}
    return v2.PersonRef(
        id=application.person_id,
        name=blind_label(application.id) if hidden else snapshot.get("name"),
        email=None if hidden else snapshot.get("email"),
        current_role=talent_service.current_role(snapshot.get("work_experience")),
        identity_hidden=hidden,
    )


def application_resource(
    application: Application, extracted: Mapping[str, Any] | None, *, hidden: bool = False
) -> v2.Application:
    """The v2 ``Application``, given its current resume's extraction (spec §7.1 sources);
    ``hidden``: without who it is (blind review, E7-08)."""
    profile = _profile(extracted)
    return v2.Application(
        id=application.id,
        campaign_id=application.campaign_id,
        resume_id=application.resume_id,
        person=_person_ref(application, extracted, hidden=hidden),
        score=application.score,
        score_breakdown=application.score_breakdown,
        category=_category(effective_category(application)),
        ai_category=_category(application.category),
        reviewer_category=_category(application.reviewer_category),
        summary=application.summary,
        strengths=application.strengths or [],
        weaknesses=application.weaknesses or [],
        missing_skills=application.missing_skills or [],
        recommendation=application.recommendation,
        skills=profile["skills"],
        years_of_experience=profile["years_of_experience"],
        pipeline_stage=_stage(application.pipeline_stage),
        notes=application.notes,
        created_at=application.created_at,
        updated_at=application.updated_at,
    )


def effective_category(application: Application) -> str | None:
    """What people see and work with (spec EPIC-07 §9.2): a person's category, else the AI's."""
    return application.reviewer_category or application.category


@dataclass(frozen=True)
class RejectionRecord:
    """A "not a fit" reason, ready for its ``stage_changed`` event: the must-haves named are
    resolved against the campaign's current brief, so the log reads them as they were."""

    reason: str
    detail: dict[str, Any]


def _move_to_stage(
    db: AnySession,
    application: Application,
    stage: str | None,
    actor_user_id: uuid.UUID,
    rejection: RejectionRecord | None = None,
) -> bool:
    """Set the application's stage and record who moved it (a ``stage_changed`` event with the
    AI's category at that moment, spec EPIC-07 §9.1, §9.4). A change records when
    (``stage_changed_at``: the transaction's time, as ``updated_at``; ``NULL`` when the stage
    is cleared); the same stage again changes nothing and records nothing, so the time in the
    stage keeps counting (H1). Returns whether it moved."""
    if stage == application.pipeline_stage:
        return False
    repository.add_events(
        db,
        [
            {
                "agency_id": agency_id_of(db),
                "application_id": application.id,
                "kind": EVENT_STAGE_CHANGED,
                "actor_user_id": actor_user_id,
                "from_value": application.pipeline_stage,
                "to_value": stage,
                "reason": rejection.reason if rejection else None,
                "detail": rejection.detail if rejection else {},
                "ai_category": application.category,
            }
        ],
    )
    application.pipeline_stage = stage
    application.stage_changed_at = func.now() if stage is not None else None
    return True


def _set_reviewer_category(
    db: AnySession, application: Application, category: str | None, actor_user_id: uuid.UUID
) -> None:
    """A person's category over the AI's (``None``: back to the AI's), with a
    ``category_changed`` event: ``from_value`` and ``to_value`` are the person's categories
    before and after (``NULL``: the AI's), ``ai_category`` the AI's (spec EPIC-07 §9.2)."""
    if category == application.reviewer_category:
        return
    repository.add_events(
        db,
        [
            {
                "agency_id": agency_id_of(db),
                "application_id": application.id,
                "kind": EVENT_CATEGORY_CHANGED,
                "actor_user_id": actor_user_id,
                "from_value": application.reviewer_category,
                "to_value": category,
                "detail": {},
                "ai_category": application.category,
            }
        ],
    )
    application.reviewer_category = category


async def _rejection_record(
    db: AsyncSession, campaign_id: uuid.UUID, rejection: v2.Rejection
) -> RejectionRecord:
    """The rejection's reason and detail (the note; the must-haves named, by id and text, from
    the campaign's current brief). 422 for a must-have id the brief doesn't have."""
    detail: dict[str, Any] = {}
    if rejection.must_haves:
        brief = await repository.latest_brief(db, campaign_id)
        musts = (
            {r.id: r.text for r in JobBrief.model_validate(brief.brief).must_haves}
            if brief is not None
            else {}
        )
        unknown = [i for i in rejection.must_haves if i not in musts]
        if unknown:
            raise InvalidFieldError(
                "rejection.must_haves",
                f"Not a must-have of this campaign: {', '.join(sorted(set(unknown)))}",
            )
        named = list(dict.fromkeys(rejection.must_haves))
        detail["must_haves"] = [{"id": i, "text": musts[i]} for i in named]
        detail["brief_version"] = brief.version if brief is not None else None
    if rejection.note:
        detail["note"] = rejection.note
    return RejectionRecord(reason=rejection.reason.value, detail=detail)


async def _resource(
    db: AsyncSession, scope: AccessScope, profiles: ResumeProfiles, application: Application
) -> v2.Application:
    snapshots = await _snapshots(profiles, [application])
    blind = await blindness(db, scope, [application.campaign_id], [application.id])
    return application_resource(
        application,
        snapshots.get(application.resume_id),
        hidden=blind.hides(application.campaign_id, application.id),
    )


async def list_applications_page(
    db: AsyncSession,
    scope: AccessScope,
    query: ApplicationQuery,
    offset: int,
    limit: int,
    profiles: ResumeProfiles,
) -> tuple[list[v2.Application], int]:
    """A page of the campaign's applications (404 for an unknown campaign) and how many match:
    at most 6 queries whatever the page size (campaign, at most 4 for the page, extractions)."""
    check_scope(db, scope)
    campaign = await _require_campaign(db, scope, query.campaign_id)
    query = dataclasses.replace(query, blind=campaign.blind_review)
    applications, total = await _application_page(db, query, profiles, offset=offset, limit=limit)
    snapshots = await _snapshots(profiles, applications)
    blind = await _blindness_of(db, scope, [campaign], [a.id for a in applications])
    return [
        application_resource(a, snapshots.get(a.resume_id), hidden=blind.hides(a.campaign_id, a.id))
        for a in applications
    ], total


async def export_applications_csv(
    db: AsyncSession, scope: AccessScope, query: ApplicationQuery, profiles: ResumeProfiles
) -> str:
    """Every matching application (no paging) as CSV, in the query's order, with the columns
    of :data:`CSV_FIELDS`. 404 for an unknown campaign."""
    check_scope(db, scope)
    campaign = await _require_campaign(db, scope, query.campaign_id)
    query = dataclasses.replace(query, blind=campaign.blind_review)
    applications, _ = await _application_page(db, query, profiles, offset=None, limit=None)
    snapshots = await _snapshots(profiles, applications)
    blind = await _blindness_of(db, scope, [campaign], [a.id for a in applications])
    return render_applications_csv(
        ((a, snapshots.get(a.resume_id)) for a in applications),
        hidden={a.id for a in applications if blind.hides(a.campaign_id, a.id)},
    )


async def _require_application_v2(
    db: AsyncSession, scope: AccessScope, application_id: uuid.UUID
) -> Application:
    application = await repository.get_application_by_id(db, scope, application_id)
    if application is None:
        raise NotFoundError("Application not found")
    return application


async def get_application_v2(
    db: AsyncSession, scope: AccessScope, application_id: uuid.UUID, profiles: ResumeProfiles
) -> v2.AssessedApplication:
    """One application, with its assessment (E7-03): ``null`` for an older score or none."""
    check_scope(db, scope)
    application = await _require_application_v2(db, scope, application_id)
    resource = await _resource(db, scope, profiles, application)
    assessment = None
    if application.assessment_id is not None:
        found = await repository.get_assessment(db, application.assessment_id)
        if found is not None:
            latest = await repository.latest_brief_version(db, application.campaign_id)
            assessment = _assessment_resource(*found, latest)
    return v2.AssessedApplication(**resource.model_dump(), assessment=assessment)


async def update_application_v2(
    db: AsyncSession,
    scope: AccessScope,
    application_id: uuid.UUID,
    payload: v2.ApplicationUpdate,
    profiles: ResumeProfiles,
    actor_user_id: uuid.UUID,
) -> v2.Application:
    """A person's changes (only the fields sent): the stage (with the rejection's reason for
    ``rejected_manual``), notes, and their category over the AI's. A stage or category change
    is recorded as an event of ``actor_user_id``'s, in the same transaction (E7-06)."""
    check_scope(db, scope)
    application = await _require_application_v2(db, scope, application_id)
    changes = payload.model_dump(exclude_unset=True, mode="json")
    changes.pop("rejection", None)
    if "pipeline_stage" in changes:
        rejection = (
            await _rejection_record(db, application.campaign_id, payload.rejection)
            if payload.rejection is not None
            else None
        )
        _move_to_stage(db, application, changes.pop("pipeline_stage"), actor_user_id, rejection)
    if "category" in changes:
        _set_reviewer_category(db, application, changes.pop("category"), actor_user_id)
    for name, value in changes.items():
        setattr(application, name, value)
    await repository.commit_and_refresh(db, application)
    logger.info(
        "application_updated",
        application_id=str(application_id),
        fields=sorted(payload.model_dump(exclude_unset=True)),
    )
    return await _resource(db, scope, profiles, application)


async def delete_application_v2(
    db: AsyncSession, scope: AccessScope, application_id: uuid.UUID
) -> DeletedApplication:
    """Delete one application. Flushes but does not commit: the caller deletes its resumes in
    the same transaction and commits."""
    check_scope(db, scope)
    application = await _require_application_v2(db, scope, application_id)
    (deleted,) = await _delete_applications(db, [application])
    logger.info("application_deleted", application_id=str(application_id))
    return deleted


async def bulk_applications(
    db: AsyncSession,
    scope: AccessScope,
    campaign_id: uuid.UUID,
    action: v2.BulkAction,
    actor_user_id: uuid.UUID,
) -> tuple[v2.BulkApplicationResult, list[DeletedApplication]]:
    """Apply a bulk action to the campaign's applications that ``action.ids`` names (404 for an
    unknown campaign). Ids that are not applications of this campaign are reported as
    ``not_found`` and nothing is done to them; duplicates count once.

    ``stage`` and ``reject`` (stage ``rejected_manual``, one reason for all) commit, with a
    ``stage_changed`` event per application that moved. ``delete`` flushes and returns
    the deleted applications: the caller deletes their resumes in the same transaction and
    commits.
    """
    check_scope(db, scope)
    await _require_campaign(db, scope, campaign_id)
    requested = list(dict.fromkeys(action.ids))
    applications = await repository.lock_campaign_applications(db, campaign_id, requested)
    found = {a.id for a in applications}
    deleted: list[DeletedApplication] = []
    if isinstance(action, v2.BulkDelete):
        deleted = await _delete_applications(db, applications)
    else:
        rejection = None
        if isinstance(action, v2.BulkReject):
            rejection = await _rejection_record(db, campaign_id, action.rejection)
        stage = action.stage.value if isinstance(action, v2.BulkStage) else REJECTED_STAGE
        for application in applications:
            _move_to_stage(db, application, stage, actor_user_id, rejection)
        await repository.commit(db)
    logger.info("bulk_applications", action=action.action, count=len(applications))
    result = v2.BulkApplicationResult(
        action=action.action,
        affected=[aid for aid in requested if aid in found],
        not_found=[aid for aid in requested if aid not in found],
    )
    return result, deleted


# ── v2: people, Home ──────────────────────────────────────────
@dataclass(frozen=True)
class PersonActivity:
    """A Person's applications: how many, and when their latest resume was uploaded."""

    applications: int = 0
    last_applied_at: datetime | None = None


async def people_activity(
    db: AsyncSession, scope: AccessScope, person_ids: Sequence[uuid.UUID]
) -> dict[uuid.UUID, PersonActivity]:
    """The activity of each of these people (one grouped query): their applications to campaigns
    in ``scope`` only; people without any get an empty :class:`PersonActivity`."""
    check_scope(db, scope)
    rows = await repository.person_activity(db, scope, person_ids)
    return {
        pid: PersonActivity(*rows[pid]) if pid in rows else PersonActivity() for pid in person_ids
    }


async def person_applications(
    db: AsyncSession, scope: AccessScope, person_id: uuid.UUID
) -> list[v2.PersonApplication]:
    """The Person's applications, newest first, with their campaigns (one query). Only those to
    campaigns in ``scope``: the others, with their scores and stages, are left out (spec §5.3,
    §15 Q2)."""
    check_scope(db, scope)
    return [
        v2.PersonApplication(
            id=a.id,
            campaign=_campaign_ref(c),
            resume_id=a.resume_id,
            score=a.score,
            category=_category(effective_category(a)),
            pipeline_stage=_stage(a.pipeline_stage),
            created_at=a.created_at,
            updated_at=a.updated_at,
        )
        for a, c in await repository.applications_of_person(db, scope, person_id)
    ]


async def active_campaigns(
    db: AsyncSession, scope: AccessScope, limit: int, tallies: ResumeTallies
) -> list[v2.Campaign]:
    """The most recently updated active campaigns in ``scope``, with their counts (three
    queries)."""
    check_scope(db, scope)
    campaigns = await repository.recently_updated_campaigns(
        db, scope, v2.CampaignStatus.active.value, limit
    )
    return await _campaign_resources(db, campaigns, tallies)


# ── v2: Home v2 (H1, docs/specs/HOME-v2.md §3) ──────────────
# The thresholds of Home's "Needs attention", owned here (spec §6: guesses, revisit after a
# pilot). A stage entered exactly that long ago counts.
STUCK_STAGES = (
    v2.PipelineStage.screened.value,
    v2.PipelineStage.phone_call.value,
    v2.PipelineStage.technical.value,
)
STUCK_AFTER = timedelta(days=7)
OFFER_WAITING_AFTER = timedelta(days=5)
QUIET_AFTER = timedelta(days=7)
QUIET_SHOWN = 10  # Home lists at most this many quiet campaigns
REVIEW_CATEGORIES = (STRONG_MATCH, v2.ApplicationCategory.moderate_match.value)
OPEN = v2.CampaignStatus.active.value
_SENTENCE_END = re.compile(r"(?<=[.!?])\s")


def one_line(strengths: Sequence[Any] | None, summary: str | None) -> str | None:
    """A review item's reason: the first non-empty strength, else the summary's first
    sentence; whitespace collapsed, at most :data:`v2.SUMMARY_MAX` characters (cut on a word
    with an ellipsis when longer); ``None`` when there is neither."""
    text = next((str(s) for s in strengths or [] if str(s).strip()), None)
    if text is None and summary and summary.strip():
        text = _SENTENCE_END.split(summary.strip(), maxsplit=1)[0]
    if text is None:
        return None
    text = " ".join(text.split())
    if len(text) <= v2.SUMMARY_MAX:
        return text
    cut = text[: v2.SUMMARY_MAX - 1]
    if " " in cut:
        cut = cut[: cut.rindex(" ")]
    return cut.rstrip(" ,;:.") + "…"


@dataclass(frozen=True)
class HomeApplications:
    """What Home shows of the applications (one grouped query each, and one lookup of the
    resumes' extractions for every person shown)."""

    ready_for_review: v2.ReviewQueue
    recent_strong_matches: list[v2.RecentMatch]
    stuck: list[v2.StuckStage]
    offers_waiting: v2.OffersWaiting
    quiet_campaigns: list[v2.CampaignRef]
    flagged: list[v2.CampaignCount]
    strong_matches_per_day: Mapping[date, int]
    has_client: bool
    has_campaign: bool


def _stuck(rows: Iterable[tuple[uuid.UUID, str, str, str, int]]) -> list[v2.StuckStage]:
    """Per stuck stage (pipeline order), its campaigns: most first, then by title."""
    per_stage: dict[str, list[v2.CampaignCount]] = {}
    for cid, title, status, stage, count in rows:
        ref = v2.CampaignRef(id=cid, title=title, status=_status(status))
        per_stage.setdefault(stage, []).append(v2.CampaignCount(campaign=ref, count=count))
    return [
        v2.StuckStage(
            stage=v2.PipelineStage(stage),
            count=sum(c.count for c in campaigns),
            campaigns=sorted(
                campaigns, key=lambda c: (-c.count, c.campaign.title.casefold(), c.campaign.id)
            ),
        )
        for stage in STUCK_STAGES
        if (campaigns := per_stage.get(stage))
    ]


async def home_applications(
    db: AsyncSession,
    scope: AccessScope,
    *,
    now: datetime,
    queue_limit: int,
    matches_limit: int,
    week: tuple[datetime, datetime],
    resumes_changed: Mapping[uuid.UUID, datetime],
    profiles: ResumeProfiles,
) -> HomeApplications:
    """Home's application data across the campaigns in ``scope`` (open ones, except the
    per-day counts and the onboarding facts), as of ``now``:

    - **ready for review**: applications without a stage in a strong or moderate category,
      strong first, then by score, newest first; the first ``queue_limit`` and the total;
    - the newest strong matches (``recent_strong_matches``, deprecated with H2);
    - **stuck**: in screened, phone call or technical for :data:`STUCK_AFTER` or longer;
    - **offers waiting**: in offer for :data:`OFFER_WAITING_AFTER` or longer, and the oldest;
    - **quiet campaigns**: no change to the campaign, its applications or (``resumes_changed``,
      the latest resume change per campaign, from ingestion) its resumes for
      :data:`QUIET_AFTER`, quietest first, the first :data:`QUIET_SHOWN`;
    - **flagged** (E7-05, spec EPIC-07 §7.3): undecided applications whose resume has an
      integrity flag nobody dismissed, per campaign, most first;
    - strong matches created per UTC day in ``week`` (``[since, until)``);
    - whether the scope has a client, and a campaign.

    Nine queries whatever the data, and one more when the agency has flagged resumes.
    """
    check_scope(db, scope)
    queue, total = await repository.review_queue(
        db,
        scope,
        categories=REVIEW_CATEGORIES,
        first_category=STRONG_MATCH,
        campaign_status=OPEN,
        limit=queue_limit,
    )
    recent = await repository.recent_applications_in_category(
        db, scope, STRONG_MATCH, OPEN, matches_limit
    )
    stuck = await repository.stages_entered_before(
        db, scope, stages=STUCK_STAGES, before=now - STUCK_AFTER, campaign_status=OPEN
    )
    oldest_offer, offers = await repository.oldest_in_stage(
        db,
        scope,
        stage=v2.PipelineStage.offer.value,
        before=now - OFFER_WAITING_AFTER,
        campaign_status=OPEN,
    )
    quiet_before = now - QUIET_AFTER
    unchanged = await repository.campaigns_unchanged_since(
        db, scope, status=OPEN, since=quiet_before
    )
    per_day = await repository.created_per_day(
        db, scope, category=STRONG_MATCH, since=week[0], until=week[1]
    )
    has_client, has_campaign = await repository.clients_and_campaigns_exist(db, scope)
    flagged = await _flagged_per_campaign(db, scope, profiles)

    shown_with = [*queue, *recent, *([oldest_offer] if oldest_offer is not None else [])]
    shown = [a for a, _ in shown_with]
    snapshots = await _snapshots(profiles, shown)
    blind = await _blindness_of(db, scope, [c for _, c in shown_with], [a.id for a in shown])

    def person(a: Application) -> v2.PersonRef:
        return _person_ref(a, snapshots.get(a.resume_id), hidden=blind.hides(a.campaign_id, a.id))

    oldest = None
    if oldest_offer is not None:
        a, c = oldest_offer
        oldest = v2.ApplicationRef(
            id=a.id,
            campaign=_campaign_ref(c),
            person=person(a),
            pipeline_stage=_stage(a.pipeline_stage),
            stage_changed_at=a.stage_changed_at,
        )
    quiet = [
        v2.CampaignRef(id=cid, title=title, status=_status(status))
        for cid, title, status, _ in unchanged
        if (changed := resumes_changed.get(cid)) is None or changed <= quiet_before
    ]
    return HomeApplications(
        ready_for_review=v2.ReviewQueue(
            total=total,
            items=[
                v2.ReviewItem(
                    id=a.id,
                    campaign=_campaign_ref(c),
                    client=v2.ClientRef(id=c.client.id, name=c.client.name),
                    person=person(a),
                    score=a.score,
                    category=_category(effective_category(a)),
                    pipeline_stage=_stage(a.pipeline_stage),
                    created_at=a.created_at,
                    summary=one_line(a.strengths, a.summary),
                )
                for a, c in queue
            ],
        ),
        recent_strong_matches=[_recent_match(a, c, person(a)) for a, c in recent],
        stuck=_stuck(stuck),
        offers_waiting=v2.OffersWaiting(count=offers, oldest=oldest),
        quiet_campaigns=quiet[:QUIET_SHOWN],
        flagged=flagged,
        strong_matches_per_day=per_day,
        has_client=has_client,
        has_campaign=has_campaign,
    )


async def _flagged_per_campaign(
    db: AsyncSession, scope: AccessScope, profiles: ResumeProfiles
) -> list[v2.CampaignCount]:
    """Undecided applications in open campaigns whose resume has an integrity flag nobody
    dismissed, per campaign: most first, then by title. The agency's flagged resumes (ingestion,
    one query), then one grouped count when there are some."""
    flagged = list(await profiles.flagged())
    if not flagged:
        return []
    rows = await repository.undecided_with_resumes(
        db, scope, flagged, campaign_status=OPEN, without=EVENT_FLAG_DISMISSED
    )
    return sorted(
        (
            v2.CampaignCount(
                campaign=v2.CampaignRef(id=cid, title=title, status=_status(status)), count=n
            )
            for cid, title, status, n in rows
        ),
        key=lambda c: (-c.count, c.campaign.title.casefold(), c.campaign.id),
    )


def _recent_match(a: Application, c: Campaign, person: v2.PersonRef) -> v2.RecentMatch:
    return v2.RecentMatch(
        id=a.id,
        campaign=_campaign_ref(c),
        person=person,
        score=a.score,
        category=_category(effective_category(a)),
        pipeline_stage=_stage(a.pipeline_stage),
        created_at=a.created_at,
    )


async def campaign_refs(
    db: AsyncSession, scope: AccessScope, campaign_ids: Sequence[uuid.UUID]
) -> dict[uuid.UUID, v2.CampaignRef]:
    """``id -> CampaignRef`` of the campaigns among ``campaign_ids`` that exist in ``scope``."""
    refs, _ = await campaign_refs_and_blind(db, scope, campaign_ids)
    return refs


async def campaign_refs_and_blind(
    db: AsyncSession, scope: AccessScope, campaign_ids: Sequence[uuid.UUID]
) -> tuple[dict[uuid.UUID, v2.CampaignRef], frozenset[uuid.UUID]]:
    """:func:`campaign_refs`, and which of them are blind (E7-08), in the same query."""
    check_scope(db, scope)
    campaigns = await repository.campaigns_by_id(db, scope, campaign_ids)
    return {c.id: _campaign_ref(c) for c in campaigns}, frozenset(
        c.id for c in campaigns if c.blind_review
    )


async def application_ids_of(
    db: AsyncSession, scope: AccessScope, owners: Sequence[ResumeOwner]
) -> dict[ResumeOwner, uuid.UUID]:
    """The application of each resolved resume owner (campaign and Person), in one query: the
    application a resume belongs to, for the v2 resume list. Owners without a Person or without
    an application (yet) are left out."""
    check_scope(db, scope)
    pairs = list(
        dict.fromkeys((o.campaign_id, o.person_id) for o in owners if o.person_id is not None)
    )
    found = await repository.application_ids_of(db, scope, pairs)
    return {
        owner: found[(owner.campaign_id, owner.person_id)]
        for owner in owners
        if owner.person_id is not None and (owner.campaign_id, owner.person_id) in found
    }


# ── Upload pipeline ───────────────────────────────────────────
# Called by app.modules.ingestion: the upload endpoint (async) and the Celery tasks (sync). The
# tasks run in worker processes without an event loop and use a synchronous SQLAlchemy Session,
# so these take that Session and never commit: the task writes the resume and the application
# in one transaction and commits it.
async def campaign_exists(db: AsyncSession, scope: AccessScope, campaign_id: uuid.UUID) -> bool:
    """Whether the campaign exists in ``scope``: what ingestion's campaign use cases (uploads,
    resumes, retries, the progress stream) check first, so they follow the campaign's client."""
    return await campaign_blind_review(db, scope, campaign_id) is not None


async def campaign_blind_review(
    db: AsyncSession, scope: AccessScope, campaign_id: uuid.UUID
) -> bool | None:
    """Whether the campaign uses blind review (E7-08); ``None`` when it doesn't exist in
    ``scope``: :func:`campaign_exists` for a list that blinds what it shows."""
    check_scope(db, scope)
    campaign = await repository.get_campaign(db, scope, campaign_id)
    return None if campaign is None else campaign.blind_review


# ── Campaign briefs (E7-02, spec EPIC-07 §5) ──────────────────
BRIEF_READING: Final = v2.BriefStatus.reading.value
BRIEF_READY: Final = v2.BriefStatus.ready.value
BRIEF_FAILED: Final = v2.BriefStatus.failed.value
FALLBACK_MODEL: Final = "fallback"


def brief_source_hash(role: str, description: str | None, required_skills: Sequence[str]) -> str:
    """The hash of what a brief is read from: an edit that changes none of the three makes no
    new version."""
    source = json.dumps(
        {"role": role, "description": description or "", "skills": list(required_skills)},
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return hashlib.sha256(source.encode()).hexdigest()


@dataclass(frozen=True)
class CampaignSource:
    """What a campaign's brief is read from: its role, description and required skills."""

    role: str
    description: str | None
    required_skills: list[str]

    @property
    def source_hash(self) -> str:
        return brief_source_hash(self.role, self.description, self.required_skills)


@dataclass(frozen=True)
class StoredBrief:
    """One version of a campaign's brief."""

    id: uuid.UUID
    version: int
    brief: JobBrief
    source_hash: str
    model: str
    created_at: datetime

    @property
    def fallback(self) -> bool:
        return self.model == FALLBACK_MODEL


def _source(campaign: Campaign) -> CampaignSource:
    return CampaignSource(
        role=campaign.role,
        description=campaign.description,
        required_skills=[str(s) for s in campaign.required_skills or []],
    )


def _stored(row: CampaignBrief) -> StoredBrief:
    return StoredBrief(
        id=row.id,
        version=row.version,
        brief=JobBrief.model_validate(row.brief),
        source_hash=row.source_hash,
        model=row.model,
        created_at=row.created_at,
    )


def get_campaign_source(db: Session, campaign_id: uuid.UUID) -> CampaignSource | None:
    """What the campaign's brief is read from, or ``None`` if it does not exist (or was
    deleted)."""
    campaign = repository.get_campaign_sync(db, campaign_id)
    return _source(campaign) if campaign else None


def fallback_brief(source: CampaignSource) -> JobBrief:
    """The brief built by code when reading failed with no earlier version (spec §5.2): every
    required skill a must-have (up to the brief's limit), nothing else."""
    skills = list(dict.fromkeys(s.strip() for s in source.required_skills if s.strip()))
    return JobBrief(
        role=source.role,
        must_haves=[
            Requirement(id=f"m{i}", text=skill, kind="skill")
            for i, skill in enumerate(skills[:MAX_MUST_HAVES], start=1)
        ],
    )


def lock_campaign_briefs(db: Session, campaign_id: uuid.UUID) -> None:
    """Serialise the brief tasks of one campaign until the transaction ends."""
    repository.lock_campaign_briefs_sync(db, campaign_id)


def latest_brief(db: Session, campaign_id: uuid.UUID) -> StoredBrief | None:
    """The campaign's newest brief version, current or not."""
    row = repository.latest_brief_sync(db, campaign_id)
    return _stored(row) if row else None


def current_brief(db: Session, campaign_id: uuid.UUID) -> StoredBrief | None:
    """The campaign's newest brief version if it was read from the campaign's current role,
    description and skills, else ``None`` (a fallback brief included: the caller decides)."""
    campaign = repository.get_campaign_sync(db, campaign_id)
    latest = latest_brief(db, campaign_id) if campaign else None
    if campaign is None or latest is None or latest.source_hash != _source(campaign).source_hash:
        return None
    return latest


def add_brief(
    db: Session,
    campaign_id: uuid.UUID,
    brief: JobBrief,
    *,
    source_hash: str,
    model: str,
    prompt_version: str = "",
    input_tokens: int = 0,
    output_tokens: int = 0,
) -> StoredBrief:
    """Store ``brief`` as the campaign's next version and flush; the caller holds the
    campaign's brief lock (:func:`lock_campaign_briefs`) and commits."""
    latest = repository.latest_brief_sync(db, campaign_id)
    row = repository.add_brief_sync(
        db,
        {
            "agency_id": agency_id_of(db),
            "campaign_id": campaign_id,
            "version": (latest.version if latest else 0) + 1,
            "brief": brief.model_dump(mode="json"),
            "source_hash": source_hash,
            "model": model,
            "prompt_version": prompt_version,
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
        },
    )
    return _stored(row)


def get_brief_status(db: Session, campaign_id: uuid.UUID) -> str | None:
    """The campaign's brief status (``reading``, ``ready``, ``failed``), ``None`` for a campaign
    never read or that doesn't exist."""
    campaign = repository.get_campaign_sync(db, campaign_id)
    return campaign.brief_status if campaign else None


def set_brief_status(db: Session, campaign_id: uuid.UUID, status: str) -> None:
    """Set the campaign's brief status (flushes; the caller commits)."""
    campaign = repository.get_campaign_sync(db, campaign_id)
    if campaign is not None:
        campaign.brief_status = status
        db.flush()


def enqueue_brief(agency_id: uuid.UUID, campaign_id: uuid.UUID) -> None:
    """Queue the reading of the campaign's brief (``ingestion.read_campaign_brief``). By name:
    hiring may not import ingestion, whose AI workers run it. Called after the commit that set
    the campaign's status to ``reading``."""
    celery_app.signature(
        BRIEF_TASK, kwargs={"campaign_id": str(campaign_id), AGENCY_ID_ARG: str(agency_id)}
    ).apply_async()


def campaigns_needing_brief(db: Session) -> list[uuid.UUID]:
    """The session's agency's campaigns whose newest brief isn't read from their current role,
    description and skills (or that have none), and that no task is reading: the backfill's
    work."""
    needing = []
    for campaign in repository.agency_campaigns_sync(db):
        latest = repository.latest_brief_sync(db, campaign.id)
        current = latest is not None and latest.source_hash == _source(campaign).source_hash
        if not current and campaign.brief_status != BRIEF_READING:
            needing.append(campaign.id)
    return needing


def _requirements(campaign: Campaign, latest: CampaignBrief | None) -> v2.JudgedRequirements:
    status = campaign.brief_status or v2.BriefStatus.none.value
    if latest is None:
        return v2.JudgedRequirements(
            status=v2.BriefStatus(status), version=None, updated_at=None, current=False,
            fallback=False,
        )  # fmt: skip
    brief = JobBrief.model_validate(latest.brief)

    def judged(requirements: Sequence[Requirement]) -> list[v2.JudgedRequirement]:
        return [
            v2.JudgedRequirement(id=r.id, text=r.text, kind=r.kind, judged=r.searchable)
            for r in requirements
        ]

    return v2.JudgedRequirements(
        status=v2.BriefStatus(status),
        version=latest.version,
        updated_at=latest.created_at,
        current=latest.source_hash == _source(campaign).source_hash,
        fallback=latest.model == FALLBACK_MODEL,
        must_haves=judged(brief.must_haves),
        nice_to_haves=judged(brief.nice_to_haves),
        min_years=brief.min_years,
        set_aside=[
            v2.SetAsideRequirement(text=i.text, attribute=i.attribute) for i in brief.ignored
        ],
    )


async def judged_requirements_v2(
    db: AsyncSession, scope: AccessScope, campaign_id: uuid.UUID
) -> v2.JudgedRequirements:
    """What the campaign's candidates are judged on (``GET /campaigns/{id}/brief``)."""
    check_scope(db, scope)
    campaign = await _require_campaign(db, scope, campaign_id)
    return _requirements(campaign, await repository.latest_brief(db, campaign_id))


async def _read_brief_if_needed(db: AsyncSession, campaign: Campaign, *, retry: bool) -> bool:
    """Mark the campaign's brief as being read when its newest version isn't from its current
    role, description and skills (or, with ``retry``, when the last reading failed). The caller
    commits, then queues the task (:func:`enqueue_brief`) if this returned ``True``."""
    latest = await repository.latest_brief(db, campaign.id)
    current = latest is not None and latest.source_hash == _source(campaign).source_hash
    stale_fallback = current and latest is not None and latest.model == FALLBACK_MODEL
    if current and not (retry and (campaign.brief_status == BRIEF_FAILED or stale_fallback)):
        if campaign.brief_status != BRIEF_READY:
            campaign.brief_status = BRIEF_READY
        return False
    campaign.brief_status = BRIEF_READING
    return True


async def request_brief_v2(
    db: AsyncSession, scope: AccessScope, campaign_id: uuid.UUID
) -> v2.JudgedRequirements:
    """Read the campaign's brief again if it isn't current or the last reading failed
    (``POST /campaigns/{id}/brief``, the "Retry" of spec §5.2); else nothing changes."""
    check_scope(db, scope)
    campaign = await _require_campaign(db, scope, campaign_id)
    queue = await _read_brief_if_needed(db, campaign, retry=True)
    await repository.commit_and_refresh(db, campaign)
    if queue:
        enqueue_brief(campaign.agency_id, campaign.id)
    return _requirements(campaign, await repository.latest_brief(db, campaign_id))


def campaign_person_ids(db: Session, campaign_id: uuid.UUID) -> set[uuid.UUID]:
    """The People who already have an application to the campaign: the agent never suggests
    them (spec EPIC-06-08 §7.3)."""
    return repository.campaign_person_ids_sync(db, campaign_id)


# ── Applications (written by the upload pipeline) ─────────────
SOURCED_STAGE = v2.PipelineStage.sourced.value


def create_sourced_application(
    db: Session,
    *,
    campaign_id: uuid.UUID,
    person_id: uuid.UUID,
    resume_id: uuid.UUID,
    resume_uploaded_at: datetime,
    run_id: uuid.UUID,
    actor_user_id: uuid.UUID,
) -> uuid.UUID | None:
    """The Person's application to the campaign on a resume copied from the talent pool (E8-05,
    spec EPIC-06-08 §7.6): stage ``sourced`` (entered now), ``sourced_by_run_id``, no score yet
    (the pipeline scores the copy, keeping the stage, as it keeps every recruiter field).

    ``UNIQUE(campaign_id, person_id)`` is the guard: ``INSERT … ON CONFLICT DO NOTHING``. Returns
    the application's id, also when it already exists **on this resume** (a repeated apply);
    ``None`` when the Person already has another application to the campaign (uploaded
    meanwhile). The stage change is the approving user's (``actor_user_id``), recorded as a
    ``stage_changed`` event when the application is new (spec EPIC-07 §9.1). In the caller's
    transaction; never commits."""
    if resume_uploaded_at.tzinfo is None:
        raise ValueError("resume_uploaded_at must be timezone-aware")
    new_id = uuid.uuid4()
    existing = repository.insert_application_if_absent_sync(
        db,
        {
            "id": new_id,
            "agency_id": agency_id_of(db),
            "campaign_id": campaign_id,
            "person_id": person_id,
            "resume_id": resume_id,
            "resume_uploaded_at": resume_uploaded_at,
            "pipeline_stage": SOURCED_STAGE,
            "stage_changed_at": func.now(),
            "sourced_by_run_id": run_id,
        },
    )
    if existing.resume_id != resume_id:
        logger.info(
            "sourced_application_exists",
            campaign_id=str(campaign_id),
            application_id=str(existing.id),
        )
        return None
    if existing.id == new_id:
        repository.add_events(
            db,
            [
                {
                    "agency_id": agency_id_of(db),
                    "application_id": new_id,
                    "kind": EVENT_STAGE_CHANGED,
                    "actor_user_id": actor_user_id,
                    "from_value": None,
                    "to_value": SOURCED_STAGE,
                    "detail": {"run_id": str(run_id)},
                    "ai_category": None,
                }
            ],
        )
    return existing.id


# ── Assessments (E7-03, spec EPIC-07 §6, §8.1) ────────────────
EVENT_RESCORE_REQUESTED: Final = "rescore_requested"
EVENT_FLAG_DISMISSED: Final = "flag_dismissed"
EVENT_STAGE_CHANGED: Final = "stage_changed"
EVENT_CATEGORY_CHANGED: Final = "category_changed"


async def dismiss_flags(
    db: AsyncSession,
    scope: AccessScope,
    application_id: uuid.UUID,
    actor_user_id: uuid.UUID,
    *,
    kinds: Sequence[str],
    note: str | None,
) -> bool:
    """Dismiss the integrity flags of ``kinds`` on the application (E7-05, spec EPIC-07
    §7.3): a ``flag_dismissed`` event with the note and the kinds, committed. Once is enough: a
    second dismissal records nothing and returns ``False``. 404 outside the scope. The flags
    themselves are ingestion's; the caller checks there are some."""
    check_scope(db, scope)
    application = await _require_application_v2(db, scope, application_id)
    if await repository.has_event(db, application.id, EVENT_FLAG_DISMISSED):
        return False
    repository.add_events(
        db,
        [
            {
                "agency_id": agency_id_of(db),
                "application_id": application.id,
                "kind": EVENT_FLAG_DISMISSED,
                "actor_user_id": actor_user_id,
                "ai_category": application.category,
                "detail": {"kinds": list(kinds), **({"note": note} if note else {})},
            }
        ],
    )
    await db.commit()
    logger.info("flags_dismissed", application_id=str(application_id), kinds=list(kinds))
    return True


async def application_resume(
    db: AsyncSession, scope: AccessScope, application_id: uuid.UUID
) -> uuid.UUID:
    """The application's current resume (404 outside the scope)."""
    check_scope(db, scope)
    return (await _require_application_v2(db, scope, application_id)).resume_id


async def flags_dismissed(db: AsyncSession, application_id: uuid.UUID) -> bool:
    """Whether a person dismissed the integrity flags of the application's resume (E7-04's
    API reads it; E7-05 writes the ``flag_dismissed`` events)."""
    return await repository.has_event(db, application_id, EVENT_FLAG_DISMISSED)


@dataclass(frozen=True)
class NewAssessment:
    """A score from verified verdicts, to store with the application it scores
    (:func:`upsert_application`, :func:`record_rescore`).

    ``checked`` is ``ai``'s verified assessment against ``brief``; its quotes name the passage
    they were cut from as ``{section}:{ordinal}`` (ingestion's scoring passages), and the
    section is stored with each quote. ``computed`` is :func:`compute_score`'s result.
    """

    resume_id: uuid.UUID
    brief: StoredBrief
    checked: CheckedAssessment
    computed: ComputedScore
    years_of_experience: float | None
    model: str
    prompt_version: str = ""
    input_tokens: int = 0
    output_tokens: int = 0
    requested_by_user_id: uuid.UUID | None = None


def _stored_verdicts(assessment: NewAssessment) -> list[dict[str, Any]]:
    """A verdict per judged requirement, in the brief's order (must-haves first). One the model
    didn't answer is stored as ``missing``, as the score counts it, so the panel lists every
    must-have and "Second look" counts the missing ones right (E7-05)."""
    brief = assessment.brief.brief
    must_ids = {r.id for r in brief.must_haves}
    given: dict[str, Any] = {}
    for verdict in assessment.checked.verdicts:
        given.setdefault(verdict.requirement_id, verdict)
    rows: list[dict[str, Any]] = []
    for requirement in brief.searchable_requirements:
        v = given.get(requirement.id)
        rows.append(
            {
                "id": requirement.id,
                "text": v.requirement if v is not None else requirement.text,
                "kind": requirement.kind,
                "must_have": requirement.id in must_ids,
                "verdict": v.verdict if v is not None else "missing",
                "evidence": [
                    {"quote": q.quote, "label": q.label, "section": q.passage_id.split(":", 1)[0]}
                    for q in (v.evidence if v is not None else [])
                ],
            }
        )
    return rows


def _scoring_columns(assessment: NewAssessment) -> dict[str, Any]:
    """The application's scoring columns for a score from verdicts. The free-text fields of an
    older score (strengths…) are cleared: a new score has verdicts instead (spec §8.2)."""
    computed = assessment.computed
    return {
        "score": computed.score,
        "score_breakdown": computed.breakdown,
        "category": computed.category,
        "strengths": [],
        "weaknesses": [],
        "missing_skills": [],
        "recommendation": None,
    }


def _add_assessment(
    db: Session, application_id: uuid.UUID, assessment: NewAssessment
) -> ApplicationAssessment:
    computed = assessment.computed
    return repository.add_assessment_sync(
        db,
        {
            "agency_id": agency_id_of(db),
            "application_id": application_id,
            "resume_id": assessment.resume_id,
            "brief_id": assessment.brief.id,
            "score": computed.score,
            "category": computed.category,
            "must_score": computed.must,
            "nice_score": computed.nice,
            "years_score": computed.years,
            "years_of_experience": assessment.years_of_experience,
            "verdicts": _stored_verdicts(assessment),
            "quotes": assessment.checked.quotes,
            "quotes_dropped": assessment.checked.dropped,
            "model": assessment.model,
            "prompt_version": assessment.prompt_version,
            "input_tokens": assessment.input_tokens,
            "output_tokens": assessment.output_tokens,
            "requested_by_user_id": assessment.requested_by_user_id,
        },
    )


def upsert_application(
    db: Session,
    *,
    campaign_id: uuid.UUID,
    person_id: uuid.UUID,
    resume_id: uuid.UUID,
    resume_uploaded_at: datetime,
    assessment: NewAssessment,
    summary: str | None,
    application_id: uuid.UUID | None = None,
) -> Application:
    """Create or update the Person's application to the campaign from one scored resume, and
    store the score as an assessment (E7-03).

    ``INSERT … ON CONFLICT (campaign_id, person_id) DO UPDATE`` (spec §5.1 step 4, §6.2), so
    concurrent calls for the same pair cannot create two applications. Runs in the caller's
    transaction and never commits.

    **Newer resume wins.** ``resume_uploaded_at`` (timezone-aware) is when ``resume_id`` was
    uploaded; resumes are ordered by ``(uploaded_at, resume_id)``, the same order
    ``talent.service.resolve_person`` uses for the profile. When the application already exists:

    - a resume that is newer than the one it holds, **or the same resume** (a retried pipeline
      step), replaces ``resume_id``, ``resume_uploaded_at``, the scoring fields and
      ``assessment_id``;
    - an older resume (processed late) changes nothing: the newer scoring stays. Its assessment
      is still stored (every score is kept), and the application doesn't point to it;
    - an application whose resume upload time is unknown (``NULL``, written before E0-16) counts
      as older than any resume.

    ``summary`` is the extraction's summary of the resume. The recruiter's fields
    (``pipeline_stage``, ``notes``) are never written here, and an existing application keeps
    its ``id``.

    ``application_id`` is the id for a **new** row (the seed generator passes ids drawn from its
    own random source, so its data is reproducible); it is ignored when the application already
    exists. Default: a new UUID.

    Returns the application as stored after the call.
    """
    if resume_uploaded_at.tzinfo is None:
        raise ValueError("resume_uploaded_at must be timezone-aware")
    if assessment.resume_id != resume_id:
        raise ValueError("the assessment scores another resume")
    values: dict[str, Any] = {
        "id": application_id or uuid.uuid4(),
        # Inserted only: an existing row keeps its agency (one written before E2-01 keeps NULL
        # until the E2-02 backfill).
        "agency_id": agency_id_of(db),
        "campaign_id": campaign_id,
        "person_id": person_id,
        "resume_id": resume_id,
        "resume_uploaded_at": resume_uploaded_at,
        "assessment_id": None,  # set below, once the assessment row exists
        **_scoring_columns(assessment),
        "summary": summary,
    }
    application = repository.upsert_application_sync(db, values)
    replaced = application.resume_id == resume_id
    stored = _add_assessment(db, application.id, assessment)
    if replaced:
        application.assessment_id = stored.id
        db.flush()
    logger.info(
        "application_upserted",
        application_id=str(application.id),
        campaign_id=str(campaign_id),
        person_id=str(person_id),
        resume_id=str(resume_id),
        assessment_id=str(stored.id),
        scoring_replaced=replaced,
    )
    return application


@dataclass(frozen=True)
class RescoreTarget:
    """What a rescore scores: the application's campaign and current resume."""

    campaign_id: uuid.UUID
    resume_id: uuid.UUID


def get_rescore_target(db: Session, application_id: uuid.UUID) -> RescoreTarget | None:
    """The application's campaign and current resume, or ``None`` if it was deleted."""
    application = repository.get_application_sync(db, application_id)
    if application is None:
        return None
    return RescoreTarget(campaign_id=application.campaign_id, resume_id=application.resume_id)


def record_rescore(db: Session, application_id: uuid.UUID, assessment: NewAssessment) -> bool:
    """Store a rescore of the application and, if it still holds the resume scored, make it
    the application's score (flushes; the caller commits). Returns whether it did: ``False``
    for a deleted application or one whose resume was replaced meanwhile (its assessment is
    still stored)."""
    application = repository.get_application_sync(db, application_id)
    if application is None:
        return False
    stored = _add_assessment(db, application.id, assessment)
    if application.resume_id != assessment.resume_id:
        return False
    for name, value in _scoring_columns(assessment).items():
        setattr(application, name, value)
    application.assessment_id = stored.id
    db.flush()
    return True


def enqueue_rescore(
    agency_id: uuid.UUID, application_id: uuid.UUID, requested_by: uuid.UUID
) -> None:
    """Queue the rescore of one application (``ingestion.rescore_application``) on the AI
    queue, after the commit that recorded the request. By name: hiring may not import
    ingestion, whose AI workers run it."""
    celery_app.signature(
        RESCORE_TASK,
        kwargs={
            "application_id": str(application_id),
            "requested_by": str(requested_by),
            AGENCY_ID_ARG: str(agency_id),
        },
    ).apply_async()


async def request_rescore(
    db: AsyncSession, scope: AccessScope, application_id: uuid.UUID, actor_user_id: uuid.UUID
) -> v2.RescoreResult:
    """Record that ``actor_user_id`` asked to rescore the application (a ``rescore_requested``
    event) and commit; the caller then queues it (:func:`enqueue_rescore`). 404 for an
    application outside the scope."""
    check_scope(db, scope)
    application = await _require_application_v2(db, scope, application_id)
    repository.add_events(
        db, [_rescore_requested(application.id, application.category, actor_user_id, db)]
    )
    await db.commit()
    logger.info("rescore_requested", application_id=str(application_id), count=1)
    return v2.RescoreResult(count=1)


async def request_rescores(
    db: AsyncSession,
    scope: AccessScope,
    campaign_id: uuid.UUID,
    payload: v2.RescoreRequest,
    actor_user_id: uuid.UUID,
) -> list[uuid.UUID]:
    """Record a ``rescore_requested`` event for each of the campaign's applications to rescore
    (``payload.ids``, or every one scored before E7-03 or against an earlier brief version) and
    commit; returns their ids for the caller to queue. 404 for a campaign outside the scope;
    ids that aren't the campaign's applications are skipped."""
    check_scope(db, scope)
    await _require_campaign(db, scope, campaign_id)
    ids = await repository.rescore_candidates(db, campaign_id, payload.ids)
    categories = await repository.application_categories(db, ids)
    repository.add_events(
        db, [_rescore_requested(i, categories.get(i), actor_user_id, db) for i in ids]
    )
    await db.commit()
    logger.info("rescore_requested", campaign_id=str(campaign_id), count=len(ids))
    return ids


async def rescore_preview(
    db: AsyncSession,
    scope: AccessScope,
    campaign_id: uuid.UUID,
    ids: Sequence[uuid.UUID] | None,
    profiles: ResumeProfiles,
) -> v2.RescorePreview:
    """What :func:`request_rescores` would rescore, for its confirmation: how many
    applications, and the model calls: one each, two for a resume whose extraction is missing
    or was cleared by the integrity check (spec EPIC-07 §7.4). 404 for a campaign outside the
    scope."""
    check_scope(db, scope)
    await _require_campaign(db, scope, campaign_id)
    targets = await repository.rescore_candidates(db, campaign_id, ids)
    resumes = await repository.resumes_of(db, targets)
    extractions = await profiles.extractions(list(set(resumes.values())))
    unextracted = sum(1 for rid in resumes.values() if extractions.get(rid) is None)
    return v2.RescorePreview(count=len(targets), model_calls=len(targets) + unextracted)


def _rescore_requested(
    application_id: uuid.UUID, ai_category: str | None, actor: uuid.UUID, db: AnySession
) -> dict[str, Any]:
    return {
        "agency_id": agency_id_of(db),
        "application_id": application_id,
        "kind": EVENT_RESCORE_REQUESTED,
        "actor_user_id": actor,
        "ai_category": ai_category,
        "detail": {},
    }


def _assessment_resource(
    row: ApplicationAssessment, brief_row: CampaignBrief, latest_version: int | None
) -> v2.Assessment:
    brief = JobBrief.model_validate(brief_row.brief)
    verdicts = sorted(row.verdicts or [], key=lambda v: not v.get("must_have"))
    return v2.Assessment(
        id=row.id,
        score=row.score,
        category=v2.ApplicationCategory(row.category),
        must_score=row.must_score,
        nice_score=row.nice_score,
        years_score=row.years_score,
        years_of_experience=row.years_of_experience,
        min_years=brief.min_years,
        requirements=[v2.AssessedRequirement.model_validate(v) for v in verdicts],
        quotes=row.quotes,
        quotes_dropped=row.quotes_dropped,
        brief_version=brief_row.version,
        stale=latest_version is not None and brief_row.version < latest_version,
        model=row.model,
        prompt_version=row.prompt_version,
        created_at=row.created_at,
    )


# ── Verification (``app.modules.ingestion.verify_people_applications``, spec §6.3) ──
@dataclass(frozen=True)
class ApplicationRef:
    id: uuid.UUID
    campaign_id: uuid.UUID
    person_id: uuid.UUID
    resume_id: uuid.UUID
    agency_id: uuid.UUID | None


def application_refs(db: Session) -> list[ApplicationRef]:
    """Every application."""
    return [ApplicationRef(**row._asdict()) for row in repository.application_refs_sync(db)]


@dataclass(frozen=True)
class CampaignTenancy:
    agency_id: uuid.UUID | None
    client_id: uuid.UUID | None


def campaign_tenancy(db: Session) -> dict[uuid.UUID, CampaignTenancy]:
    """``campaign_id -> (agency_id, client_id)`` of every campaign."""
    return {
        row.id: CampaignTenancy(agency_id=row.agency_id, client_id=row.client_id)
        for row in repository.campaign_tenancy_sync(db)
    }


def client_agencies(db: Session) -> dict[uuid.UUID, uuid.UUID]:
    """``client_id -> agency_id`` of every client."""
    return repository.client_agencies_sync(db)


def agency_census(db: Session) -> dict[str, dict[uuid.UUID | None, int]]:
    """``table -> {agency_id: rows}`` for ``campaigns`` and ``applications`` (``None`` counts
    the rows without an agency)."""
    return repository.agency_census_sync(db)


# ── Tenancy backfill (``app.modules.ingestion.backfill_tenancy``, E2-02) ──
TENANCY_TABLES: tuple[str, ...] = repository.TENANCY_TABLES


def first_client_id(db: Session, agency_id: uuid.UUID) -> uuid.UUID | None:
    """The agency's oldest active client ("General" for the data the E2-01 migration gave the
    default agency), or ``None``: the client the tenancy backfill gives the agency's campaigns
    that have none, and the development seed runs its campaigns for. Synchronous; reads the
    agency given (an unbound owner session, or one bound to that agency)."""
    return repository.first_client_id_sync(db, agency_id)


def fill_tenancy_batch(
    db: Session,
    table: str,
    *,
    agency_id: uuid.UUID,
    client_id: uuid.UUID,
    after: uuid.UUID | None,
    limit: int,
) -> list[uuid.UUID]:
    """One backfill batch of ``table`` (one of :data:`TENANCY_TABLES`): the next ``limit`` rows
    after ``after`` (by id) without an agency get ``agency_id``, and campaigns of that agency
    without a client get ``client_id``. ``updated_at`` is left alone. Returns the ids updated,
    ascending (empty: the table is done after ``after``). Does not commit."""
    return repository.fill_tenancy_batch_sync(
        db, table, agency_id=agency_id, client_id=client_id, after=after, limit=limit
    )


def count_tenancy_gaps(db: Session, table: str) -> int:
    """Rows of ``table`` still without an agency (campaigns: or without a client)."""
    return repository.count_tenancy_gaps_sync(db, table)


# ── Disagreement (E7-06, spec EPIC-07 §9.4) ──────────────────
DISAGREEMENT_WINDOW = timedelta(days=30)


@dataclass(frozen=True)
class Disagreement:
    """How often people decided against the AI's category in a period."""

    decisions: int
    disagreements: int

    @property
    def share(self) -> float | None:
        """The disagreements' share of the decisions; ``None`` with no decision."""
        return self.disagreements / self.decisions if self.decisions else None


@dataclass(frozen=True)
class DisagreementSummary:
    """The last 30 days and the 30 before them: a share dropping to zero is the warning sign
    (people rubber-stamping the ranking)."""

    current: Disagreement
    previous: Disagreement


async def disagreement(
    db: AsyncSession,
    scope: AccessScope,
    *,
    since: datetime,
    until: datetime,
    campaign_id: uuid.UUID | None = None,
) -> Disagreement:
    """Decisions and disagreements in ``[since, until)`` for one campaign or every campaign in
    ``scope`` (spec EPIC-07 §9.4). A decision is a move to ``phone_call`` or later, or to
    ``rejected_manual``; it disagrees when a weak or low match moves on, or a strong match is
    marked not a fit, by the AI's category stored on the event."""
    check_scope(db, scope)
    decisions, disagreements = await repository.decision_counts(
        db, scope, since=since, until=until, campaign_id=campaign_id
    )
    return Disagreement(decisions=decisions, disagreements=disagreements)


async def disagreement_summary(
    db: AsyncSession, scope: AccessScope, now: datetime, campaign_id: uuid.UUID | None = None
) -> DisagreementSummary:
    """:func:`disagreement` for the 30 days before ``now`` and the 30 before those."""
    start = now - DISAGREEMENT_WINDOW
    return DisagreementSummary(
        current=await disagreement(db, scope, since=start, until=now, campaign_id=campaign_id),
        previous=await disagreement(
            db, scope, since=start - DISAGREEMENT_WINDOW, until=start, campaign_id=campaign_id
        ),
    )


# ── The decision log (E7-07, spec EPIC-07 §4.5) ──
class UserNames(Protocol):
    """What the decision log needs from identity (``app.api.v2`` passes the agency's members'
    names): ``user id -> display name`` for the ids that are members; others left out."""

    async def __call__(self, user_ids: Collection[uuid.UUID]) -> Mapping[uuid.UUID, str]: ...


@dataclass(frozen=True)
class DecisionLogQuery:
    kinds: Sequence[v2.DecisionLogKind] = ()
    campaign_id: uuid.UUID | None = None
    application_id: uuid.UUID | None = None
    since: date | None = None
    until: date | None = None
    """Inclusive: the whole day, in UTC."""
    oldest_first: bool = False


def _day_start(day: date) -> datetime:
    return datetime.combine(day, time.min, tzinfo=UTC)


def _window(summary: Disagreement, since: datetime, until: datetime) -> v2.DisagreementWindow:
    return v2.DisagreementWindow(
        since=since,
        until=until,
        decisions=summary.decisions,
        disagreements=summary.disagreements,
        share=summary.share,
    )


async def disagreement_resource(
    db: AsyncSession, scope: AccessScope, now: datetime, campaign_id: uuid.UUID | None = None
) -> v2.Disagreement:
    """:func:`disagreement_summary` with its periods, for the API."""
    summary = await disagreement_summary(db, scope, now, campaign_id)
    start = now - DISAGREEMENT_WINDOW
    return v2.Disagreement(
        current=_window(summary.current, start, now),
        previous=_window(summary.previous, start - DISAGREEMENT_WINDOW, start),
    )


def _logged_must_haves(detail: Mapping[str, Any]) -> list[v2.LoggedMustHave]:
    return [
        v2.LoggedMustHave(id=str(m.get("id", "")), text=str(m.get("text", "")))
        for m in detail.get("must_haves") or []
        if isinstance(m, Mapping)
    ]


def _run_id(detail: Mapping[str, Any]) -> uuid.UUID | None:
    try:
        return uuid.UUID(str(detail["run_id"])) if detail.get("run_id") else None
    except ValueError:
        return None


async def decision_log(
    db: AsyncSession,
    scope: AccessScope,
    query: DecisionLogQuery,
    *,
    offset: int,
    limit: int,
    profiles: ResumeProfiles,
    names: UserNames,
) -> tuple[list[v2.DecisionLogEntry], int]:
    """A page of the decision log (spec EPIC-07 §4.5): every score and every person's action on
    the applications in ``scope``, newest first (or oldest first, for one application's
    timeline), and how many match. Read-only: nothing here writes."""
    check_scope(db, scope)
    if query.since is not None and query.until is not None and query.since > query.until:
        raise InvalidFieldError("since", "The start date is after the end date")
    keys, total = await repository.decision_log_keys(
        db,
        scope,
        kinds=[k.value for k in query.kinds],
        campaign_id=query.campaign_id,
        application_id=query.application_id,
        since=_day_start(query.since) if query.since else None,
        until=_day_start(query.until + timedelta(days=1)) if query.until else None,
        oldest_first=query.oldest_first,
        offset=offset,
        limit=limit,
    )
    scored = await repository.assessments_with_briefs(
        db, [uuid.UUID(key) for kind, key in keys if kind == repository.LOG_SCORE]
    )
    events = await repository.events_with_decisions(
        db, [int(key) for kind, key in keys if kind != repository.LOG_SCORE]
    )
    app_ids = {a.application_id for a, _ in scored} | {e.application_id for e, _, _ in events}
    apps = {
        a.id: (a, c) for a, c in await repository.applications_with_campaigns(db, list(app_ids))
    }
    snapshots = await _snapshots(profiles, [a for a, _ in apps.values()])
    latest = await repository.latest_brief_versions(db, list({c.id for _, c in apps.values()}))
    actors = {e.actor_user_id for e, _, _ in events} | {
        a.requested_by_user_id for a, _ in scored if a.requested_by_user_id is not None
    }
    named = await names(actors) if actors else {}

    def logged_application(application_id: uuid.UUID) -> v2.LoggedApplication:
        application, campaign = apps[application_id]
        return v2.LoggedApplication(
            id=application.id,
            campaign=_campaign_ref(campaign),
            person=_person_ref(application, snapshots.get(application.resume_id)),
        )

    def actor(user_id: uuid.UUID | None) -> v2.LoggedActor | None:
        return None if user_id is None else v2.LoggedActor(id=user_id, name=named.get(user_id))

    entries: dict[str, v2.DecisionLogEntry] = {}
    blank: dict[str, Any] = {
        "from_value": None,
        "to_value": None,
        "ai_category": None,
        "decision": False,
        "against_ai": False,
        "reason": None,
        "note": None,
        "must_haves": [],
        "brief_version": None,
        "flags": [],
        "agent_run_id": None,
        "assessment": None,
    }
    for row, brief in scored:
        resource = _assessment_resource(row, brief, latest.get(brief.campaign_id))
        entries[f"{repository.LOG_SCORE}:{row.id}"] = v2.DecisionLogEntry(
            **{
                **blank,
                "id": f"score:{row.id}",
                "kind": v2.DecisionLogKind.score,
                "occurred_at": row.created_at,
                "application": logged_application(row.application_id),
                "actor": actor(row.requested_by_user_id),
                "assessment": v2.LoggedAssessment(
                    **resource.model_dump(),
                    input_tokens=row.input_tokens,
                    output_tokens=row.output_tokens,
                ),
            }
        )
    for event, decision, against in events:
        detail = event.detail or {}
        must_haves = _logged_must_haves(detail)
        kinds = detail.get("kinds")
        entries[f"{event.kind}:{event.id}"] = v2.DecisionLogEntry(
            **{
                **blank,
                "id": f"event:{event.id}",
                "kind": v2.DecisionLogKind(event.kind),
                "occurred_at": event.occurred_at,
                "application": logged_application(event.application_id),
                "actor": actor(event.actor_user_id),
                "from_value": event.from_value,
                "to_value": event.to_value,
                "ai_category": _category(event.ai_category),
                "decision": decision,
                "against_ai": against,
                "reason": v2.RejectionReason(event.reason) if event.reason else None,
                "note": detail.get("note"),
                "must_haves": must_haves,
                "brief_version": detail.get("brief_version") if must_haves else None,
                "flags": [str(k) for k in kinds] if isinstance(kinds, list) else [],
                "agent_run_id": _run_id(detail),
            }
        )
    return [entries[f"{kind}:{key}"] for kind, key in keys], total


# ── Blind review (E7-08, spec EPIC-07 §4.6, §9.5) ──
EVENT_IDENTITY_REVEALED: Final = "identity_revealed"
BLIND_FILENAME: Final = "Resume.pdf"
"""A resume's file name in a blind campaign: the original often holds the person's name."""
BY_LABEL: Final[tuple[ColumnElement[Any], ...]] = (Application.id.asc(),)
"""A blind campaign's ``sort=name``: by label, which is the start of the id."""
_LABEL_WORD = re.compile(r"^\s*candidate\s*", re.IGNORECASE)
_HEX = re.compile(r"^[0-9a-f]{1,32}$")


def blind_label(application_id: uuid.UUID) -> str:
    """How a blind campaign names an application: "Candidate " and the first four characters
    of its id, upper case ("Candidate 4F2A")."""
    return f"Candidate {application_id.hex[:4].upper()}"


def label_search(q: str) -> str | None:
    """The id prefix a search in a blind campaign means ("Candidate 4f2a", "4F2A"; "" for just
    "Candidate": everyone), or ``None`` when it can't be one (a name: it finds nobody)."""
    prefix = _LABEL_WORD.sub("", q).strip().lower()
    if not prefix:
        return prefix if _LABEL_WORD.match(q) else None
    return prefix if _HEX.match(prefix) else None


@dataclass(frozen=True)
class Blindness:
    """Which applications to show the user looking without their identity: those of a blind
    campaign that this user has not revealed."""

    campaigns: frozenset[uuid.UUID] = frozenset()
    revealed: frozenset[uuid.UUID] = frozenset()

    def hides(self, campaign_id: uuid.UUID, application_id: uuid.UUID | None) -> bool:
        """Whether to hide who this is. An item with no application yet (a resume still being
        processed, an agent's suggestion) is hidden in a blind campaign: nobody revealed it."""
        return campaign_id in self.campaigns and (
            application_id is None or application_id not in self.revealed
        )


async def _revealed(
    db: AsyncSession, scope: AccessScope, application_ids: Collection[uuid.UUID]
) -> frozenset[uuid.UUID]:
    if scope.viewer_id is None or not application_ids:
        return frozenset()
    return frozenset(
        await repository.revealed_applications(db, scope.viewer_id, list(set(application_ids)))
    )


async def _blindness_of(
    db: AsyncSession,
    scope: AccessScope,
    campaigns: Iterable[Campaign],
    application_ids: Collection[uuid.UUID],
) -> Blindness:
    """:class:`Blindness` for loaded campaigns: no query unless one of them is blind."""
    blind = frozenset(c.id for c in campaigns if c.blind_review)
    if not blind:
        return Blindness()
    return Blindness(blind, await _revealed(db, scope, application_ids))


async def blindness_in(
    db: AsyncSession,
    scope: AccessScope,
    blind_campaigns: Collection[uuid.UUID],
    application_ids: Collection[uuid.UUID] = (),
) -> Blindness:
    """:class:`Blindness` given which campaigns are blind: no query unless one is."""
    if not blind_campaigns:
        return Blindness()
    return Blindness(frozenset(blind_campaigns), await _revealed(db, scope, application_ids))


async def blindness(
    db: AsyncSession,
    scope: AccessScope,
    campaign_ids: Collection[uuid.UUID],
    application_ids: Collection[uuid.UUID] = (),
) -> Blindness:
    """:class:`Blindness` for the user looking (``scope.viewer_id``) over these campaigns and
    applications: one query, two when a campaign is blind. For other modules' lists (uploads,
    the agent's suggestions)."""
    blind = frozenset(await repository.blind_campaigns(db, list(set(campaign_ids))))
    if not blind:
        return Blindness()
    return Blindness(blind, await _revealed(db, scope, application_ids))


async def reveal_identity(
    db: AsyncSession,
    scope: AccessScope,
    application_id: uuid.UUID,
    profiles: ResumeProfiles,
    actor_user_id: uuid.UUID,
) -> v2.AssessedApplication:
    """Show ``actor_user_id`` who the application is, from now on (spec EPIC-07 §4.6): an
    ``identity_revealed`` event, the first time only. 404 outside the scope, 422 for a campaign
    that isn't blind."""
    check_scope(db, scope)
    application = await _require_application_v2(db, scope, application_id)
    campaign = await _require_campaign(db, scope, application.campaign_id)
    if not campaign.blind_review:
        raise InvalidInputError("This campaign doesn't use blind review")
    revealed = await repository.revealed_applications(db, actor_user_id, [application.id])
    if not revealed:
        repository.add_events(
            db,
            [
                {
                    "agency_id": application.agency_id,
                    "application_id": application.id,
                    "kind": EVENT_IDENTITY_REVEALED,
                    "actor_user_id": actor_user_id,
                    "ai_category": application.category,
                    "detail": {},
                }
            ],
        )
        await repository.commit(db)
        logger.info("identity_revealed", application_id=str(application.id))
    viewer = dataclasses.replace(scope, viewer_id=actor_user_id)
    return await get_application_v2(db, viewer, application_id, profiles)
