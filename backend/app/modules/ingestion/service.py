"""ingestion service: the public interface of the ingestion module.

Uploading resumes (validate, de-duplicate, store in object storage, queue extraction), listing
them, retrying failed ones, the progress stream, a resume's stored PDF (:func:`resume_pdf`, R3),
and the resume data other parts of the app need: the resume tallies of the campaigns and stats,
the extraction snapshots the applications show (E0-19), and deleting the resumes of deleted
applications and campaigns with their stored PDFs (E0-20: first the rows, in the caller's
transaction, then the PDFs once it has committed; see :func:`delete_stored_files`). The router
in ``router_v2.py`` only translates HTTP to these calls; ``app.api.v2`` composes these functions
with ``app.modules.hiring.service`` for the endpoints that span both modules.

Ingestion may call the ``hiring``, ``talent`` and ``ai`` services (never their internals); no
module may call ingestion (it is the top layer). Errors are :class:`IngestionError` subclasses
carrying the user-facing ``detail``; the router maps them to status codes.

**Tenancy (E2-03).** The session is bound to an agency (``app.platform.tenancy``): the
repository filters every query to it and new resumes get its ``agency_id``. The use cases that
list or fetch a campaign's data take the caller's ``AccessScope`` and have hiring check it:
uploads, a campaign's resumes, retries and the progress stream go through the campaign
(``hiring.service.campaign_exists``: 404 outside the scope), so they follow its client (spec
§5.3, E2-06); the lists across campaigns (Home's resumes in progress, the stats' tally) keep to
the campaigns hiring says the scope covers (``campaign_ids_in_scope``). The agency travels on:
every queued task carries it (``tasks.enqueue_*``), the progress stream subscribes to the
agency's channel of the campaign (``events.campaign_channel``), and a new upload is stored under
the agency's prefix (:func:`resume_storage_key`). The open stream re-checks its caller and the
campaign's scope (:func:`open_campaign_stream`, E5-03).
"""

import asyncio
import hashlib
import uuid
from collections.abc import AsyncGenerator, Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any, Protocol

import anyio
import structlog
from botocore.exceptions import ClientError
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from app.modules.hiring import service as hiring_service
from app.modules.ingestion import events, repository, tasks
from app.modules.ingestion import schemas_v2 as v2
from app.modules.ingestion.models import Resume, ResumeOrigin, ResumeStatus
from app.modules.talent import service as talent_service
from app.platform import storage
from app.platform.config import settings
from app.platform.events import EventSchemas, typed_campaign_event_stream
from app.platform.tenancy import AccessScope, agency_id_of, bind

logger = structlog.get_logger()

MAX_FILE_SIZE = settings.MAX_FILE_SIZE_MB * 1024 * 1024
IN_PROGRESS_STATUSES = ("pending", "extracting", "processing")
# Uploaded PDFs are stored under the agency's prefix (spec §6.5, E2-03):
# ``agencies/<agency>/campaigns/<campaign>/resumes/<resume>.pdf``. The file name stays in
# ``resumes.original_filename``, never in the key, so a crafted name cannot shape a path.
RESUME_STORAGE_PREFIX = "agencies/"
# Uploads before E2-03 were stored as ``campaigns/<campaign>/resumes/<resume>/<file name>``. Those
# objects keep their keys (``resumes.storage_path`` is stored per row, so reads and deletes keep
# working); moving them is an optional devtool in the backlog.
LEGACY_RESUME_STORAGE_PREFIX = "campaigns/"
# Every prefix a stored resume can live under (``app.devtools.storage_orphans`` scans them all).
RESUME_STORAGE_PREFIXES = (RESUME_STORAGE_PREFIX, LEGACY_RESUME_STORAGE_PREFIX)


def resume_storage_key(agency_id: uuid.UUID, campaign_id: uuid.UUID, resume_id: uuid.UUID) -> str:
    """The object key of a newly uploaded resume's PDF."""
    return f"{RESUME_STORAGE_PREFIX}{agency_id}/campaigns/{campaign_id}/resumes/{resume_id}.pdf"


# ── Errors ────────────────────────────────────────────────────
class IngestionError(Exception):
    """An ingestion operation failed; ``detail`` is the message returned to the client."""

    def __init__(self, detail: str) -> None:
        super().__init__(detail)
        self.detail = detail


