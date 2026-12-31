"""ingestion data access: every query against the ``resumes`` table.

Private to the ingestion module. The async functions serve the HTTP use cases (the request's
``AsyncSession``); the ``*_sync`` ones serve the Celery tasks, the verification command and the
storage check, which use a synchronous ``Session``. Only functions named ``commit`` commit; the
caller decides where a unit of work ends.

**Tenancy (E2-03).** Every query is filtered to the agency the session is bound to
(:func:`_resumes_of`, through ``app.platform.tenancy.tenant_filter``) and raises
``TenantNotBound`` on an unbound session; :func:`add` sets ``agency_id`` from the same binding.
The functions under "Every agency" serve operator commands (``reset_stuck``, the verification,
``storage_orphans``) and read all agencies on purpose, through an unbound session as the owner
role (``app.platform.maintenance``; as the application role it would see nothing).
"""

import uuid
from collections.abc import Iterable, Sequence
from datetime import date, datetime, timedelta
from typing import Any, cast

from sqlalchemy import (
    ColumnElement,
    Date,
    Row,
    Table,
    and_,
    any_,
    column,
    exists,
    func,
    or_,
    select,
    tuple_,
    update,
)
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from app.modules.ai.service import Usage
from app.modules.ingestion.models import (
    AiUsageDaily,
    Resume,
    ResumeIntegrity,
    ResumeOrigin,
    ResumeStatus,
)
from app.platform import backfill
from app.platform.sql import LIKE_ESCAPE, escape_like, uuid_array
from app.platform.tenancy import AnySession, agency_id_of, tenant_filter

FAILED_STATUSES = ("failed", "quota_exceeded")


def _resumes_of(db: AnySession) -> ColumnElement[bool]:
    """Resumes of the session's agency."""
    return tenant_filter(db, Resume.agency_id)


# ── Async (HTTP) ──────────────────────────────────────────────
async def latest_with_hash(
    db: AsyncSession, campaign_id: uuid.UUID, file_hash: str
) -> Resume | None:
    """The campaign's most recently uploaded resume with this content hash, if any."""
    result = await db.execute(
        select(Resume)
        .where(Resume.campaign_id == campaign_id, Resume.file_hash == file_hash, _resumes_of(db))
        .order_by(Resume.uploaded_at.desc())
    )
    return result.scalars().first()


def add(db: AsyncSession, resume: Resume) -> None:
    """Add a new resume to the session, in the session's agency."""
    resume.agency_id = agency_id_of(db)
    db.add(resume)


async def failed_in_campaign(db: AsyncSession, campaign_id: uuid.UUID) -> Sequence[Resume]:
    """The campaign's ``failed`` and ``quota_exceeded`` resumes (unordered)."""
    result = await db.execute(
        select(Resume).where(
            Resume.campaign_id == campaign_id,
            Resume.status.in_(list(FAILED_STATUSES)),
            _resumes_of(db),
        )
    )
    return result.scalars().all()


async def extractions(
    db: AsyncSession, resume_ids: Sequence[uuid.UUID]
) -> dict[uuid.UUID, dict[str, Any] | None]:
    """``id -> extracted`` of the resumes among ``resume_ids`` that exist (one query)."""
    if not resume_ids:
        return {}
    result = await db.execute(
        select(Resume.id, Resume.extracted).where(
            Resume.id == any_(uuid_array(resume_ids)), _resumes_of(db)
        )
    )
    return {resume_id: extracted for resume_id, extracted in result.tuples()}


async def skill_lists(db: AsyncSession, resume_ids: Sequence[uuid.UUID]) -> dict[uuid.UUID, Any]:
    """``id -> extracted['skills']`` of the resumes among ``resume_ids`` that exist."""
    if not resume_ids:
        return {}
    result = await db.execute(
        select(Resume.id, Resume.extracted["skills"]).where(
            Resume.id == any_(uuid_array(resume_ids)), _resumes_of(db)
        )
    )
    return {resume_id: skills for resume_id, skills in result.tuples()}


