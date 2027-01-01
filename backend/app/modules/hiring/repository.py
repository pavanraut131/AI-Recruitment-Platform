"""hiring data access: every query against the ``clients``, ``campaigns`` and ``applications``
tables.

Private to the hiring module (only ``service.py`` calls it). The async functions take the
request's ``AsyncSession``; the ones that end a unit of work commit. The ``*_sync`` functions
serve the upload pipeline's Celery tasks and the verification command, which use a synchronous
``Session``; they never commit (the caller owns the transaction).

Hiring never queries another module's tables (the ``resumes`` counts, extractions and deletes
live in ``app.modules.ingestion``).

**Tenancy (E2-03).** Every query on ``campaigns`` and ``applications`` is filtered to the agency
the session is bound to (:func:`_campaigns_of` / :func:`_applications_of`, through
``app.platform.tenancy.tenant_filter``), and raises ``TenantNotBound`` on an unbound session. The
caller sets ``agency_id`` on what it inserts (``service._new_campaign``,
``service.upsert_application``) from the same binding. The verification reads at the end read
**every agency** on purpose (an operator command: an unbound session as the owner role, which
row-level security lets see every agency, ``app.platform.maintenance``).

**Client scoping (E2-06, spec §5.3).** The functions that take an ``AccessScope`` also keep to
its clients: campaigns by ``client_id`` (:func:`_campaigns_in`), applications through their
campaign (:func:`_applications_in`, a subquery on ``campaigns``), clients by id. With every
client in scope (owners, admins, unlimited memberships) the clause is the agency filter alone, so
their queries are unchanged.
"""

import uuid
from collections.abc import Sequence
from datetime import date, datetime
from typing import Any, cast