class NotFoundError(IngestionError):
    """The campaign or resume does not exist."""


class InvalidInputError(IngestionError):
    """The request as a whole is invalid (e.g. too many files)."""


# ── Upload ────────────────────────────────────────────────────
class UploadedFile(Protocol):
    """What the upload needs from a file (FastAPI's ``UploadFile`` fits)."""

    @property
    def filename(self) -> str | None: ...

    async def read(self, size: int = -1) -> bytes: ...


def _rejection(content: bytes) -> str | None:
    """Why this file is rejected (size, magic bytes), or ``None``. The extension is checked
    before the content is read."""
    if len(content) > MAX_FILE_SIZE:
        return f"File exceeds {settings.MAX_FILE_SIZE_MB}MB limit"
    if content[:4] != b"%PDF":
        return "Invalid PDF file"
    return None


async def _accept_uploads(
    db: AsyncSession,
    scope: AccessScope,
    campaign_id: uuid.UUID,
    files: Sequence[UploadedFile],
    uploaded_by: uuid.UUID | None = None,
) -> tuple[list[uuid.UUID], list[dict[str, str]]]:
    """Accept a batch of PDFs for a campaign (404 outside the scope) and queue each accepted one
    for extraction, recording who uploaded them (``None``: unknown);
    returns their resume ids and the rejected files with the reason.

    Per file: only ``.pdf`` names, at most ``MAX_FILE_SIZE_MB``, ``%PDF`` magic bytes, and not
    a duplicate (same SHA-256 in this campaign) of a resume that is done or still in progress;
    a duplicate of a failed or quota-exceeded resume is accepted again as a new row. Rejected
    files are reported, not raised; more than ``MAX_FILES_PER_BATCH`` files is
    :class:`InvalidInputError`.
    """
    if not await hiring_service.campaign_exists(db, scope, campaign_id):
        raise NotFoundError("Campaign not found")

    if len(files) > settings.MAX_FILES_PER_BATCH:
        raise InvalidInputError(f"Maximum {settings.MAX_FILES_PER_BATCH} files per upload batch")

    accepted_ids: list[uuid.UUID] = []
    rejected: list[dict[str, str]] = []

    for file in files:
        filename = file.filename
        if filename is None:  # never for a multipart file part; same 500 as before
            raise ValueError("Uploaded file has no file name")

        # Validate file type
        if not filename.lower().endswith(".pdf"):
            rejected.append({"filename": filename, "reason": "Only PDF files are accepted"})
            continue

        content = await file.read()
        reason = _rejection(content)
        if reason:
            rejected.append({"filename": filename, "reason": reason})
            continue

        # Calculate hash for idempotency
        file_hash = hashlib.sha256(content).hexdigest()

        # Check if already processed or processing
        existing = await repository.latest_with_hash(db, campaign_id, file_hash)
        if existing:
            if existing.status == "done":
                rejected.append(
                    {
                        "filename": filename,
                        "reason": "Duplicate file (already processed successfully)",
                    }
                )
                continue
            elif existing.status in IN_PROGRESS_STATUSES:
                rejected.append(
                    {"filename": filename, "reason": "Duplicate file (currently in progress)"}
                )
                continue
            # If status is failed or quota_exceeded, we allow re-upload (creates new Resume row)

        # Upload to MinIO
        resume_id = uuid.uuid4()
        object_key = resume_storage_key(agency_id_of(db), campaign_id, resume_id)
        storage.upload_file(content, object_key)

        repository.add(  # in the session's agency
            db,
            Resume(
                id=resume_id,
                campaign_id=campaign_id,
                original_filename=filename,
                storage_path=object_key,
                file_hash=file_hash,
                file_size_bytes=len(content),
                status="pending",
                uploaded_by_user_id=uploaded_by,
            ),
        )
        accepted_ids.append(resume_id)

    await repository.commit(db)

    # Enqueue extraction tasks
    agency_id = agency_id_of(db)
    for rid in accepted_ids:
        tasks.enqueue_extraction(rid, agency_id)

    logger.info(
        "bulk_upload_complete",
        campaign_id=str(campaign_id),
        accepted=len(accepted_ids),
        rejected=len(rejected),
    )
    return accepted_ids, rejected