async def matching_extractions(
    db: AsyncSession,
    resume_ids: Sequence[uuid.UUID],
    *,
    search: str | None,
    skill: str | None,
    min_experience: float | None,
    flagged: bool = False,
) -> list[uuid.UUID]:
    """The resumes among ``resume_ids`` whose extraction matches every given filter.

    The same SQL the legacy list ran on ``candidates`` (B2), on the snapshot's fields:

    - ``search``: ``extracted->>'name'`` or ``extracted->>'email'`` contains it (``ILIKE``,
      wildcards escaped);
    - ``skill``: ``EXISTS (SELECT 1 FROM jsonb_array_elements_text(extracted->'skills') AS
      skill WHERE skill.value ILIKE :pattern)``: any one skill contains it, never the JSON text;
    - ``min_experience``: ``(extracted->>'years_of_experience')::float >= :min``; an unknown
      experience never matches;
    - ``flagged``: the resume's integrity record has a flag (E7-05, spec EPIC-07 §7.3).
    """
    if not resume_ids:
        return []
    clauses: list[ColumnElement[bool]] = [
        Resume.id == any_(uuid_array(resume_ids)),
        _resumes_of(db),
    ]
    if search:
        pattern = f"%{escape_like(search)}%"
        clauses.append(
            or_(
                Resume.extracted["name"].astext.ilike(pattern, escape=LIKE_ESCAPE),
                Resume.extracted["email"].astext.ilike(pattern, escape=LIKE_ESCAPE),
            )
        )
    if skill:
        skill_elem = (
            func.jsonb_array_elements_text(Resume.extracted["skills"])
            .table_valued(column("value"))
            .alias("skill")
        )
        clauses.append(
            exists()
            .select_from(skill_elem)
            .where(skill_elem.c.value.ilike(f"%{escape_like(skill)}%", escape=LIKE_ESCAPE))
        )
    if min_experience is not None:
        clauses.append(Resume.extracted["years_of_experience"].as_float() >= min_experience)
    if flagged:
        clauses.append(
            exists().where(
                ResumeIntegrity.agency_id == Resume.agency_id,
                ResumeIntegrity.resume_id == Resume.id,
                func.jsonb_array_length(ResumeIntegrity.flags) > 0,
            )
        )
    result = await db.execute(select(Resume.id).where(and_(*clauses)))
    return list(result.scalars())


async def delete_of_people(
    db: AsyncSession,
    resume_ids: Sequence[uuid.UUID],
    people: Sequence[tuple[uuid.UUID, uuid.UUID]],
) -> list[str]:
    """Delete the resumes with these ids and every resume of these ``(campaign_id, person_id)``
    pairs (flushed, not committed: the caller commits); returns their storage paths."""
    clauses: list[ColumnElement[bool]] = []
    if resume_ids:
        clauses.append(Resume.id == any_(uuid_array(resume_ids)))
    if people:
        clauses.append(tuple_(Resume.campaign_id, Resume.person_id).in_(people))
    if not clauses:
        return []
    return await _delete_where(db, or_(*clauses))


async def delete_for_campaign(db: AsyncSession, campaign_id: uuid.UUID) -> list[str]:
    """Delete every resume of the campaign (flushed, not committed: the caller commits); returns
    their storage paths."""
    return await _delete_where(db, Resume.campaign_id == campaign_id)


async def _delete_where(db: AsyncSession, clause: ColumnElement[bool]) -> list[str]:
    result = await db.execute(select(Resume).where(clause, _resumes_of(db)).order_by(Resume.id))
    resumes = result.scalars().all()
    paths = [resume.storage_path for resume in resumes]
    for resume in resumes:
        await db.delete(resume)
    await db.flush()
    return paths


async def commit(db: AsyncSession) -> None:
    await db.commit()


# ── /api/v2 (E1-02) ───────────────────────────────────────────
TallyRow = tuple[uuid.UUID, str, int, int, datetime | None]


async def tallies(
    db: AsyncSession, campaign_ids: Sequence[uuid.UUID] | None, recent: timedelta
) -> list[TallyRow]:
    """``(campaign_id, status, resumes, uploaded within `recent`, latest updated_at)`` per
    campaign and status, for the given campaigns or (``None``) all of them: one grouped query."""
    if campaign_ids is not None and not campaign_ids:
        return []
    query = select(
        Resume.campaign_id,
        Resume.status,
        func.count(Resume.id),
        func.count(Resume.id).filter(Resume.uploaded_at >= func.now() - recent),
        func.max(Resume.updated_at),
    ).where(_resumes_of(db))
    if campaign_ids is not None:
        query = query.where(Resume.campaign_id == any_(uuid_array(campaign_ids)))
    result = await db.execute(query.group_by(Resume.campaign_id, Resume.status))
    return [(cid, status, n, new, latest) for cid, status, n, new, latest in result.tuples()]