from sqlalchemy import (
    ColumnElement,
    Date,
    Row,
    Select,
    Table,
    Text,
    and_,
    any_,
    case,
    column,
    exists,
    func,
    literal,
    or_,
    select,
    text,
    tuple_,
    union_all,
)
from sqlalchemy import (
    cast as sql_cast,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from app.modules.hiring.models import (
    Application,
    ApplicationAssessment,
    ApplicationEvent,
    Campaign,
    CampaignBrief,
    Client,
)
from app.platform import backfill
from app.platform.sql import LIKE_ESCAPE, escape_like, uuid_array
from app.platform.tenancy import AccessScope, AnySession, tenant_filter


def _campaigns_of(db: AnySession) -> ColumnElement[bool]:
    """Campaigns of the session's agency."""
    return tenant_filter(db, Campaign.agency_id)


def _briefs_of(db: AnySession) -> ColumnElement[bool]:
    """Campaign briefs of the session's agency."""
    return tenant_filter(db, CampaignBrief.agency_id)


def _applications_of(db: AnySession) -> ColumnElement[bool]:
    """Applications of the session's agency."""
    return tenant_filter(db, Application.agency_id)


def effective_category() -> ColumnElement[str | None]:
    """What people work with (spec EPIC-07 §9.2): a person's category where there is one, else
    the AI's. What measures the AI (Second look, disagreement) reads ``category`` itself."""
    return func.coalesce(Application.reviewer_category, Application.category)


def _clients_in(db: AnySession, scope: AccessScope) -> ColumnElement[bool]:
    """Clients of the session's agency in ``scope``."""
    clause = tenant_filter(db, Client.agency_id)
    if scope.client_ids is None:
        return clause
    return and_(clause, Client.id == any_(uuid_array(scope.client_ids)))


def _campaigns_in(db: AnySession, scope: AccessScope) -> ColumnElement[bool]:
    """Campaigns of the session's agency run for a client in ``scope``."""
    clause = _campaigns_of(db)
    if scope.client_ids is None:
        return clause
    return and_(clause, Campaign.client_id == any_(uuid_array(scope.client_ids)))


def _applications_in(db: AnySession, scope: AccessScope) -> ColumnElement[bool]:
    """Applications of the session's agency to a campaign in ``scope``."""
    clause = _applications_of(db)
    if scope.client_ids is None:
        return clause
    visible = select(Campaign.id).where(_campaigns_in(db, scope))
    return and_(clause, Application.campaign_id.in_(visible))


# ── Clients ───────────────────────────────────────────────────
async def find_clients(
    db: AsyncSession,
    scope: AccessScope,
    statuses: Sequence[str],
    q: str | None,
    *,
    offset: int,
    limit: int,
) -> tuple[Sequence[Client], int]:
    """A page of the clients in ``scope`` (any of ``statuses``; ``q`` contained in the name,
    case-insensitive, wildcards literal), by name (ignoring case, ties by id), and how many
    match: two queries."""
    clauses = [_clients_in(db, scope)]
    if statuses:
        clauses.append(Client.status.in_(list(statuses)))
    if q:
        clauses.append(Client.name.ilike(f"%{escape_like(q)}%", escape=LIKE_ESCAPE))
    total = await db.scalar(select(func.count(Client.id)).where(*clauses))
    result = await db.execute(
        select(Client)
        .where(*clauses)
        .order_by(func.lower(Client.name), Client.id)
        .offset(offset)
        .limit(limit)
    )
    return result.scalars().all(), total or 0


async def get_client(db: AsyncSession, scope: AccessScope, client_id: uuid.UUID) -> Client | None:
    result = await db.execute(select(Client).where(Client.id == client_id, _clients_in(db, scope)))
    return result.scalar_one_or_none()


async def client_named(
    db: AsyncSession, name: str, *, other_than: uuid.UUID | None = None
) -> Client | None:
    """The agency's client with this name, ignoring case (any status, any scope: names are
    unique per agency), other than ``other_than``."""
    query = select(Client).where(
        func.lower(Client.name) == name.lower(), tenant_filter(db, Client.agency_id)
    )
    if other_than is not None:
        query = query.where(Client.id != other_than)
    result = await db.execute(query)
    return result.scalars().first()


class DuplicateClientName(Exception):
    """``uq_clients_agency_id_lower_name``: another client of the agency has the name."""


async def flush_client(db: AsyncSession, client: Client) -> None:
    """Add (if new) and flush ``client`` in a savepoint: a name taken meanwhile (the unique
    index) raises :class:`DuplicateClientName` and leaves the transaction usable. The caller
    commits."""
    try:
        async with db.begin_nested():
            db.add(client)
            await db.flush()
    except IntegrityError as exc:
        if "uq_clients_agency_id_lower_name" in str(exc.orig):
            raise DuplicateClientName() from exc
        raise
    await db.refresh(client)


async def default_client(db: AsyncSession, scope: AccessScope) -> Client | None:
    """The oldest active client in ``scope`` (ties by id), or ``None``."""
    result = await db.execute(
        select(Client)
        .where(Client.status == "active", _clients_in(db, scope))
        .order_by(Client.created_at, Client.id)
        .limit(1)
    )
    return result.scalar_one_or_none()


async def count_clients(db: AsyncSession) -> int:
    """Every client of the agency, in any status."""
    total = await db.scalar(
        select(func.count(Client.id)).where(tenant_filter(db, Client.agency_id))
    )
    return total or 0


async def campaign_ids_in(db: AsyncSession, scope: AccessScope) -> list[uuid.UUID]:
    """The id of every campaign in ``scope`` (unordered)."""
    result = await db.execute(select(Campaign.id).where(_campaigns_in(db, scope)))
    return list(result.scalars())


# ── Campaigns ─────────────────────────────────────────────────
async def add_campaign(db: AsyncSession, campaign: Campaign) -> Campaign:
    db.add(campaign)
    await db.commit()
    await db.refresh(campaign)
    return campaign


async def get_campaign(
    db: AsyncSession, scope: AccessScope, campaign_id: uuid.UUID
) -> Campaign | None:
    result = await db.execute(
        select(Campaign).where(Campaign.id == campaign_id, _campaigns_in(db, scope))
    )
    return result.scalar_one_or_none()


async def clients_by_ids(
    db: AsyncSession, scope: AccessScope, client_ids: Sequence[uuid.UUID]
) -> Sequence[Client]:
    """The clients in ``scope`` with these ids (any status), by name."""
    if not client_ids:
        return []
    result = await db.execute(
        select(Client)
        .where(Client.id == any_(uuid_array(client_ids)), _clients_in(db, scope))
        .order_by(func.lower(Client.name), Client.id)
    )
    return result.scalars().all()


async def delete_campaign(db: AsyncSession, campaign: Campaign) -> None:
    """Delete the campaign and flush; its applications go with it in the database
    (``applications.campaign_id ON DELETE CASCADE``). The caller commits."""
    await db.delete(campaign)
    await db.flush()


async def campaign_status_counts(db: AsyncSession, scope: AccessScope) -> dict[str, int]:
    result = await db.execute(
        select(Campaign.status, func.count(Campaign.id))
        .where(_campaigns_in(db, scope))
        .group_by(Campaign.status)
    )
    return {status: count for status, count in result.tuples()}


async def campaign_resume_ids(db: AsyncSession, campaign_id: uuid.UUID) -> list[uuid.UUID]:
    """The current resume of each of the campaign's applications, oldest application first."""
    result = await db.execute(
        select(Application.resume_id)
        .where(Application.campaign_id == campaign_id, _applications_of(db))
        .order_by(Application.created_at, Application.id)
    )
    return list(result.scalars())


async def delete_application(db: AsyncSession, application: Application) -> None:
    """Mark the application for deletion. The caller flushes or commits."""
    await db.delete(application)


async def flush(db: AsyncSession) -> None:
    await db.flush()


async def commit(db: AsyncSession) -> None:
    await db.commit()


async def commit_and_refresh(db: AsyncSession, row: Client | Campaign | Application) -> None:
    await db.commit()
    await db.refresh(row)


# ── /api/v2 (E1-02) ───────────────────────────────────────────
async def find_campaigns(
    db: AsyncSession,
    scope: AccessScope,
    filters: Sequence[ColumnElement[bool]],
    *,
    offset: int,
    limit: int,
) -> tuple[Sequence[Campaign], int]:
    """A page of the campaigns in ``scope`` matching ``filters``, newest first (ties by id), and
    how many match in all (two queries)."""
    clauses = [_campaigns_in(db, scope), *filters]
    total = await db.scalar(select(func.count(Campaign.id)).where(*clauses))
    result = await db.execute(
        select(Campaign)
        .where(*clauses)
        .order_by(Campaign.created_at.desc(), Campaign.id)
        .offset(offset)
        .limit(limit)
    )
    return result.scalars().all(), total or 0


async def recently_updated_campaigns(
    db: AsyncSession, scope: AccessScope, status: str, limit: int
) -> Sequence[Campaign]:
    result = await db.execute(
        select(Campaign)
        .where(Campaign.status == status, _campaigns_in(db, scope))
        .order_by(Campaign.updated_at.desc(), Campaign.id)
        .limit(limit)
    )
    return result.scalars().all()


async def campaigns_by_id(
    db: AsyncSession, scope: AccessScope, ids: Sequence[uuid.UUID]
) -> Sequence[Campaign]:
    if not ids:
        return []
    result = await db.execute(
        select(Campaign).where(Campaign.id == any_(uuid_array(ids)), _campaigns_in(db, scope))
    )
    return result.scalars().all()


ApplicationTallyRow = tuple[uuid.UUID, str | None, int, int, datetime | None]


async def application_tallies(
    db: AsyncSession, campaign_ids: Sequence[uuid.UUID], strong_category: str
) -> list[ApplicationTallyRow]:
    """``(campaign_id, pipeline_stage, applications, strong matches, latest updated_at)`` per
    campaign and stage, for the campaigns among ``campaign_ids`` that have applications (one
    grouped query)."""
    if not campaign_ids:
        return []
    result = await db.execute(
        select(
            Application.campaign_id,
            Application.pipeline_stage,
            func.count(Application.id),
            func.count(Application.id).filter(effective_category() == strong_category),
            func.max(Application.updated_at),
        )
        .where(Application.campaign_id == any_(uuid_array(campaign_ids)), _applications_of(db))
        .group_by(Application.campaign_id, Application.pipeline_stage)
    )
    return [(cid, stage, n, strong, latest) for cid, stage, n, strong, latest in result.tuples()]


async def category_score_rows(
    db: AsyncSession, scope: AccessScope, campaign_id: uuid.UUID | None = None
) -> list[tuple[str | None, int, int, float | None]]:
    """``(category, applications, scored applications, sum of scores)`` per category, for one
    campaign or (``None``) every campaign in ``scope``."""
    category = effective_category()
    query = select(
        category,
        func.count(Application.id),
        func.count(Application.score),
        func.sum(Application.score),
    ).where(_applications_in(db, scope))
    if campaign_id is not None:
        query = query.where(Application.campaign_id == campaign_id)
    result = await db.execute(query.group_by(category))
    return [(category, n, scored, total) for category, n, scored, total in result.tuples()]


async def stage_counts(
    db: AsyncSession, scope: AccessScope, campaign_id: uuid.UUID | None = None
) -> dict[str | None, int]:
    query = select(Application.pipeline_stage, func.count(Application.id)).where(
        _applications_in(db, scope)
    )
    if campaign_id is not None:
        query = query.where(Application.campaign_id == campaign_id)
    result = await db.execute(query.group_by(Application.pipeline_stage))
    return {stage: count for stage, count in result.tuples()}


async def score_buckets(db: AsyncSession, campaign_id: uuid.UUID) -> dict[int, int]:
    """``bucket -> applications`` for the scored applications, bucket ``floor(score / 10)``
    capped to 0..9 (a score of 100 is in bucket 9)."""
    bucket = func.least(func.greatest(func.floor(Application.score / 10), 0), 9).label("bucket")
    result = await db.execute(
        select(bucket, func.count(Application.id))
        .where(
            Application.campaign_id == campaign_id,
            Application.score.is_not(None),
            _applications_of(db),
        )
        .group_by(bucket)
    )
    return {int(b): count for b, count in result.tuples()}


async def count_where(db: AsyncSession, filters: Sequence[ColumnElement[bool]]) -> int:
    total = await db.scalar(
        select(func.count(Application.id)).where(_applications_of(db), *filters)
    )
    return total or 0


async def page_of_applications(
    db: AsyncSession,
    filters: Sequence[ColumnElement[bool]],
    order: Sequence[ColumnElement[Any]],
    *,
    offset: int | None = None,
    limit: int | None = None,
) -> Sequence[Application]:
    query = select(Application).where(_applications_of(db), *filters).order_by(*order)
    if offset is not None:
        query = query.offset(offset)
    if limit is not None:
        query = query.limit(limit)
    result = await db.execute(query)
    return result.scalars().all()


async def application_resume_pairs(
    db: AsyncSession, filters: Sequence[ColumnElement[bool]]
) -> list[tuple[uuid.UUID, uuid.UUID]]:
    """``(id, resume_id)`` of every application matching ``filters`` (unordered)."""
    result = await db.execute(
        select(Application.id, Application.resume_id).where(_applications_of(db), *filters)
    )
    return [(application_id, resume_id) for application_id, resume_id in result.tuples()]


async def applications_by_id(db: AsyncSession, ids: Sequence[uuid.UUID]) -> Sequence[Application]:
    """The applications with these ids (unordered; unknown ids are left out)."""
    if not ids:
        return []
    result = await db.execute(
        select(Application).where(Application.id == any_(uuid_array(ids)), _applications_of(db))
    )
    return result.scalars().all()


async def get_application_by_id(
    db: AsyncSession, scope: AccessScope, application_id: uuid.UUID
) -> Application | None:
    """The application with this id in ``scope``, or ``None``."""
    result = await db.execute(
        select(Application).where(Application.id == application_id, _applications_in(db, scope))
    )
    return result.scalar_one_or_none()


async def lock_campaign_applications(
    db: AsyncSession, campaign_id: uuid.UUID, ids: Sequence[uuid.UUID]
) -> Sequence[Application]:
    """The campaign's applications among ``ids`` (own ids only), locked in id order (a fixed
    order, so two bulk requests over overlapping applications cannot deadlock)."""
    if not ids:
        return []
    result = await db.execute(
        select(Application)
        .where(
            Application.campaign_id == campaign_id,
            Application.id == any_(uuid_array(ids)),
            _applications_of(db),
        )
        .order_by(Application.id)
        .with_for_update()
    )
    return result.scalars().all()


async def applications_of_person(
    db: AsyncSession, scope: AccessScope, person_id: uuid.UUID
) -> list[tuple[Application, Campaign]]:
    """The Person's applications to campaigns in ``scope``, with their campaigns, newest
    application first (ties by id)."""
    result = await db.execute(
        select(Application, Campaign)
        .join(Campaign, Campaign.id == Application.campaign_id)
        .where(Application.person_id == person_id, _applications_of(db), _campaigns_in(db, scope))
        .order_by(Application.created_at.desc(), Application.id)
    )
    return [(application, campaign) for application, campaign in result.tuples()]


async def person_activity(
    db: AsyncSession, scope: AccessScope, person_ids: Sequence[uuid.UUID]
) -> dict[uuid.UUID, tuple[int, datetime | None]]:
    """``person_id -> (applications, latest resume upload)`` for the people among ``person_ids``
    that have applications to campaigns in ``scope``. An application whose upload time is
    unknown counts with its ``created_at``."""
    if not person_ids:
        return {}
    result = await db.execute(
        select(
            Application.person_id,
            func.count(Application.id),
            func.max(func.coalesce(Application.resume_uploaded_at, Application.created_at)),
        )
        .where(Application.person_id == any_(uuid_array(person_ids)), _applications_in(db, scope))
        .group_by(Application.person_id)
    )
    return {pid: (count, latest) for pid, count, latest in result.tuples()}


async def recent_applications_in_category(
    db: AsyncSession, scope: AccessScope, category: str, campaign_status: str, limit: int
) -> list[tuple[Application, Campaign]]:
    """The newest applications in ``category`` to campaigns in ``scope`` with
    ``campaign_status`` (ties by id), with their campaigns."""
    result = await db.execute(
        select(Application, Campaign)
        .join(Campaign, Campaign.id == Application.campaign_id)
        .where(
            effective_category() == category,
            Campaign.status == campaign_status,
            _applications_of(db),
            _campaigns_in(db, scope),
        )
        .order_by(Application.created_at.desc(), Application.id)
        .limit(limit)
    )
    return [(application, campaign) for application, campaign in result.tuples()]


# ── Home (H1, docs/specs/HOME-v2.md §3) ──────────────────────
def _in_open_campaigns(
    db: AnySession, scope: AccessScope, status: str
) -> list[ColumnElement[bool]]:
    """Applications of the session's agency joined to their campaign, which has ``status`` and
    is in ``scope`` (the caller joins ``Campaign``)."""
    return [Campaign.status == status, _applications_of(db), _campaigns_in(db, scope)]


async def review_queue(
    db: AsyncSession,
    scope: AccessScope,
    *,
    categories: Sequence[str],
    first_category: str,
    campaign_status: str,
    limit: int,
) -> tuple[list[tuple[Application, Campaign]], int]:
    """The applications without a stage in ``categories`` to campaigns in ``scope`` with
    ``campaign_status``, with their campaigns (and clients): ``first_category`` first, then by
    score (highest first, unscored last), newest first, ties by id; the first ``limit`` and how
    many there are in all (one query: the total is a window count over the matching rows)."""
    total = func.count().over().label("total")
    result = await db.execute(
        select(Application, Campaign, total)
        .join(Campaign, Campaign.id == Application.campaign_id)
        .where(
            Application.pipeline_stage.is_(None),
            effective_category().in_(list(categories)),
            *_in_open_campaigns(db, scope, campaign_status),
        )
        .order_by(
            case((effective_category() == first_category, 0), else_=1),
            Application.score.desc().nullslast(),
            Application.created_at.desc(),
            Application.id,
        )
        .limit(limit)
    )
    rows = result.tuples().all()
    return [(a, c) for a, c, _ in rows], (rows[0][2] if rows else 0)


async def stages_entered_before(
    db: AsyncSession,
    scope: AccessScope,
    *,
    stages: Sequence[str],
    before: datetime,
    campaign_status: str,
) -> list[tuple[uuid.UUID, str, str, str, int]]:
    """``(campaign id, title, status, stage, applications)`` per campaign in ``scope`` with
    ``campaign_status`` and stage among ``stages``: the applications that entered that stage
    at or before ``before`` (one grouped query)."""
    result = await db.execute(
        select(
            Campaign.id,
            Campaign.title,
            Campaign.status,
            Application.pipeline_stage,
            func.count(Application.id),
        )
        .join(Campaign, Campaign.id == Application.campaign_id)
        .where(
            Application.pipeline_stage.in_(list(stages)),
            Application.stage_changed_at <= before,
            *_in_open_campaigns(db, scope, campaign_status),
        )
        .group_by(Campaign.id, Campaign.title, Campaign.status, Application.pipeline_stage)
    )
    # The stage is never NULL here (it is one of ``stages``).
    return [(cid, title, status, str(stage), n) for cid, title, status, stage, n in result.tuples()]


async def oldest_in_stage(
    db: AsyncSession, scope: AccessScope, *, stage: str, before: datetime, campaign_status: str
) -> tuple[tuple[Application, Campaign] | None, int]:
    """The application of a campaign in ``scope`` with ``campaign_status`` that has been in
    ``stage`` longest, if it entered it at or before ``before``, with its campaign; and how many
    such applications there are (one query)."""
    total = func.count().over().label("total")
    result = await db.execute(
        select(Application, Campaign, total)
        .join(Campaign, Campaign.id == Application.campaign_id)
        .where(
            Application.pipeline_stage == stage,
            Application.stage_changed_at <= before,
            *_in_open_campaigns(db, scope, campaign_status),
        )
        .order_by(Application.stage_changed_at, Application.id)
        .limit(1)
    )
    row = result.tuples().first()
    if row is None:
        return None, 0
    application, campaign, count = row
    return (application, campaign), count


async def campaigns_unchanged_since(
    db: AsyncSession, scope: AccessScope, *, status: str, since: datetime
) -> list[tuple[uuid.UUID, str, str, datetime]]:
    """``(id, title, status, latest change)`` of the campaigns in ``scope`` with ``status``
    whose own row and applications have not changed after ``since`` (the latest change is the
    later of the campaign's ``updated_at`` and its applications'); oldest change first, ties by
    id (one grouped query). Their resumes are ingestion's to check."""
    latest = func.greatest(
        Campaign.updated_at, func.coalesce(func.max(Application.updated_at), Campaign.updated_at)
    )
    result = await db.execute(
        select(Campaign.id, Campaign.title, Campaign.status, latest)
        .outerjoin(
            Application,
            and_(Application.campaign_id == Campaign.id, _applications_of(db)),
        )
        .where(Campaign.status == status, _campaigns_in(db, scope))
        .group_by(Campaign.id)
        .having(latest <= since)
        .order_by(latest, Campaign.id)
    )
    return [(cid, title, st, changed) for cid, title, st, changed in result.tuples()]


async def created_per_day(
    db: AsyncSession, scope: AccessScope, *, category: str, since: datetime, until: datetime
) -> dict[date, int]:
    """``UTC date -> applications`` in ``category`` to campaigns in ``scope`` created in
    ``[since, until)`` (one grouped query)."""
    day = func.timezone("UTC", Application.created_at).cast(Date).label("day")
    result = await db.execute(
        select(day, func.count(Application.id))
        .where(
            effective_category() == category,
            Application.created_at >= since,
            Application.created_at < until,
            _applications_in(db, scope),
        )
        .group_by(day)
    )
    return {d: n for d, n in result.tuples()}


async def clients_and_campaigns_exist(db: AsyncSession, scope: AccessScope) -> tuple[bool, bool]:
    """Whether ``scope`` has a client, and a campaign (any status; one query)."""
    result = await db.execute(
        select(
            exists().where(_clients_in(db, scope)),
            exists().where(_campaigns_in(db, scope)),
        )
    )
    client, campaign = result.tuples().one()
    return bool(client), bool(campaign)


async def application_ids_of(
    db: AsyncSession, scope: AccessScope, owners: Sequence[tuple[uuid.UUID, uuid.UUID]]
) -> dict[tuple[uuid.UUID, uuid.UUID], uuid.UUID]:
    """``(campaign_id, person_id) -> application id`` for the pairs that have an application to
    a campaign in ``scope``."""
    if not owners:
        return {}
    result = await db.execute(
        select(Application.campaign_id, Application.person_id, Application.id).where(
            tuple_(Application.campaign_id, Application.person_id).in_(list(owners)),
            _applications_in(db, scope),
        )
    )
    return {(cid, pid): application_id for cid, pid, application_id in result.tuples()}


# ── Campaign briefs (E7-02) ───────────────────────────────────
def _latest_brief() -> Select[tuple[CampaignBrief]]:
    return select(CampaignBrief).order_by(CampaignBrief.version.desc()).limit(1)


async def latest_brief(db: AsyncSession, campaign_id: uuid.UUID) -> CampaignBrief | None:
    """The campaign's newest brief version, or ``None``."""
    query = _latest_brief().where(CampaignBrief.campaign_id == campaign_id, _briefs_of(db))
    return (await db.execute(query)).scalar_one_or_none()


def latest_brief_sync(db: Session, campaign_id: uuid.UUID) -> CampaignBrief | None:
    query = _latest_brief().where(CampaignBrief.campaign_id == campaign_id, _briefs_of(db))
    return db.execute(query).scalar_one_or_none()


def lock_campaign_briefs_sync(db: Session, campaign_id: uuid.UUID) -> None:
    """Serialise the brief tasks of one campaign until the transaction ends: a second reader
    waits, then finds the version the first stored (spec EPIC-07 §5.2)."""
    db.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
        {"key": f"campaign_brief:{campaign_id}"},
    )