# ── Retries ───────────────────────────────────────────────────
async def _retry_failed(db: AsyncSession, campaign_id: uuid.UUID) -> Sequence[Resume]:
    """Re-queue the campaign's ``failed`` and ``quota_exceeded`` resumes; returns them.

    Each resumes from the step it stopped at (spec §5.5): one that failed during AI analysis
    (``processing_step`` is an AI step, so its text is already stored) goes straight back to
    the AI task, which skips the steps already done; any other (failed text extraction, or
    processed before ``processing_step`` existed) starts again with text extraction.
    """
    resumes = await repository.failed_in_campaign(db, campaign_id)
    if not resumes:
        return []

    for resume in resumes:
        resume.status = "pending"
        resume.retry_count = 0
        resume.error_message = None

    await repository.commit(db)

    agency_id = agency_id_of(db)
    for resume in resumes:
        if resume.processing_step in tasks.AI_STEPS:
            tasks.enqueue_analysis(resume.id, agency_id)
        else:
            tasks.enqueue_extraction(resume.id, agency_id)

    return resumes


# ── Talent-pool copies (E8-05, spec EPIC-06-08 §7.6) ──────────
@dataclass(frozen=True, slots=True)
class SourceResume:
    """The resume an approval copies into a campaign."""

    id: uuid.UUID
    person_id: uuid.UUID
    storage_path: str
    uploaded_at: datetime


def sourcing_resume(db: Session, person_id: uuid.UUID) -> SourceResume | None:
    """The resume to copy for the Person: the one their profile came from (what the agent read
    and quoted), while it still exists and is processed; otherwise their newest processed one.
    ``None`` when they have none left (every campaign of theirs deleted)."""
    resume: Resume | None = None
    latest = talent_service.latest_resume_id(db, person_id)
    if latest is not None:
        resume = repository.get_sync(db, latest)
        if resume is not None and (
            resume.person_id != person_id
            or resume.status != ResumeStatus.done
            or resume.extracted is None
        ):
            resume = None
    if resume is None:
        resume = repository.newest_processed_of_person_sync(db, person_id)
    if resume is None or resume.person_id is None:
        return None
    return SourceResume(resume.id, resume.person_id, resume.storage_path, resume.uploaded_at)


def copied_resume_key(db: Session, campaign_id: uuid.UUID, resume_id: uuid.UUID) -> str:
    """Where a copy's PDF is stored: under its campaign, like an upload's."""
    return resume_storage_key(agency_id_of(db), campaign_id, resume_id)


def copy_resume_file(source: SourceResume, object_key: str) -> None:
    """Copy the source's PDF to ``object_key`` (server side). Safe to repeat: the key is the
    copy's, so a retry overwrites the same object. A source PDF that is not stored raises
    ``LookupError``; any other storage error is raised as it is (worth a retry)."""
    try:
        storage.copy_file(source.storage_path, object_key)
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") in storage.MISSING_KEY_CODES:
            raise LookupError("The resume's PDF is not stored") from exc
        raise


def discard_copied_file(object_key: str) -> None:
    """Delete a copied PDF whose resume row was not written (the approval was decided again, or
    the Person was uploaded meanwhile). Best effort: a failure is logged and the object left as
    an orphan, which ``app.devtools.storage_orphans`` reports."""
    try:
        storage.delete_file(object_key)
    except Exception as exc:  # any storage error: the approval's outcome stands
        logger.error("stored_file_delete_failed", key=object_key, error=str(exc))