ActivityRow = tuple[uuid.UUID, int, datetime | None, datetime | None]


async def campaign_activity(
    db: AsyncSession, campaign_ids: Sequence[uuid.UUID] | None, failed: Sequence[str], done: str
) -> list[ActivityRow]:
    """``(campaign_id, resumes in a ``failed`` status, latest updated_at of a ``done`` resume,
    latest updated_at of any)`` per campaign that has resumes, for the given campaigns or
    (``None``) all of them: one grouped query."""
    if campaign_ids is not None and not campaign_ids:
        return []
    query = select(
        Resume.campaign_id,
        func.count(Resume.id).filter(Resume.status.in_(list(failed))),
        func.max(Resume.updated_at).filter(Resume.status == done),
        func.max(Resume.updated_at),
    ).where(_resumes_of(db))
    if campaign_ids is not None:
        query = query.where(Resume.campaign_id == any_(uuid_array(campaign_ids)))
    result = await db.execute(query.group_by(Resume.campaign_id))
    return [(cid, n, last_done, last) for cid, n, last_done, last in result.tuples()]


async def uploaded_per_day(
    db: AsyncSession, campaign_ids: Sequence[uuid.UUID] | None, since: datetime, until: datetime
) -> dict[date, int]:
    """``UTC date -> resumes uploaded`` in ``[since, until)``, for the given campaigns or
    (``None``) all of them: one grouped query."""
    if campaign_ids is not None and not campaign_ids:
        return {}
    day = func.timezone("UTC", Resume.uploaded_at).cast(Date).label("day")
    query = select(day, func.count(Resume.id)).where(
        Resume.uploaded_at >= since, Resume.uploaded_at < until, _resumes_of(db)
    )
    if campaign_ids is not None:
        query = query.where(Resume.campaign_id == any_(uuid_array(campaign_ids)))
    result = await db.execute(query.group_by(day))
    return {d: n for d, n in result.tuples()}


async def page_for_campaign(
    db: AsyncSession,
    campaign_id: uuid.UUID,
    statuses: Sequence[str],
    *,
    offset: int,
    limit: int,
) -> tuple[Sequence[Resume], int]:
    """A page of the campaign's resumes (any of ``statuses``, or all), newest upload first (ties
    by id), and how many match in all."""
    clauses: list[ColumnElement[bool]] = [Resume.campaign_id == campaign_id]
    if statuses:
        clauses.append(Resume.status.in_(list(statuses)))
    return await _page(db, clauses, offset=offset, limit=limit)


async def page_in_statuses(
    db: AsyncSession,
    statuses: Sequence[str],
    campaign_ids: Sequence[uuid.UUID] | None,
    *,
    limit: int,
) -> tuple[Sequence[Resume], int]:
    """The newest resumes in any of ``statuses`` across campaigns (only ``campaign_ids``, unless
    ``None``), and how many there are."""
    clauses: list[ColumnElement[bool]] = [Resume.status.in_(list(statuses))]
    if campaign_ids is not None:
        clauses.append(Resume.campaign_id == any_(uuid_array(campaign_ids)))
    return await _page(db, clauses, offset=0, limit=limit)


async def _page(
    db: AsyncSession, clauses: Sequence[ColumnElement[bool]], *, offset: int, limit: int
) -> tuple[Sequence[Resume], int]:
    clauses = [_resumes_of(db), *clauses]
    total = await db.scalar(select(func.count(Resume.id)).where(*clauses))
    if not total:
        return [], 0
    result = await db.execute(
        select(Resume)
        .where(*clauses)
        .order_by(Resume.uploaded_at.desc(), Resume.id)
        .offset(offset)
        .limit(limit)
    )
    return result.scalars().all(), total


async def get(db: AsyncSession, resume_id: uuid.UUID) -> Resume | None:
    """The resume with this id in the session's agency, if any."""
    result = await db.execute(select(Resume).where(Resume.id == resume_id, _resumes_of(db)))
    return result.scalar_one_or_none()


async def by_ids(db: AsyncSession, resume_ids: Sequence[uuid.UUID]) -> Sequence[Resume]:
    """The resumes with these ids, fresh from the database (server defaults loaded)."""
    if not resume_ids:
        return []
    result = await db.execute(
        select(Resume)
        .where(Resume.id == any_(uuid_array(resume_ids)), _resumes_of(db))
        .execution_options(populate_existing=True)
    )
    return result.scalars().all()