def add_brief_sync(db: Session, values: dict[str, Any]) -> CampaignBrief:
    """Insert a brief version (its number given) and flush; the caller commits."""
    brief = CampaignBrief(**values)
    db.add(brief)
    db.flush()
    return brief


def agency_campaigns_sync(db: Session) -> Sequence[Campaign]:
    """The session's agency's campaigns, for the backfill to check each one's brief."""
    return db.execute(select(Campaign).where(_campaigns_of(db))).scalars().all()


# ── Upload pipeline (sync, Celery tasks) ──────────────────────
def get_campaign_sync(db: Session, campaign_id: uuid.UUID) -> Campaign | None:
    return db.execute(
        select(Campaign).where(Campaign.id == campaign_id, _campaigns_of(db))
    ).scalar_one_or_none()


def campaign_person_ids_sync(db: Session, campaign_id: uuid.UUID) -> set[uuid.UUID]:
    rows = db.execute(
        select(Application.person_id).where(
            Application.campaign_id == campaign_id, tenant_filter(db, Application.agency_id)
        )
    ).scalars()
    return set(rows)


# Columns the pipeline owns on an application: the resume it holds and that resume's scoring.
# The recruiter's columns (pipeline_stage, notes) are deliberately not here.
APPLICATION_PIPELINE_COLUMNS = (
    "resume_id",
    "resume_uploaded_at",
    "assessment_id",
    "score",
    "score_breakdown",
    "category",
    "summary",
    "strengths",
    "weaknesses",
    "missing_skills",
    "recommendation",
)