def copy_resume_to_campaign(
    db: Session,
    *,
    source: SourceResume,
    resume_id: uuid.UUID,
    campaign_id: uuid.UUID,
    object_key: str,
    copied_by_user_id: uuid.UUID,
) -> None:
    """The copy's ``resumes`` row (``origin = 'talent_pool'``, ``source_resume_id``) with the
    source's file details, text, extraction, upload time and Person, status ``pending``; a copy
    of the source's integrity check (E7-04), if it has one; and its ``person_resumes`` link
    (``talent.link_copied_resume``). Idempotent: ``resume_id`` is
    deterministic and an existing row is left as it is. In the caller's transaction, which
    reads the source under it, so a source deleted meanwhile fails it (``LookupError``)."""
    row = repository.get_sync(db, source.id)
    if row is None or row.person_id != source.person_id:
        raise LookupError("The resume to copy is gone")
    repository.insert_resume_if_absent_sync(
        db,
        {
            "id": resume_id,
            "agency_id": agency_id_of(db),
            "campaign_id": campaign_id,
            "original_filename": row.original_filename,
            "file_hash": row.file_hash,
            "storage_path": object_key,
            "file_size_bytes": row.file_size_bytes,
            "status": ResumeStatus.pending,
            "uploaded_at": row.uploaded_at,
            "uploaded_by_user_id": copied_by_user_id,
            "person_id": row.person_id,
            "extracted": row.extracted,
            "raw_text": row.raw_text,
            "origin": ResumeOrigin.talent_pool,
            "source_resume_id": row.id,
        },
    )
    # The source's integrity check (E7-04) goes with its text. A source checked before E7-04
    # has none: the copy is checked from its own PDF before it is scored (integrity guard).
    repository.copy_integrity_sync(db, row.id, resume_id)
    talent_service.link_copied_resume(
        db, resume_id=resume_id, person_id=row.person_id, uploaded_at=row.uploaded_at
    )


def queue_copied_resume_scoring(db: Session, resume_id: uuid.UUID) -> bool:
    """Queue the pipeline for a copy (after its commit): extraction and resolution are skipped
    (both are stored), so it only scores the copy against its campaign. The task's id is then
    stored as the copy's ``celery_task_id``, and a copy that has one, or is no longer
    ``pending``, is not queued again (``False``): repeating ``apply`` after a crash scores a copy
    once. (A crash between the queueing and that commit can still queue it twice; the pipeline
    is idempotent, so that costs one more scoring call.)"""
    resume = repository.get_sync(db, resume_id)
    if resume is None or resume.status != ResumeStatus.pending or resume.celery_task_id:
        return False
    task_id = str(uuid.uuid4())
    tasks.enqueue_analysis(resume.id, resume.agency_id, task_id=task_id)
    resume.celery_task_id = task_id
    db.commit()
    return True


# ── For other use cases (composed in app.api.v2) ──────────────
@dataclass(frozen=True)
class StoredFiles:
    """The object-storage keys of deleted resumes: what :func:`delete_stored_files` removes once
    the transaction that deleted the rows has committed."""

    keys: tuple[str, ...] = ()


async def delete_application_resumes(
    db: AsyncSession, deleted: Sequence[hiring_service.DeletedApplication]
) -> StoredFiles:
    """Delete the resumes of deleted applications (E0-19): each application's current resume
    and every other resume of its Person in its campaign (the older resumes of a merged
    application). Flushes, does not commit: the caller commits together with the application
    delete, then passes the result to :func:`delete_stored_files`.
    """
    keys = await repository.delete_of_people(
        db,
        [d.resume_id for d in deleted],
        [(d.campaign_id, d.person_id) for d in deleted],
    )
    return StoredFiles(tuple(keys))


async def delete_campaign_resumes(db: AsyncSession, campaign_id: uuid.UUID) -> StoredFiles:
    """Delete every resume of a campaign that is being deleted (E0-20: no foreign key cascades
    from ``campaigns`` to ``resumes`` any more, ADR 0003). Flushes, does not commit: the caller
    commits together with the campaign delete, then passes the result to
    :func:`delete_stored_files`."""
    keys = await repository.delete_for_campaign(db, campaign_id)
    logger.info("campaign_resumes_deleted", campaign_id=str(campaign_id), count=len(keys))
    return StoredFiles(tuple(keys))


async def delete_stored_files(files: StoredFiles) -> list[str]:
    """Delete the stored PDFs of resumes whose delete **has committed**; returns the keys that
    could not be deleted.

    Call it only after the commit: if the transaction failed, the rows (and their PDFs) must
    stay. A failure here never raises, because the request it belongs to has already succeeded
    in the database: it is logged (``stored_file_delete_failed``) and the object is left as an
    orphan (a stored object with no resume row), which ``python -m app.devtools.storage_orphans``
    reports and can delete. The calls run in a worker thread (boto3 is blocking).
    """
    failed: list[str] = []
    for key in files.keys:
        try:
            await asyncio.to_thread(storage.delete_file, key)
        except Exception as exc:  # any storage error: log, keep going, never fail the request
            failed.append(key)
            logger.error("stored_file_delete_failed", key=key, error=str(exc))
    return failed