async def names(db: AsyncSession, resume_ids: Sequence[uuid.UUID]) -> dict[uuid.UUID, str | None]:
    """``id -> extracted->>'name'`` of the resumes among ``resume_ids`` that exist."""
    if not resume_ids:
        return {}
    result = await db.execute(
        select(Resume.id, Resume.extracted["name"].astext).where(
            Resume.id == any_(uuid_array(resume_ids)), _resumes_of(db)
        )
    )
    return {resume_id: name for resume_id, name in result.tuples()}


# ── Sync (Celery tasks) ───────────────────────────────────────
def get_sync(db: Session, resume_id: uuid.UUID) -> Resume | None:
    return db.execute(
        select(Resume).where(Resume.id == resume_id, _resumes_of(db))
    ).scalar_one_or_none()


def newest_processed_of_person_sync(db: Session, person_id: uuid.UUID) -> Resume | None:
    """The Person's newest processed resume in any campaign, in talent's profile order
    (``uploaded_at``, then id); an upload before a copy of it."""
    return db.execute(
        select(Resume)
        .where(
            Resume.person_id == person_id,
            Resume.status == ResumeStatus.done,
            Resume.extracted.is_not(None),
            _resumes_of(db),
        )
        .order_by(
            Resume.uploaded_at.desc(),
            (Resume.origin == ResumeOrigin.upload).desc(),
            Resume.id.desc(),
        )
        .limit(1)
    ).scalar_one_or_none()


def insert_resume_if_absent_sync(db: Session, values: dict[str, Any]) -> None:
    db.execute(pg_insert(Resume).values(**values).on_conflict_do_nothing(index_elements=["id"]))


# ── Integrity checks (E7-04, spec EPIC-07 §7) ─────────────────
def _integrity_of(db: AnySession) -> ColumnElement[bool]:
    return tenant_filter(db, ResumeIntegrity.agency_id)


async def flagged_resume_ids(db: AsyncSession) -> list[uuid.UUID]:
    """Every resume of the session's agency whose integrity record has a flag."""
    result = await db.execute(
        select(ResumeIntegrity.resume_id).where(
            func.jsonb_array_length(ResumeIntegrity.flags) > 0, _integrity_of(db)
        )
    )
    return list(result.scalars())


async def get_integrity(db: AsyncSession, resume_id: uuid.UUID) -> ResumeIntegrity | None:
    result = await db.execute(
        select(ResumeIntegrity).where(ResumeIntegrity.resume_id == resume_id, _integrity_of(db))
    )
    return result.scalar_one_or_none()


def get_integrity_sync(db: Session, resume_id: uuid.UUID) -> ResumeIntegrity | None:
    return db.execute(
        select(ResumeIntegrity).where(ResumeIntegrity.resume_id == resume_id, _integrity_of(db))
    ).scalar_one_or_none()


def save_integrity_sync(
    db: Session,
    resume_id: uuid.UUID,
    *,
    checked: bool,
    reason: str | None,
    flags: list[dict[str, Any]],
    hidden_text: str | None,
) -> None:
    """Write the resume's check, replacing an earlier one (an extraction run again)."""
    values = {"checked": checked, "reason": reason, "flags": flags, "hidden_text": hidden_text}
    db.execute(
        pg_insert(ResumeIntegrity)
        .values(resume_id=resume_id, agency_id=agency_id_of(db), **values)
        .on_conflict_do_update(index_elements=["resume_id"], set_=values)
    )


def copy_integrity_sync(db: Session, source_id: uuid.UUID, resume_id: uuid.UUID) -> None:
    """Give the copy ``resume_id`` the check of ``source_id``, if it has one and the copy none."""
    source = get_integrity_sync(db, source_id)
    if source is None:
        return
    db.execute(
        pg_insert(ResumeIntegrity)
        .values(
            resume_id=resume_id,
            agency_id=agency_id_of(db),
            checked=source.checked,
            reason=source.reason,
            flags=source.flags,
            hidden_text=source.hidden_text,
        )
        .on_conflict_do_nothing(index_elements=["resume_id"])
    )


def unchecked_resume_ids_sync(db: Session) -> list[uuid.UUID]:
    """The agency's resumes with text and no integrity check, oldest first (E7-04's backfill)."""
    checked = select(ResumeIntegrity.resume_id).where(ResumeIntegrity.resume_id == Resume.id)
    return list(
        db.execute(
            select(Resume.id)
            .where(Resume.raw_text.is_not(None), ~exists(checked), _resumes_of(db))
            .order_by(Resume.uploaded_at, Resume.id)
        ).scalars()
    )