def insert_application_if_absent_sync(db: Session, values: dict[str, Any]) -> Application:
    """``INSERT … ON CONFLICT (campaign_id, person_id) DO NOTHING`` one application; returns
    the row stored for the pair, inserted now or already there."""
    db.execute(
        pg_insert(Application)
        .values(**values)
        .on_conflict_do_nothing(constraint="uq_applications_campaign_id_person_id")
    )
    return db.execute(
        select(Application)
        .where(
            Application.campaign_id == values["campaign_id"],
            Application.person_id == values["person_id"],
            tenant_filter(db, Application.agency_id),
        )
        .execution_options(populate_existing=True)
    ).scalar_one()


def upsert_application_sync(db: Session, values: dict[str, Any]) -> Application:
    """``INSERT … ON CONFLICT (campaign_id, person_id) DO UPDATE`` one application.

    ``values`` holds ``id``, ``agency_id`` (the session's agency), ``campaign_id``, ``person_id`` and every column in
    :data:`APPLICATION_PIPELINE_COLUMNS`. On a conflict the pipeline columns are replaced only
    when the incoming resume is not older than the stored one, comparing ``(resume_uploaded_at,
    resume_id)`` as a tuple; a stored row whose upload time is unknown (``NULL``) always counts
    as older. The row's ``id``, ``agency_id``, ``created_at`` and recruiter columns never change
    (a row from before E2-01 keeps ``agency_id`` NULL until the E2-02 backfill). Returns the row
    as stored after the statement, whether or not it changed.
    """
    stmt = pg_insert(Application).values(**values)
    excluded = stmt.excluded
    stmt = stmt.on_conflict_do_update(
        constraint="uq_applications_campaign_id_person_id",
        set_={
            **{name: excluded[name] for name in APPLICATION_PIPELINE_COLUMNS},
            "updated_at": func.now(),
        },
        where=or_(
            Application.resume_uploaded_at.is_(None),
            tuple_(excluded.resume_uploaded_at, excluded.resume_id)
            >= tuple_(Application.resume_uploaded_at, Application.resume_id),
        ),
    )
    db.execute(stmt)
    return db.execute(
        select(Application)
        .where(
            Application.campaign_id == values["campaign_id"],
            Application.person_id == values["person_id"],
            _applications_of(db),
        )
        .execution_options(populate_existing=True)
    ).scalar_one()