def stored_resume_paths(db: Session) -> set[str]:
    """The storage key of every resume row of **every agency** (sync, unbound owner session; for
    ``app.devtools.storage_orphans``)."""
    return repository.storage_paths_sync(db)


class _ResumeProfiles:
    """:class:`hiring.service.ResumeProfiles` over this module's ``resumes`` table."""

    def __init__(self, db: AsyncSession) -> None:
        self._db = db

    async def extractions(
        self, resume_ids: Sequence[uuid.UUID]
    ) -> Mapping[uuid.UUID, Mapping[str, Any] | None]:
        return await repository.extractions(self._db, resume_ids)

    async def matching(
        self, resume_ids: Sequence[uuid.UUID], filters: hiring_service.ProfileFilters
    ) -> Collection[uuid.UUID]:
        return await repository.matching_extractions(
            self._db,
            resume_ids,
            search=filters.search,
            skill=filters.skill,
            min_experience=filters.min_experience,
            flagged=filters.flagged,
        )

    async def skill_lists(self, resume_ids: Sequence[uuid.UUID]) -> Mapping[uuid.UUID, Any]:
        return await repository.skill_lists(self._db, resume_ids)

    async def names(self, resume_ids: Sequence[uuid.UUID]) -> Mapping[uuid.UUID, str | None]:
        return await repository.names(self._db, resume_ids)

    async def flagged(self) -> Collection[uuid.UUID]:
        return await repository.flagged_resume_ids(self._db)


async def resume_integrity(db: AsyncSession, resume_id: uuid.UUID) -> v2.Integrity | None:
    """The resume's integrity check (E7-04, spec EPIC-07 §7.3), ``None`` when it has none (a
    resume stored before E7-04 and not checked yet). ``dismissed`` is left false: dismissals
    belong to the application (``app.api.v2`` asks hiring)."""
    row = await repository.get_integrity(db, resume_id)
    if row is None:
        return None
    return v2.Integrity.model_validate(
        {
            "checked": row.checked,
            "reason": row.reason,
            "flags": row.flags,
            "hidden_text": row.hidden_text,
        }
    )


def resume_profiles(db: AsyncSession) -> hiring_service.ResumeProfiles:
    """The resumes' extraction snapshots, as the application use cases read them (E0-19): the
    per-resume name, contacts and profile, the list's profile filters and name sort.
    ``app.api.v2`` passes it to ``hiring.service``."""
    return _ResumeProfiles(db)


# ══ /api/v2 (E1-02, EPIC-01 spec §6) ══════════════════════════
# An unknown campaign is a 404 (B7) and a batch with too many files is reported as a validation
# error by the router (B10).
RECENT_UPLOADS = timedelta(hours=24)


async def _require_campaign(db: AsyncSession, scope: AccessScope, campaign_id: uuid.UUID) -> None:
    if not await hiring_service.campaign_exists(db, scope, campaign_id):
        raise NotFoundError("Campaign not found")


class StreamCaller(Protocol):
    """The caller of a long-lived stream, to check again while it is open (spec §6.3): identity's
    ``LiveSession``, passed in by the router (ingestion does not import identity)."""

    def open(self) -> AsyncSession:
        """A fresh, unbound session for one check; the caller closes it."""
        ...

    async def scope(self, db: AsyncSession) -> AccessScope | None:
        """The caller's scope now (``None``: their session or membership has ended), read in
        ``db``, whose read is committed so it can be bound."""
        ...