# ── Every agency: operator commands and the verification (sync, unbound owner session) ──
def reset_stuck_sync(db: Session) -> list[tuple[uuid.UUID, uuid.UUID, str]]:
    """Set every ``extracting``, ``processing`` or ``failed`` resume of **every agency** back to
    ``pending`` (retry count and error cleared); returns their ``(id, agency_id,
    original_filename)``. Needs a session as the owner role (``app.platform.maintenance``);
    the application role would reset only one agency's, or none. The caller commits."""
    result = db.execute(
        update(Resume)
        .where(Resume.status.in_(["extracting", "processing", "failed"]))
        .values(status="pending", retry_count=0, error_message=None)
        .returning(Resume.id, Resume.agency_id, Resume.original_filename)
    )
    return [(resume_id, agency_id, filename) for resume_id, agency_id, filename in result.tuples()]


def resume_refs_sync(
    db: Session,
) -> Sequence[Row[tuple[uuid.UUID, uuid.UUID, str, uuid.UUID | None, uuid.UUID]]]:
    """``(id, campaign_id, status, person_id, agency_id)`` of every resume."""
    return db.execute(
        select(Resume.id, Resume.campaign_id, Resume.status, Resume.person_id, Resume.agency_id)
    ).all()


def extracted_sync(db: Session, resume_ids: Sequence[uuid.UUID]) -> dict[uuid.UUID, Any]:
    """``id -> extracted`` (the stored extraction snapshot, possibly ``None``)."""
    if not resume_ids:
        return {}
    rows = db.execute(select(Resume.id, Resume.extracted).where(Resume.id.in_(resume_ids))).tuples()
    return {resume_id: extracted for resume_id, extracted in rows}


def storage_paths_sync(db: Session) -> set[str]:
    """The ``storage_path`` of every resume."""
    return set(db.execute(select(Resume.storage_path)).scalars())


# ── Tenancy backfill (sync, ``backfill_tenancy``, E2-02) ──────
_resumes = cast(Table, Resume.__table__)


def fill_tenancy_batch_sync(
    db: Session, *, agency_id: uuid.UUID, after: uuid.UUID | None, limit: int
) -> list[uuid.UUID]:
    """The next ``limit`` resumes after ``after`` (by id) without an agency get ``agency_id``
    (``updated_at`` unchanged). Returns their ids, ascending; the caller commits."""
    return backfill.update_next_batch(
        db,
        _resumes,
        missing=_resumes.c.agency_id.is_(None),
        values={"agency_id": agency_id},
        after=after,
        limit=limit,
    )


def count_tenancy_gaps_sync(db: Session) -> int:
    """Resumes still without an agency."""
    return backfill.count_missing(db, _resumes, _resumes.c.agency_id.is_(None))


def agency_census_sync(db: Session) -> dict[uuid.UUID | None, int]:
    """``agency_id -> resumes`` (``None``: no agency yet)."""
    return backfill.agency_census(db, _resumes)


# ── AI usage (E6-03) ──────────────────────────────────────────
def add_usage_sync(db: Session, agency_id: uuid.UUID, day: date, usages: Iterable[Usage]) -> None:
    """Add each model's usage to the agency's row for ``day`` (created at the first call of the
    day; concurrent tasks add up, ``INSERT … ON CONFLICT DO UPDATE``)."""
    for usage in usages:
        insert = pg_insert(AiUsageDaily).values(
            agency_id=agency_id,
            day=day,
            model=usage.model,
            embedding_tokens=usage.embedding_tokens,
            input_tokens=usage.input_tokens,
            output_tokens=usage.output_tokens,
            requests=usage.calls,
        )
        added = insert.excluded
        db.execute(
            insert.on_conflict_do_update(
                index_elements=[AiUsageDaily.agency_id, AiUsageDaily.day, AiUsageDaily.model],
                set_={
                    "embedding_tokens": AiUsageDaily.embedding_tokens + added.embedding_tokens,
                    "input_tokens": AiUsageDaily.input_tokens + added.input_tokens,
                    "output_tokens": AiUsageDaily.output_tokens + added.output_tokens,
                    "requests": AiUsageDaily.requests + added.requests,
                    "updated_at": func.now(),
                },
            )
        )