# ── Assessments and events (E7-03, spec EPIC-07 §8.1) ──
def _assessments_of(db: AnySession) -> ColumnElement[bool]:
    return tenant_filter(db, ApplicationAssessment.agency_id)


def add_assessment_sync(db: Session, values: dict[str, Any]) -> ApplicationAssessment:
    """Insert one assessment and flush (the caller commits)."""
    row = ApplicationAssessment(**values)
    db.add(row)
    db.flush()
    return row


def get_application_sync(db: Session, application_id: uuid.UUID) -> Application | None:
    return db.execute(
        select(Application).where(Application.id == application_id, _applications_of(db))
    ).scalar_one_or_none()


async def get_assessment(
    db: AsyncSession, assessment_id: uuid.UUID
) -> tuple[ApplicationAssessment, CampaignBrief] | None:
    """The assessment and the brief version it judged, or ``None``."""
    row = (
        await db.execute(
            select(ApplicationAssessment, CampaignBrief)
            .join(
                CampaignBrief,
                and_(
                    CampaignBrief.agency_id == ApplicationAssessment.agency_id,
                    CampaignBrief.id == ApplicationAssessment.brief_id,
                ),
            )
            .where(ApplicationAssessment.id == assessment_id, _assessments_of(db))
        )
    ).first()
    return (row[0], row[1]) if row else None


async def latest_brief_version(db: AsyncSession, campaign_id: uuid.UUID) -> int | None:
    return cast(
        int | None,
        (
            await db.execute(
                select(func.max(CampaignBrief.version)).where(
                    CampaignBrief.campaign_id == campaign_id, _briefs_of(db)
                )
            )
        ).scalar_one(),
    )