async def open_campaign_stream(
    db: AsyncSession,
    scope: AccessScope,
    campaign_id: uuid.UUID,
    caller: StreamCaller,
    schemas: EventSchemas = events.RESUME_EVENT_SCHEMAS,
) -> AsyncGenerator[dict[str, str], None]:
    """The campaign's typed stream (:func:`app.platform.events.typed_campaign_event_stream`) of
    the events in ``schemas`` (ingestion's own by default; ``app.api.v2`` adds the agents'); 404
    for an unknown campaign.

    The existence check's read transaction is ended before the stream is returned, so the
    request's session holds no database connection while the (long-lived) stream is open,
    whenever the framework closes the session. The stream subscribes to the campaign's channel
    **of the caller's agency** (spec §6.3).

    **Re-checked every** ``SSE_RECHECK_SECONDS`` (E5-03): the caller is authenticated again and
    the campaign looked up again in the scope they have now, as a new request would; the stream
    ends when either fails (signed out, the session expired, the membership deactivated, the
    session switched agency, the campaign deleted or outside their clients now). Each check opens
    its own session and closes it before the stream waits again, so a connection is held only
    while a check runs. A check that errors closes the stream too: it fails closed, and the
    client's reconnect authenticates from scratch.
    """
    blind = _StreamBlindness(await hiring_service.campaign_blind_review(db, scope, campaign_id))
    if blind.on is None:
        raise NotFoundError("Campaign not found")
    await repository.commit(db)

    async def still_allowed() -> bool:
        return await _recheck_stream(caller, scope.agency_id, campaign_id, blind)

    return typed_campaign_event_stream(
        scope.agency_id,
        campaign_id,
        schemas,
        recheck=still_allowed,
        every=settings.SSE_RECHECK_SECONDS,
        redact=blind.redact,
    )


@dataclass
class _StreamBlindness:
    """Whether a stream's campaign is blind (E7-08): read when it opens, again at each
    re-check (a campaign made blind while watched is blind from the next check)."""

    on: bool | None

    def redact(self, kind: str, data: BaseModel) -> BaseModel:
        if not self.on or not isinstance(data, v2.ResumeEvent):
            return data
        return data.model_copy(
            update={
                "filename": hiring_service.BLIND_FILENAME if data.filename else None,
                "candidate_name": (
                    hiring_service.blind_label(data.application_id) if data.application_id else None
                ),
            }
        )


async def _recheck_stream(
    caller: StreamCaller,
    agency_id: uuid.UUID,
    campaign_id: uuid.UUID,
    blind: _StreamBlindness | None = None,
) -> bool:
    db = caller.open()
    try:
        scope = await caller.scope(db)
        if scope is None or scope.agency_id != agency_id:
            logger.info("sse_stream_closed", campaign_id=str(campaign_id), reason="session")
            return False
        bind(db, agency_id)
        blind_review = await hiring_service.campaign_blind_review(db, scope, campaign_id)
        if blind_review is None:
            logger.info("sse_stream_closed", campaign_id=str(campaign_id), reason="scope")
            return False
        if blind is not None:
            blind.on = blind_review
        return True
    except Exception:
        logger.exception("sse_recheck_failed", campaign_id=str(campaign_id))
        return False
    finally:
        # Back to the pool before the stream waits again, even when the stream is being
        # cancelled mid-check (the client left).
        with anyio.CancelScope(shield=True):
            await db.close()


def _resume_resource(resume: Resume, application_id: uuid.UUID | None) -> v2.Resume:
    return v2.Resume(
        id=resume.id,
        campaign_id=resume.campaign_id,
        filename=resume.original_filename,
        size_bytes=resume.file_size_bytes,
        status=v2.ResumeStatus(resume.status),
        processing_step=(
            v2.ProcessingStep(resume.processing_step) if resume.processing_step else None
        ),
        error_message=resume.error_message,
        retry_count=resume.retry_count or 0,
        application_id=application_id,
        uploaded_at=resume.uploaded_at,
        updated_at=resume.updated_at,
    )


def blinded(resumes: Sequence[v2.Resume], blind: hiring_service.Blindness) -> list[v2.Resume]:
    """``resumes``, those blind review hides named "Resume.pdf" (E7-08): the file's own name
    often is the person's."""
    return [
        r.model_copy(update={"filename": hiring_service.BLIND_FILENAME})
        if blind.hides(r.campaign_id, r.application_id)
        else r
        for r in resumes
    ]


async def resume_resources(
    db: AsyncSession, scope: AccessScope, resumes: Sequence[Resume]
) -> list[v2.Resume]:
    """The v2 ``Resume`` of each resume, with the application it belongs to (the application of
    its Person in its campaign, from hiring): one query for all of them."""
    owners = {
        r.id: hiring_service.ResumeOwner(campaign_id=r.campaign_id, person_id=r.person_id)
        for r in resumes
        if r.person_id is not None
    }
    applications = await hiring_service.application_ids_of(db, scope, list(owners.values()))
    return [
        _resume_resource(r, applications.get(owners[r.id]) if r.id in owners else None)
        for r in resumes
    ]


async def upload_resumes_v2(
    db: AsyncSession,
    scope: AccessScope,
    campaign_id: uuid.UUID,
    files: Sequence[UploadedFile],
    uploaded_by: uuid.UUID | None = None,
) -> v2.UploadResult:
    """:func:`_accept_uploads`, answering with the accepted resumes themselves."""
    accepted_ids, rejected = await _accept_uploads(db, scope, campaign_id, files, uploaded_by)
    stored = {r.id: r for r in await repository.by_ids(db, accepted_ids)}
    accepted = [stored[rid] for rid in accepted_ids]
    return v2.UploadResult(
        accepted=[_resume_resource(r, None) for r in accepted],
        rejected=[v2.RejectedFile(**item) for item in rejected],
    )


async def list_resumes_page(
    db: AsyncSession,
    scope: AccessScope,
    campaign_id: uuid.UUID,
    statuses: Sequence[str],
    offset: int,
    limit: int,
) -> tuple[list[v2.Resume], int]:
    """A page of the campaign's resumes, newest first (404 for an unknown campaign): four
    queries whatever the page size, five in a blind campaign (who revealed whom, E7-08)."""
    blind_review = await hiring_service.campaign_blind_review(db, scope, campaign_id)
    if blind_review is None:
        raise NotFoundError("Campaign not found")
    resumes, total = await repository.page_for_campaign(
        db, campaign_id, statuses, offset=offset, limit=limit
    )
    resources = await resume_resources(db, scope, resumes)
    if not blind_review:
        return resources, total
    blind = await hiring_service.blindness_in(
        db, scope, {campaign_id}, [r.application_id for r in resources if r.application_id]
    )
    return blinded(resources, blind), total


async def retry_failed_v2(
    db: AsyncSession, scope: AccessScope, campaign_id: uuid.UUID
) -> v2.RetryResult:
    """:func:`_retry_failed` (404 for an unknown campaign), answering with the resumes queued
    again, oldest upload first."""
    await _require_campaign(db, scope, campaign_id)
    resumes = await _retry_failed(db, campaign_id)
    ordered = sorted(resumes, key=lambda r: (r.uploaded_at, r.id))
    return v2.RetryResult(retried=[r.id for r in ordered])


@dataclass(frozen=True)
class ResumeFile:
    """A resume's stored PDF, as it was uploaded, and the name it was uploaded under."""

    filename: str
    content: bytes


async def resume_pdf(db: AsyncSession, scope: AccessScope, resume_id: uuid.UUID) -> ResumeFile:
    """The stored PDF of a resume (R3: the review panel shows the original next to what was
    read from it).

    Through the resume's campaign, so it follows the campaign's client like every campaign use
    case: an unknown resume, another agency's (the repository's filter and RLS) and one whose
    campaign is outside ``scope`` are the same 404, "Resume not found", so nothing confirms it
    exists. A row whose object is gone from storage is a 404 "Resume PDF not found" (logged).
    The read transaction ends before the download, which runs in a worker thread (boto3 is
    blocking), so no database connection is held while the file comes from storage.
    """
    resume = await repository.get(db, resume_id)
    if resume is None or not await hiring_service.campaign_exists(db, scope, resume.campaign_id):
        raise NotFoundError("Resume not found")
    filename, key = resume.original_filename, resume.storage_path
    await repository.commit(db)
    content = await asyncio.to_thread(storage.download_file_if_stored, key)
    if content is None:
        logger.warning("resume_pdf_missing", resume_id=str(resume_id), key=key)
        raise NotFoundError("Resume PDF not found")
    return ResumeFile(filename=filename, content=content)