async def rescore_candidates(
    db: AsyncSession, campaign_id: uuid.UUID, ids: Sequence[uuid.UUID] | None
) -> list[uuid.UUID]:
    """The campaign's applications to rescore: those of ``ids``, or, without ids, every one
    with a score made before E7-03 (``assessment_id`` NULL and a score) or against a brief
    version older than the campaign's newest. In id order."""
    latest = (
        select(func.max(CampaignBrief.version))
        .where(CampaignBrief.campaign_id == campaign_id, _briefs_of(db))
        .scalar_subquery()
    )
    query = select(Application.id).where(
        Application.campaign_id == campaign_id, _applications_of(db)
    )
    if ids is not None:
        query = query.where(Application.id == any_(uuid_array(ids)))
    else:
        scored_version = (
            select(CampaignBrief.version)
            .join(
                ApplicationAssessment,
                and_(
                    ApplicationAssessment.agency_id == CampaignBrief.agency_id,
                    ApplicationAssessment.brief_id == CampaignBrief.id,
                ),
            )
            .where(
                ApplicationAssessment.agency_id == Application.agency_id,
                ApplicationAssessment.id == Application.assessment_id,
            )
            .scalar_subquery()
        )
        query = query.where(
            or_(
                and_(Application.assessment_id.is_(None), Application.score.is_not(None)),
                scored_version < latest,
            )
        )
    return list((await db.execute(query.order_by(Application.id))).scalars())


async def application_categories(
    db: AsyncSession, ids: Sequence[uuid.UUID]
) -> dict[uuid.UUID, str | None]:
    """The AI category of each of these applications."""
    if not ids:
        return {}
    rows = await db.execute(
        select(Application.id, Application.category).where(
            Application.id == any_(uuid_array(ids)), _applications_of(db)
        )
    )
    return {application_id: category for application_id, category in rows.tuples()}


def add_events(db: AnySession, rows: Sequence[dict[str, Any]]) -> None:
    """Add application events to the session (the caller flushes or commits)."""
    db.add_all(ApplicationEvent(**row) for row in rows)


# ── The review's filters (E7-05, spec EPIC-07 §4.3, §7.3) ──
# Not decided yet (§9.4): a decision is a move to phone_call or later, or to rejected_manual.
UNDECIDED_STAGES = ("sourced", "screened")
SECOND_LOOK_CATEGORIES = ("weak_match", "low_match")


def undecided() -> ColumnElement[bool]:
    """Applications nobody has decided on yet: no stage, sourced or screened."""
    return or_(
        Application.pipeline_stage.is_(None),
        Application.pipeline_stage.in_(UNDECIDED_STAGES),
    )


def _must_haves_with(verdict: str) -> Any:
    """How many must-haves of the (correlated) assessment have ``verdict``."""
    element = (
        func.jsonb_array_elements(ApplicationAssessment.verdicts)
        .table_valued(column("value", JSONB))
        .alias("verdict")
    )
    return (
        select(func.count())
        .select_from(element)
        .where(
            element.c.value["must_have"].as_boolean(),
            element.c.value["verdict"].astext == verdict,
        )
        .scalar_subquery()
    )


def second_look() -> ColumnElement[bool]:
    """Undecided weak and low matches (the AI's category) whose current assessment misses
    exactly one must-have, or has a must-have without evidence. Older scores have no verdicts,
    so they are never here."""
    assessed = select(ApplicationAssessment.id).where(
        ApplicationAssessment.agency_id == Application.agency_id,
        ApplicationAssessment.id == Application.assessment_id,
        or_(_must_haves_with("missing") == 1, _must_haves_with("unverified") > 0),
    )
    return and_(
        Application.category.in_(SECOND_LOOK_CATEGORIES),
        undecided(),
        exists(assessed),
    )


def without_event(kind: str) -> ColumnElement[bool]:
    """Applications with no event of ``kind``."""
    found = select(ApplicationEvent.id).where(
        ApplicationEvent.agency_id == Application.agency_id,
        ApplicationEvent.application_id == Application.id,
        ApplicationEvent.kind == kind,
    )
    return ~exists(found)


async def undecided_with_resumes(
    db: AsyncSession,
    scope: AccessScope,
    resume_ids: Sequence[uuid.UUID],
    *,
    campaign_status: str,
    without: str,
) -> list[tuple[uuid.UUID, str, str, int]]:
    """``(campaign id, title, status, applications)`` per campaign in ``scope`` with
    ``campaign_status``: its undecided applications whose resume is one of ``resume_ids`` and
    that have no event of ``without`` (Home's flagged candidates; one grouped query)."""
    result = await db.execute(
        select(Campaign.id, Campaign.title, Campaign.status, func.count(Application.id))
        .join(Campaign, Campaign.id == Application.campaign_id)
        .where(
            Application.resume_id == any_(uuid_array(resume_ids)),
            undecided(),
            without_event(without),
            *_in_open_campaigns(db, scope, campaign_status),
        )
        .group_by(Campaign.id, Campaign.title, Campaign.status)
    )
    return list(result.tuples())


async def resumes_of(db: AsyncSession, ids: Sequence[uuid.UUID]) -> dict[uuid.UUID, uuid.UUID]:
    """The resume of each of these applications."""
    if not ids:
        return {}
    rows = await db.execute(
        select(Application.id, Application.resume_id).where(
            Application.id == any_(uuid_array(ids)), _applications_of(db)
        )
    )
    return {application_id: resume_id for application_id, resume_id in rows.tuples()}


async def has_event(db: AsyncSession, application_id: uuid.UUID, kind: str) -> bool:
    """Whether the application has an event of ``kind``."""
    found = select(ApplicationEvent.id).where(
        ApplicationEvent.application_id == application_id,
        ApplicationEvent.kind == kind,
        tenant_filter(db, ApplicationEvent.agency_id),
    )
    return bool((await db.execute(select(exists(found)))).scalar_one())


# ── Verification (sync, ``app.modules.ingestion.verify_people_applications``) ──
# Every agency on purpose: an operator command checks all rows (unbound owner session).
def application_refs_sync(db: Session) -> Sequence[Row[Any]]:
    """``(id, campaign_id, person_id, resume_id, agency_id)`` of every application."""
    return db.execute(
        select(
            Application.id,
            Application.campaign_id,
            Application.person_id,
            Application.resume_id,
            Application.agency_id,
        )
    ).all()