async def resumes_in_progress(
    db: AsyncSession, scope: AccessScope, limit: int
) -> tuple[list[v2.Resume], int]:
    """The newest resumes still being processed, across the campaigns in ``scope``, and how many
    there are."""
    campaign_ids = await hiring_service.campaign_ids_in_scope(db, scope)
    resumes, total = await repository.page_in_statuses(
        db, IN_PROGRESS_STATUSES, campaign_ids, limit=limit
    )
    return await resume_resources(db, scope, resumes), total


@dataclass(frozen=True)
class ResumeActivity:
    """Home's resume facts across the campaigns in a scope (H1)."""

    failed_by_campaign: Mapping[uuid.UUID, int]
    """Resumes that failed or hit the AI quota, per campaign that has any."""
    changed_by_campaign: Mapping[uuid.UUID, datetime]
    """The latest change to any resume, per campaign that has resumes."""
    last_processed_at: datetime | None
    """When the newest ``done`` resume was last updated (its processing finished)."""
    uploaded_per_day: Mapping[date, int]
    """Resumes uploaded per UTC day of the window asked for."""

    @property
    def any_resume(self) -> bool:
        return bool(self.changed_by_campaign)


async def resume_activity(
    db: AsyncSession, scope: AccessScope, week: tuple[datetime, datetime]
) -> ResumeActivity:
    """The resumes of the campaigns in ``scope`` for Home: failures and latest change per
    campaign, the latest finished processing, and the uploads per UTC day in ``week``
    (``[since, until)``). Two queries (three for a client-limited scope)."""
    campaign_ids = await hiring_service.campaign_ids_in_scope(db, scope)
    rows = await repository.campaign_activity(db, campaign_ids, repository.FAILED_STATUSES, "done")
    per_day = await repository.uploaded_per_day(db, campaign_ids, *week)
    done = [last_done for _, _, last_done, _ in rows if last_done is not None]
    return ResumeActivity(
        failed_by_campaign={cid: n for cid, n, _, _ in rows if n},
        changed_by_campaign={cid: last for cid, _, _, last in rows if last is not None},
        last_processed_at=max(done, default=None),
        uploaded_per_day=per_day,
    )


def _tally(rows: Sequence[repository.TallyRow]) -> hiring_service.ResumeTally:
    by_status: dict[str, int] = {}
    recent = 0
    latest: datetime | None = None
    for _, status, count, new, updated in rows:
        by_status[status] = by_status.get(status, 0) + count
        recent += new
        if updated is not None and (latest is None or updated > latest):
            latest = updated
    return hiring_service.ResumeTally(
        by_status=by_status, uploaded_last_24h=recent, last_updated_at=latest
    )


async def resume_tally(
    db: AsyncSession, scope: AccessScope, campaign_id: uuid.UUID | None = None
) -> hiring_service.ResumeTally:
    """The resume tally of one campaign, or (``None``) of every campaign in ``scope``: one query
    (two for a client-limited scope)."""
    if campaign_id is not None:
        hiring_service.check_scope(db, scope)
        ids: list[uuid.UUID] | None = [campaign_id]
    else:
        ids = await hiring_service.campaign_ids_in_scope(db, scope)
    return _tally(await repository.tallies(db, ids, RECENT_UPLOADS))


class _ResumeTallies:
    """:class:`hiring.service.ResumeTallies` over this module's ``resumes`` table."""

    def __init__(self, db: AsyncSession) -> None:
        self._db = db

    async def by_campaign(
        self, campaign_ids: Sequence[uuid.UUID]
    ) -> Mapping[uuid.UUID, hiring_service.ResumeTally]:
        rows = await repository.tallies(self._db, campaign_ids, RECENT_UPLOADS)
        grouped: dict[uuid.UUID, list[repository.TallyRow]] = {}
        for row in rows:
            grouped.setdefault(row[0], []).append(row)
        return {cid: _tally(campaign_rows) for cid, campaign_rows in grouped.items()}


def resume_tallies(db: AsyncSession) -> hiring_service.ResumeTallies:
    """The campaigns' resume tallies for hiring's v2 campaign resources; ``app.api`` passes it
    to ``hiring.service``."""
    return _ResumeTallies(db)