def campaign_tenancy_sync(db: Session) -> Sequence[Row[Any]]:
    """``(id, agency_id, client_id)`` of every campaign."""
    return db.execute(select(Campaign.id, Campaign.agency_id, Campaign.client_id)).all()


def client_agencies_sync(db: Session) -> dict[uuid.UUID, uuid.UUID]:
    """``client_id -> agency_id`` of every client."""
    rows = db.execute(select(Client.id, Client.agency_id)).tuples()
    return {client_id: agency_id for client_id, agency_id in rows}


# ── Tenancy backfill (sync, ``app.modules.ingestion.backfill_tenancy``, E2-02): every agency ──
_TENANT_TABLES = {
    "campaigns": cast(Table, Campaign.__table__),
    "applications": cast(Table, Application.__table__),
}
# hiring's tenant tables, in the order the backfill fills them.
TENANCY_TABLES = tuple(_TENANT_TABLES)


def first_client_id_sync(db: Session, agency_id: uuid.UUID) -> uuid.UUID | None:
    """The agency's oldest active client (ties by id), or ``None``."""
    return db.execute(
        select(Client.id)
        .where(Client.agency_id == agency_id, Client.status == "active")
        .order_by(Client.created_at, Client.id)
        .limit(1)
    ).scalar_one_or_none()


def _missing(table: str) -> ColumnElement[bool]:
    t = _TENANT_TABLES[table]
    if table == "campaigns":
        return or_(t.c.agency_id.is_(None), t.c.client_id.is_(None))
    return t.c.agency_id.is_(None)


def fill_tenancy_batch_sync(
    db: Session,
    table: str,
    *,
    agency_id: uuid.UUID,
    client_id: uuid.UUID,
    after: uuid.UUID | None,
    limit: int,
) -> list[uuid.UUID]:
    """Give the next ``limit`` rows of ``table`` without an agency (campaigns: or without a
    client) the agency ``agency_id``; campaigns of that agency also get the client
    ``client_id``. A campaign of another agency is never given this client (it would belong to
    the wrong agency); it stays without one, for the verification to report. Returns the keys
    updated; the caller commits."""
    t = _TENANT_TABLES[table]
    values: dict[str, Any] = {"agency_id": func.coalesce(t.c.agency_id, agency_id)}
    if table == "campaigns":
        values["client_id"] = case(
            (
                and_(t.c.client_id.is_(None), func.coalesce(t.c.agency_id, agency_id) == agency_id),
                client_id,
            ),
            else_=t.c.client_id,
        )
    return backfill.update_next_batch(
        db, t, missing=_missing(table), values=values, after=after, limit=limit
    )


def count_tenancy_gaps_sync(db: Session, table: str) -> int:
    """Rows of ``table`` the backfill has still to fill."""
    return backfill.count_missing(db, _TENANT_TABLES[table], _missing(table))


def agency_census_sync(db: Session) -> dict[str, dict[uuid.UUID | None, int]]:
    """``table -> {agency_id: rows}`` for hiring's tenant tables (``None``: no agency yet)."""
    return {table: backfill.agency_census(db, _TENANT_TABLES[table]) for table in TENANCY_TABLES}


# ── Disagreement (E7-06, spec EPIC-07 §9.4) ──────────────────
# The pipeline's order up to hired; a decision is a move to phone_call or later (forward) or to
# rejected_manual. No stage ranks 0, below sourced.
PIPELINE_ORDER = ("sourced", "screened", "phone_call", "technical", "offer", "hired")
COMMITTED_STAGES = ("phone_call", "technical", "offer", "hired")
REJECTED = "rejected_manual"


def _rank(value: Any) -> ColumnElement[int]:
    """A stage column's place in :data:`PIPELINE_ORDER` (0: none, or ``rejected_manual``)."""
    order = literal(list(PIPELINE_ORDER), ARRAY(Text))
    return func.coalesce(func.array_position(order, value), 0)


def is_decision() -> ColumnElement[bool]:
    """A ``stage_changed`` event that commits to a candidate: a move to ``rejected_manual``, or
    a move forward to ``phone_call`` or later. Moving back (and restoring from
    ``rejected_manual``) is not a decision."""
    event = ApplicationEvent
    return and_(
        event.kind == "stage_changed",
        or_(
            event.to_value == REJECTED,
            and_(
                event.to_value.in_(COMMITTED_STAGES),
                event.from_value.is_distinct_from(REJECTED),
                _rank(event.to_value) > _rank(event.from_value),
            ),
        ),
    )


def disagrees() -> ColumnElement[bool]:
    """A decision against the AI's category at that moment: a weak or low match moved on, or a
    strong match marked not a fit."""
    event = ApplicationEvent
    return or_(
        and_(
            event.to_value.in_(COMMITTED_STAGES),
            event.ai_category.in_(SECOND_LOOK_CATEGORIES),
        ),
        and_(event.to_value == REJECTED, event.ai_category == "strong_match"),
    )


async def decision_counts(
    db: AsyncSession,
    scope: AccessScope,
    *,
    since: datetime,
    until: datetime,
    campaign_id: uuid.UUID | None = None,
) -> tuple[int, int]:
    """``(decisions, disagreements)`` among the stage changes in ``[since, until)`` on
    applications in ``scope`` (one query). Each event counts."""
    event = ApplicationEvent
    query = (
        select(func.count(), func.count().filter(disagrees()))
        .select_from(event)
        .join(
            Application,
            and_(
                Application.agency_id == event.agency_id,
                Application.id == event.application_id,
            ),
        )
        .where(
            is_decision(),
            event.occurred_at >= since,
            event.occurred_at < until,
            tenant_filter(db, event.agency_id),
            _applications_in(db, scope),
        )
    )
    if campaign_id is not None:
        query = query.where(Application.campaign_id == campaign_id)
    decisions, disagreements = (await db.execute(query)).tuples().one()
    return int(decisions), int(disagreements)


# ── Blind review (E7-08, spec EPIC-07 §4.6, §9.5) ──
async def blind_campaigns(db: AsyncSession, campaign_ids: Sequence[uuid.UUID]) -> set[uuid.UUID]:
    """The blind campaigns among ``campaign_ids``."""
    if not campaign_ids:
        return set()
    rows = await db.scalars(
        select(Campaign.id).where(
            Campaign.id.in_(campaign_ids), Campaign.blind_review.is_(True), _campaigns_of(db)
        )
    )
    return set(rows)


async def revealed_applications(
    db: AsyncSession, viewer_id: uuid.UUID, application_ids: Sequence[uuid.UUID]
) -> set[uuid.UUID]:
    """The applications among ``application_ids`` whose identity ``viewer_id`` has revealed."""
    if not application_ids:
        return set()
    rows = await db.scalars(
        select(ApplicationEvent.application_id)
        .where(
            ApplicationEvent.kind == "identity_revealed",
            ApplicationEvent.actor_user_id == viewer_id,
            ApplicationEvent.application_id.in_(application_ids),
            tenant_filter(db, ApplicationEvent.agency_id),
        )
        .distinct()
    )
    return set(rows)


def label_prefix(prefix: str) -> ColumnElement[bool]:
    """Applications whose id starts with ``prefix`` (a blind campaign's search by label)."""
    return sql_cast(Application.id, Text).ilike(f"{escape_like(prefix)}%", escape=LIKE_ESCAPE)


# ── The decision log (E7-07, spec EPIC-07 §4.5) ──
LOG_SCORE = "score"
"""The log's kind for an assessment; every other kind is an event's."""


def _on_application(model: Any) -> ColumnElement[bool]:
    return and_(Application.agency_id == model.agency_id, Application.id == model.application_id)


async def decision_log_keys(
    db: AsyncSession,
    scope: AccessScope,
    *,
    kinds: Sequence[str],
    campaign_id: uuid.UUID | None,
    application_id: uuid.UUID | None,
    since: datetime | None,
    until: datetime | None,
    oldest_first: bool,
    offset: int,
    limit: int,
) -> tuple[list[tuple[str, str]], int]:
    """One page of the log's entries as ``(kind, key)``: ``("score", assessment id)`` or
    ``(event kind, event id)``, newest first (or oldest), ties by kind and key; and how many
    match. ``kinds`` empty: every kind. Applications in ``scope`` only; times in
    ``[since, until)``."""
    assessment, event = ApplicationAssessment, ApplicationEvent

    def narrowed(query: Select[Any], model: Any, at: Any) -> Select[Any]:
        query = query.join(Application, _on_application(model)).where(
            tenant_filter(db, model.agency_id), _applications_in(db, scope)
        )
        if campaign_id is not None:
            query = query.where(Application.campaign_id == campaign_id)
        if application_id is not None:
            query = query.where(Application.id == application_id)
        if since is not None:
            query = query.where(at >= since)
        if until is not None:
            query = query.where(at < until)
        return query

    parts: list[Select[Any]] = []
    if not kinds or LOG_SCORE in kinds:
        parts.append(
            narrowed(
                select(
                    literal(LOG_SCORE).label("kind"),
                    sql_cast(assessment.id, Text).label("key"),
                    assessment.created_at.label("at"),
                ),
                assessment,
                assessment.created_at,
            )
        )
    event_kinds = [k for k in kinds if k != LOG_SCORE]
    if not kinds or event_kinds:
        query = narrowed(
            select(
                event.kind.label("kind"),
                sql_cast(event.id, Text).label("key"),
                event.occurred_at.label("at"),
            ),
            event,
            event.occurred_at,
        )
        if event_kinds:
            query = query.where(event.kind.in_(event_kinds))
        parts.append(query)

    entries = (parts[0] if len(parts) == 1 else union_all(*parts)).subquery()
    total = (await db.execute(select(func.count()).select_from(entries))).scalar_one()
    if oldest_first:
        order = (entries.c.at.asc(), entries.c.kind.asc(), entries.c.key.asc())
    else:
        order = (entries.c.at.desc(), entries.c.kind.desc(), entries.c.key.desc())
    rows = await db.execute(
        select(entries.c.kind, entries.c.key).order_by(*order).offset(offset).limit(limit)
    )
    return [(kind, key) for kind, key in rows.tuples()], int(total)


async def assessments_with_briefs(
    db: AsyncSession, ids: Sequence[uuid.UUID]
) -> list[tuple[ApplicationAssessment, CampaignBrief]]:
    """The assessments of ``ids`` with the brief version each judged."""
    if not ids:
        return []
    rows = await db.execute(
        select(ApplicationAssessment, CampaignBrief)
        .join(
            CampaignBrief,
            and_(
                CampaignBrief.agency_id == ApplicationAssessment.agency_id,
                CampaignBrief.id == ApplicationAssessment.brief_id,
            ),
        )
        .where(ApplicationAssessment.id.in_(ids), _assessments_of(db))
    )
    return [(a, b) for a, b in rows.tuples()]


async def events_with_decisions(
    db: AsyncSession, ids: Sequence[int]
) -> list[tuple[ApplicationEvent, bool, bool]]:
    """The events of ``ids``, each with whether it is a decision and whether that decision is
    against the AI (the rules of :func:`decision_counts`)."""
    if not ids:
        return []
    decision = is_decision()
    rows = await db.execute(
        select(ApplicationEvent, decision, and_(decision, disagrees())).where(
            ApplicationEvent.id.in_(ids), tenant_filter(db, ApplicationEvent.agency_id)
        )
    )
    return [(e, bool(d), bool(against)) for e, d, against in rows.tuples()]


async def applications_with_campaigns(
    db: AsyncSession, ids: Sequence[uuid.UUID]
) -> list[tuple[Application, Campaign]]:
    if not ids:
        return []
    rows = await db.execute(
        select(Application, Campaign)
        .join(
            Campaign,
            and_(
                Campaign.agency_id == Application.agency_id, Campaign.id == Application.campaign_id
            ),
        )
        .where(Application.id.in_(ids), _applications_of(db))
    )
    return [(a, c) for a, c in rows.tuples()]


async def latest_brief_versions(
    db: AsyncSession, campaign_ids: Sequence[uuid.UUID]
) -> dict[uuid.UUID, int]:
    """``campaign_id -> its newest brief version`` (campaigns without a brief left out)."""
    if not campaign_ids:
        return {}
    rows = await db.execute(
        select(CampaignBrief.campaign_id, func.max(CampaignBrief.version))
        .where(CampaignBrief.campaign_id.in_(campaign_ids), _briefs_of(db))
        .group_by(CampaignBrief.campaign_id)
    )
    return {cid: int(version) for cid, version in rows.tuples()}
