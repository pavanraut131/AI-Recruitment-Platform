"""The upload pipeline's Celery tasks: PDF text extraction, then AI analysis.

1. :func:`extract_resume` (``extract_queue``, step ``extract_text``): download the PDF from object
   storage, extract its text (pdfplumber, then PyMuPDF, then OCR through the AI service for
   scanned PDFs), store the text on the resume (``resumes.raw_text``), and queue
   :func:`process_candidate_ai`.
2. :func:`process_candidate_ai` (``ai_queue``): extract a profile and score it against the
   campaign with the AI service, resolve the Person, and write the Application in one
   transaction (EPIC-00 spec §5.1); mark the resume ``done``. Since the read switch (E0-19,
   spec §6.1 phase 4) no legacy candidate is written, and the contract (E0-20) dropped the table.
3. :func:`index_person` (``ai_queue``, E6-03, spec EPIC-06-08 §6.7): when the agency has
   ``semantic_search`` on, step 2 queues it **after its transaction commits**. It indexes the
   Person for talent search (:mod:`app.modules.ingestion.indexing`). It never touches the
   resume: a failure to queue or to index leaves the upload ``done`` and logs it.

Also here: :func:`backfill_agency` (``default``), an agency's paced backfill, queued when
``semantic_search`` is turned on; and :func:`check_unindexed` (``default``, daily, beat), which
logs ``unindexed_people`` for each flagged agency with People who have a profile and no chunks.

Progress goes to the SSE stream through :mod:`app.modules.ingestion.events`, on the channel of
the resume's campaign (B3, E0-21): every publish names the campaign, and a resume deleted while
it was processing publishes nothing. Applications go only through ``app.modules.hiring.service``,
People only through ``app.modules.talent.service``, and the language model only through
``app.modules.ai.service``.

**Steps.** ``resumes.processing_step`` records the step in progress, and the step that failed
after a failure (spec §4, §5.5): ``extract_text`` → ``extract_profile`` → ``score`` →
``resolve_person`` → ``save``; it is cleared when the resume is ``done``. Every step is safe to
re-run, so a Celery retry, or the retry-failed endpoint, simply runs the task again and the
completed steps are skipped or repeated without side effects (see :func:`process_candidate_ai`).

**Task names are a contract.** Queued messages, the routes in ``app.platform.celery_app`` and
Flower's history refer to tasks by name, so the tasks keep the names they had when they lived
in the old ``workers`` package (:data:`EXTRACT_TASK_NAME`, :data:`AI_TASK_NAME`). Renaming one
needs a release that registers both names.

**Agency (E2-03, spec §6.3).** Both tasks take the resume's agency explicitly, as the keyword
argument ``agency_id`` (:func:`enqueue_extraction`, :func:`enqueue_analysis`). Their base class
(``app.platform.celery_app.TenantTask``) logs it with every line and opens every database
session bound to it, the failure handlers' too, so the task reads and writes only that agency's
rows; it publishes progress on that agency's channel of the campaign. A message without
``agency_id`` (queued by code older than E2-03) is rejected without running (E2-04).

The tasks run in Celery worker processes, which have no event loop, so they use a synchronous
engine and ``Session`` (created here, used by nothing else).
"""

import uuid
from typing import Any

import structlog
from billiard.einfo import ExceptionInfo
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from app.modules.ai.schemas import ExtractionResult
from app.modules.ai.service import AIQuotaExceeded, get_ai_service
from app.modules.hiring import service as hiring_service
from app.modules.identity import service as identity_service
from app.modules.ingestion import briefs, indexing, integrity, pdf, repository, scoring
from app.modules.ingestion.events import publish_resume_event
from app.modules.ingestion.models import Resume
from app.modules.talent import service as talent_service
from app.modules.talent.schemas import PersonProfile, ResolveResult
from app.platform import storage
from app.platform.celery_app import (
    AGENCY_ID_ARG,
    BRIEF_TASK,
    DEFAULT_QUEUE,
    INDEX_BACKFILL_TASK,
    MAX_RETRY_COUNTDOWN,
    RESCORE_TASK,
    TenantTask,
    celery_app,
)
from app.platform.config import settings
from app.platform.tenancy import agency_id_of, bind, guard_in_development

logger = structlog.get_logger()

EXTRACT_TASK_NAME = "workers.extract_task.extract_resume"
AI_TASK_NAME = "workers.ai_task.process_candidate_ai"
INDEX_TASK_NAME = "ingestion.index_person"
CHECK_TASK_NAME = "ingestion.check_unindexed"

# Sync engine for Celery workers: the application role, like the API (spec §6.2).
sync_engine = create_engine(
    settings.SYNC_DATABASE_URL,
    pool_pre_ping=True,
    pool_size=settings.WORKER_DB_POOL_SIZE,
    max_overflow=settings.WORKER_DB_MAX_OVERFLOW,
)
guard_in_development(sync_engine, settings.APP_ENV)
SyncSession = sessionmaker(bind=sync_engine)

QUOTA_EXCEEDED_MESSAGE = (
    "Gemini API daily quota reached (20 req/day on free tier). "
    "This resume was not processed. Quota resets at midnight PT. "
    "Upgrade to a paid Gemini API key to remove this limit."
)

# resumes.processing_step values (spec §4).
STEP_EXTRACT_TEXT = "extract_text"
STEP_EXTRACT_PROFILE = "extract_profile"
STEP_RESOLVE_PERSON = "resolve_person"
STEP_SCORE = "score"
STEP_SAVE = "save"
# Steps run by process_candidate_ai: a resume that failed at one of these already has its text,
# so a retry starts at the AI task (ingestion.service.retry_failed).
AI_STEPS = (STEP_EXTRACT_PROFILE, STEP_SCORE, STEP_RESOLVE_PERSON, STEP_SAVE)

# Retry delays (seconds) of the AI task: any failure, and a quota error whose provider gave no
# retry delay (the Gemini adapter used to wait 65 s between quota rounds itself).
AI_RETRY_DELAY = 60
QUOTA_RETRY_FALLBACK_DELAY = 65.0


def _resume_id_arg(args: tuple[Any, ...], kwargs: dict[str, Any]) -> str:
    return str(args[0] if args else kwargs.get("resume_id", "unknown"))


class ResumeTask(TenantTask):
    """A pipeline task: a :class:`TenantTask` whose sessions come from :data:`SyncSession`."""

    abstract = True

    def session_factory(self) -> Session:
        return SyncSession()

    def failure_agency(
        self, args: tuple[Any, ...], kwargs: dict[str, Any], resume_id: str
    ) -> uuid.UUID | None:
        """The agency a failed call ran for, or ``None`` (logged) if its ``agency_id`` is not a
        valid id: then nothing is written, since no agency can be trusted."""
        try:
            return self.agency_of(args, kwargs)
        except ValueError:
            logger.error("task_failed_with_invalid_agency_id", task=self.name, resume_id=resume_id)
            return None


# ── Dispatch ──────────────────────────────────────────────────
def enqueue_extraction(resume_id: uuid.UUID | str, agency_id: uuid.UUID) -> None:
    extract_resume.apply_async(
        args=(str(resume_id),), kwargs={AGENCY_ID_ARG: str(agency_id)}, queue="extract_queue"
    )


def enqueue_analysis(
    resume_id: uuid.UUID | str, agency_id: uuid.UUID, *, task_id: str | None = None
) -> None:
    process_candidate_ai.apply_async(
        args=(str(resume_id),),
        kwargs={AGENCY_ID_ARG: str(agency_id)},
        queue="ai_queue",
        task_id=task_id,
    )


# ── Step 1: PDF text extraction ───────────────────────────────
class ExtractTask(ResumeTask):
    abstract = True

    def on_failure(
        self,
        exc: Exception,
        task_id: str,
        args: tuple[Any, ...],
        kwargs: dict[str, Any],
        einfo: ExceptionInfo,
    ) -> None:
        resume_id = _resume_id_arg(args, kwargs)
        logger.error("task_failed", task=self.name, resume_id=resume_id, error=str(exc))
        agency_id = self.failure_agency(args, kwargs, resume_id)
        if agency_id is None:
            return

        with self.tenant_session(agency_id) as db:
            resume = repository.get_sync(db, uuid.UUID(resume_id))
            if resume:
                resume.retry_count += 1
                if resume.retry_count >= 3:
                    resume.status = "failed"
                    resume.error_message = str(exc)
                    publish_resume_event(
                        resume_id,
                        "failed",
                        {"error": str(exc)},
                        agency_id=agency_id,
                        campaign_id=resume.campaign_id,
                    )
                db.commit()


@celery_app.task(
    bind=True,
    base=ExtractTask,
    name=EXTRACT_TASK_NAME,
    max_retries=3,
    default_retry_delay=30,
    queue="extract_queue",
)
def extract_resume(self: ExtractTask, resume_id: str, agency_id: str | None = None) -> None:
    """Download PDF and extract text. Then enqueue AI processing."""
    agency = self.agency_from(agency_id)
    log = logger.bind(task="extract_resume", resume_id=resume_id)
    log.info("task_started")

    # Capture scalar values inside session scope to avoid DetachedInstanceError
    with self.tenant_session(agency) as db:
        resume = repository.get_sync(db, uuid.UUID(resume_id))
        if not resume:
            log.error("resume_not_found")
            return

        resume.status = "extracting"
        resume.processing_step = STEP_EXTRACT_TEXT
        resume.celery_task_id = self.request.id
        db.commit()

        # Read all needed values NOW, inside the session, before it closes
        original_filename = resume.original_filename
        storage_path = resume.storage_path
        campaign_id = resume.campaign_id

    try:
        publish_resume_event(
            resume_id,
            "extracting",
            {"filename": original_filename},
            agency_id=agency,
            campaign_id=campaign_id,
        )

        # Download from MinIO
        log.info("downloading_pdf", path=storage_path)
        pdf_bytes = storage.download_file(storage_path)

        if not pdf.is_valid_pdf(pdf_bytes):
            raise ValueError("Downloaded file is not a valid PDF")

        # Extract the visible text; hidden text is left out and recorded (E7-04)
        read = pdf.read_pdf(pdf_bytes)
        if read.has_text_layer:
            raw_text = pdf.clean_text(read.text)
            checked = integrity.assess(read)
        else:
            # Scanned PDF: OCR the rendered pages with the AI service (it reads what is visible)
            log.warning("scanned_pdf_detected", note="using gemini vision fallback")
            raw_text = get_ai_service().transcribe_page_images(pdf.render_pages_png(pdf_bytes))
            checked = integrity.assess(read, ocr_text=raw_text or "")

        if not raw_text or len(raw_text.strip()) < 50:
            raise ValueError("Could not extract meaningful text from PDF")

        log.info(
            "text_extracted",
            chars=len(raw_text),
            integrity_flags=[flag.kind for flag in checked.flags],
        )

        # Store the text and its check on the resume, in one transaction with the status
        with self.tenant_session(agency) as db:
            resume = repository.get_sync(db, uuid.UUID(resume_id))
            if not resume:
                raise ValueError("Resume not found")
            resume.status = "processing"
            resume.raw_text = raw_text
            checked.save(db, resume.id)
            db.commit()

        enqueue_analysis(resume_id, agency)
        log.info("ai_task_enqueued")

    except Exception as exc:
        log.error("extraction_failed", error=str(exc))
        if self.request.retries >= (self.max_retries or 0):
            # Max retries hit — mark as failed so it doesn't stay stuck in "extracting"
            with self.tenant_session(agency) as db:
                failed = repository.get_sync(db, uuid.UUID(resume_id))
                if failed:
                    failed.status = "failed"
                    failed.error_message = str(exc)
                    db.commit()
            publish_resume_event(
                resume_id,
                "failed",
                {"error": str(exc)},
                agency_id=agency,
                campaign_id=campaign_id,
            )
            return
        raise self.retry(exc=exc, countdown=30) from exc


# ── Step 2: AI extraction, scoring, Person resolution, dual write ──
def is_resume_content(extraction: ExtractionResult) -> bool:
    """
    Heuristic check: does the extracted data look like a real resume?
    Rejects documents that yield no identifiable candidate info.
    """
    has_name = bool(extraction.name and len(extraction.name.strip()) > 1)
    has_skills = bool(extraction.skills and len(extraction.skills) > 0)
    has_experience = bool(extraction.work_experience and len(extraction.work_experience) > 0)
    has_education = bool(extraction.education and len(extraction.education) > 0)
    has_email = bool(extraction.email)

    # Must have at least 2 of these signals to be considered a real resume
    signals = sum([has_name, has_skills, has_experience, has_education, has_email])
    return signals >= 2


def person_profile(extraction: ExtractionResult) -> PersonProfile:
    """The talent ``PersonProfile`` part of an AI extraction (the contact details are passed to
    ``resolve_person`` separately, as identifiers)."""
    return PersonProfile(
        full_name=extraction.name,
        github_url=extraction.github_url,
        linkedin_url=extraction.linkedin_url,
        skills=extraction.skills,
        education=extraction.education,
        work_experience=extraction.work_experience,
        certifications=extraction.certifications,
        projects=extraction.projects,
        years_of_experience=extraction.years_of_experience,
    )


def _require_resume(db: Session, rid: uuid.UUID) -> Resume:
    resume = repository.get_sync(db, rid)
    if not resume:
        raise ValueError("Resume not found")
    return resume


def _mark_failed(
    task: ResumeTask, agency_id: uuid.UUID, resume_id: str, error_message: str
) -> uuid.UUID | None:
    """Mark the resume ``failed``; returns its campaign id (the channel its event goes to), or
    ``None`` if the resume no longer exists (or is not this agency's)."""
    with task.tenant_session(agency_id) as db:
        resume = repository.get_sync(db, uuid.UUID(resume_id))
        if not resume:
            return None
        resume.status = "failed"
        resume.error_message = error_message
        db.commit()
        return resume.campaign_id


def _record_failed_step(
    task: ResumeTask, agency_id: uuid.UUID, resume_id: str, step: str, log: Any
) -> None:
    """Persist the step that just failed (its own transaction: the step's was rolled back).

    The status is left alone: the task retries, and ``AITask.on_failure`` sets ``failed`` once
    the retries are used up.
    """
    try:
        with task.tenant_session(agency_id) as db:
            resume = repository.get_sync(db, uuid.UUID(resume_id))
            if resume:
                resume.processing_step = step
                db.commit()
    except Exception as exc:  # never hide the original failure behind this one
        log.error("record_failed_step_failed", step=step, error=str(exc))


def _mark_quota_exceeded(
    task: ResumeTask, agency_id: uuid.UUID, resume_id: str, step: str, log: Any
) -> None:
    """Set ``quota_exceeded`` (and the step it stopped at) now, and tell the UI."""
    log.warning("quota_exceeded", resume_id=resume_id, step=step)
    with task.tenant_session(agency_id) as db:
        resume = repository.get_sync(db, uuid.UUID(resume_id))
        if not resume:
            return  # deleted meanwhile: no campaign page to tell
        resume.status = "quota_exceeded"
        resume.error_message = QUOTA_EXCEEDED_MESSAGE
        resume.processing_step = step
        db.commit()
        campaign_id = resume.campaign_id
    publish_resume_event(
        resume_id,
        "quota_exceeded",
        {"error": QUOTA_EXCEEDED_MESSAGE},
        agency_id=agency_id,
        campaign_id=campaign_id,
    )


def quota_retry_delay(exc: AIQuotaExceeded) -> float:
    """Seconds to wait before retrying after a quota error: the provider's retry delay when it
    gave one, at most :data:`~app.platform.celery_app.MAX_RETRY_COUNTDOWN` (a longer wait would
    outlast the broker's visibility timeout and run the retry twice), else
    :data:`QUOTA_RETRY_FALLBACK_DELAY`."""
    if exc.retry_after is not None and exc.retry_after > 0:
        return min(exc.retry_after, MAX_RETRY_COUNTDOWN)
    return QUOTA_RETRY_FALLBACK_DELAY


class AITask(ResumeTask):
    abstract = True

    def on_failure(
        self,
        exc: Exception,
        task_id: str,
        args: tuple[Any, ...],
        kwargs: dict[str, Any],
        einfo: ExceptionInfo,
    ) -> None:
        resume_id = _resume_id_arg(args, kwargs)
        logger.error("ai_task_failed", resume_id=resume_id, error=str(exc))
        agency_id = self.failure_agency(args, kwargs, resume_id)
        if agency_id is None:
            return
        campaign_id = _mark_failed(self, agency_id, resume_id, f"AI processing failed: {str(exc)}")
        if campaign_id is not None:  # a deleted resume has no campaign page to tell
            publish_resume_event(
                resume_id,
                "failed",
                {"error": str(exc)},
                agency_id=agency_id,
                campaign_id=campaign_id,
            )


@celery_app.task(
    bind=True,
    base=AITask,
    name=AI_TASK_NAME,
    max_retries=3,
    default_retry_delay=AI_RETRY_DELAY,
    queue="ai_queue",
)
def process_candidate_ai(self: AITask, resume_id: str, agency_id: str | None = None) -> None:
    """Analyse a resume and write its Application (spec §5.1).

    Steps, each safe to re-run (a retry runs the whole task again):

    1. ``extract_profile``: ``ai.extract_profile`` on the resume text. **Skipped** when
       ``resumes.extracted`` is set: the snapshot is reused. A new extraction is committed to
       ``resumes.extracted`` straight away, so a later failure never pays for it twice.
    2. ``score`` (E7-03, :mod:`app.modules.ingestion.scoring`): the campaign's brief (read first
       if it has none current), the resume's passages without identity, ``ai.assess_candidate``,
       the quote check against the passages and the resume's text, and the score computed from
       the verified verdicts. Not stored on its own; a retry rescores.
    3. ``resolve_person``: ``talent.resolve_person``, storing ``resumes.person_id``. **Skipped**
       when ``resumes.person_id`` is set (the stored result is read instead). ``resolve_person``
       is itself idempotent per resume.
    4. ``save``: ``hiring.upsert_application`` (a new application gets a fresh id) with the
       score's assessment, the scoring call's usage in ``ai_usage_daily``, and the resume's
       ``done`` status.

    Steps 3 and 4 are **one transaction**: the Person, its identifiers or conflict, the
    ``person_resumes`` row, ``resumes.person_id`` and the Application are committed together or
    not at all, so a failure at either step leaves nothing behind for the retry to duplicate.

    The text comes from ``resumes.raw_text`` (for a resume extracted before the read switch, the
    contract migration copied it there from the legacy candidate).

    **Why score before resolving** (spec §5.1 lists resolve first). ``resolve_person`` takes
    transaction-level advisory locks on the resume's email and phone, held until the commit.
    Scoring does not depend on the Person, so the two AI calls (seconds each, and the quota
    errors) happen before that transaction opens; it then holds the locks only for a few
    milliseconds of SQL. Resolving first would hold them across the Gemini scoring call, and
    every other upload of the same person (same email or phone) would wait behind it.

    **Failures.** ``processing_step`` is left at the failed step. A quota error sets
    ``quota_exceeded`` at once, publishes it and schedules the retry after the provider's retry
    delay (spec §5.5). Any other error is retried after :data:`AI_RETRY_DELAY` seconds; when the
    retries are used up, ``AITask.on_failure`` marks the resume ``failed``.
    """
    agency = self.agency_from(agency_id)
    log = logger.bind(task="process_candidate_ai", resume_id=resume_id)
    log.info("task_started")
    rid = uuid.UUID(resume_id)
    step = STEP_EXTRACT_PROFILE

    try:
        # ── The integrity guard (E7-04, spec EPIC-07 §7.4): a resume stored before the check,
        #    or a talent-pool copy of one, is checked before its text reaches a model ──
        try:
            integrity.ensure_checked(lambda: self.tenant_session(agency), rid)
        except integrity.PdfMissing as exc:
            log.warning("integrity_unchecked", reason="pdf_missing")
            campaign = _mark_failed(self, agency, resume_id, str(exc))
            if campaign is not None:
                publish_resume_event(
                    resume_id, "failed", {"error": str(exc)}, agency_id=agency, campaign_id=campaign
                )
            return

        # ── Load the inputs and mark the step (short transaction, no AI call inside) ──
        with self.tenant_session(agency) as db:
            resume = repository.get_sync(db, rid)
            if not resume:
                log.error("resume_not_found")
                return

            raw_text = resume.raw_text
            if not raw_text:
                raise ValueError("No raw text found for candidate")

            if hiring_service.get_campaign_source(db, resume.campaign_id) is None:
                raise ValueError("Campaign not found")

            snapshot = resume.extracted
            campaign_id = resume.campaign_id
            resume.status = "processing"  # back from quota_exceeded / pending on a retry
            resume.error_message = None
            resume.processing_step = step
            db.commit()

        ai = get_ai_service()

        # ── extract_profile ───────────────────────────────────────
        if snapshot is None:
            log.info("calling_gemini_extraction")
            extraction = ai.extract_profile(raw_text)
        else:
            log.info("extraction_snapshot_reused")
            extraction = ExtractionResult.model_validate(snapshot)
        log.info(
            "extraction_complete", name=extraction.name, skills_count=len(extraction.skills or [])
        )

        # Validate it's actually a resume
        if not is_resume_content(extraction):
            log.warning("not_a_resume", name=extraction.name, skills=extraction.skills)
            _mark_failed(
                self,
                agency,
                resume_id,
                "File does not appear to be a resume (no candidate info found)",
            )
            publish_resume_event(
                resume_id,
                "failed",
                {"error": "Not a resume — no candidate information could be extracted"},
                agency_id=agency,
                campaign_id=campaign_id,
            )
            return  # Stop here — do NOT retry, this is a data quality issue

        step = STEP_SCORE
        with self.tenant_session(agency) as db:
            resume = _require_resume(db, rid)
            if snapshot is None:
                resume.extracted = extraction.model_dump(mode="json")
            resume.processing_step = step
            db.commit()

        # ── score: verdicts on the campaign's brief, checked, computed (E7-03) ──
        brief = scoring.brief_for_scoring(
            lambda: self.tenant_session(agency), campaign_id, agency_id=agency
        )
        log.info("scoring_started", brief_version=brief.version)
        scored = scoring.assess(
            brief,
            person_profile(extraction),
            extraction.years_of_experience,
            raw_text,
            resume_id=rid,
        )
        computed = scored.assessment.computed
        log.info(
            "scoring_complete",
            score=computed.score,
            category=computed.category,
            brief_version=brief.version,
            quotes=scored.assessment.checked.quotes,
            quotes_dropped=scored.assessment.checked.dropped,
        )

        # ── resolve_person + save: one transaction, committed once ──
        step = STEP_RESOLVE_PERSON
        with self.tenant_session(agency) as db:
            resume = _require_resume(db, rid)
            resolution = _resolve_person(db, resume, extraction)

            step = STEP_SAVE
            application = hiring_service.upsert_application(
                db,
                campaign_id=resume.campaign_id,
                person_id=resolution.person_id,
                resume_id=rid,
                resume_uploaded_at=resume.uploaded_at,
                assessment=scored.assessment,
                summary=extraction.summary,
            )
            indexing.record_usage(db, agency, scored.meter)  # the scoring call (spec §8.4)
            resume.status = "done"
            resume.processing_step = None
            index = indexing.is_flagged(db, agency)  # E6-03: semantic_search on?
            db.commit()  # also releases resolve_person's advisory locks
            original_filename = resume.original_filename
            application_id = application.id

        log.info(
            "candidate_saved",
            name=extraction.name,
            score=computed.score,
            person_id=str(resolution.person_id),
            matched_existing=resolution.matched_existing,
        )

        # ── Publish SSE event ─────────────────────────────────────
        publish_resume_event(
            resume_id,
            "done",
            {
                "candidate_name": extraction.name,
                "score": computed.score,
                "category": computed.category,
                "filename": original_filename,
                # Added in E0-16 (additive): the Person the resume was attached to.
                "person_id": str(resolution.person_id),
                "matched_existing": resolution.matched_existing,
                # Added in E7-08 (additive): its application, for a blind campaign's label.
                "application_id": str(application_id),
            },
            agency_id=agency,
            campaign_id=campaign_id,
        )
        if index:
            _queue_indexing(resolution.person_id, agency, log)

    except AIQuotaExceeded as exc:
        # Show it now (the UI's "Quota Limit" state), then try again when the provider says so.
        _mark_quota_exceeded(self, agency, resume_id, step, log)
        if self.request.retries >= (self.max_retries or 0):
            log.warning("quota_retries_exhausted", step=step)
            return  # stays quota_exceeded; the retry-failed endpoint can re-queue it
        countdown = quota_retry_delay(exc)
        log.info("quota_retry_scheduled", countdown=countdown, step=step)
        raise self.retry(countdown=countdown) from exc

    except Exception as exc:
        log.error("ai_processing_failed", error=str(exc), step=step)
        _record_failed_step(self, agency, resume_id, step, log)
        raise self.retry(exc=exc, countdown=AI_RETRY_DELAY) from exc


def _resolve_person(db: Session, resume: Resume, extraction: ExtractionResult) -> ResolveResult:
    """Step ``resolve_person``: which Person the resume belongs to, stored as
    ``resumes.person_id``. Skipped when that is already set (the stored result is returned)."""
    if resume.person_id is not None:
        stored = talent_service.get_resolution(db, resume.id)
        if stored is not None:
            return stored
        # person_id was set without talent's record of it (not done by any current writer):
        # trust it rather than resolve again, and report the Person as already known.
        return ResolveResult(person_id=resume.person_id, matched_existing=True)

    result = talent_service.resolve_person(
        db,
        agency_id=agency_id_of(db),  # the task's agency (TenantTask binds the session)
        email=extraction.email,
        phone=extraction.phone,
        profile=person_profile(extraction),
        resume_id=resume.id,
        uploaded_at=resume.uploaded_at,
        default_region=settings.PHONE_DEFAULT_REGION,
    )
    resume.person_id = result.person_id
    return result


# ── Indexing for talent search (E6-03, spec EPIC-06-08 §6.7) ──
INDEX_MAX_RETRIES = 3


def enqueue_index_person(
    person_id: uuid.UUID | str, agency_id: uuid.UUID, *, countdown: float | None = None
) -> None:
    """Queue :func:`index_person` for the Person, in its agency (``countdown``: seconds to wait,
    the backfill's pacing)."""
    options: dict[str, Any] = {"queue": "ai_queue"}
    if countdown:
        options["countdown"] = countdown
    index_person.apply_async(
        args=(str(person_id),), kwargs={AGENCY_ID_ARG: str(agency_id)}, **options
    )


def _queue_indexing(person_id: uuid.UUID, agency_id: uuid.UUID, log: Any) -> None:
    """Queue the Person's indexing after the upload's transaction committed. A failure to queue
    is logged and never fails the upload: the daily check reports the Person."""
    try:
        enqueue_index_person(person_id, agency_id)
    except Exception as exc:
        log.error("index_enqueue_failed", person_id=str(person_id), error=str(exc))


@celery_app.task(
    bind=True,
    base=ResumeTask,
    name=INDEX_TASK_NAME,
    max_retries=INDEX_MAX_RETRIES,
    queue="ai_queue",
)
def index_person(
    self: ResumeTask, person_id: str, agency_id: str | None = None
) -> dict[str, object] | None:
    """Index one Person (:func:`app.modules.ingestion.indexing.index_person`): safe to run any
    number of times; a run with nothing changed makes no embedding call.

    **Failures.** A quota error is retried after the provider's retry delay
    (:func:`quota_retry_delay`, as the pipeline does), any other error after
    :data:`AI_RETRY_DELAY` seconds, :data:`INDEX_MAX_RETRIES` times; then, or at once for a
    misconfiguration (retrying cannot fix it), the task logs ``index_failed`` with a ``reason``
    and ends without raising. The Person stays as it was indexed before (or unindexed, which the
    daily check reports); the resume is never touched.
    """
    agency = self.agency_from(agency_id)
    log = logger.bind(task="index_person", person_id=person_id)
    retries = self.request.retries
    give_up = retries >= (self.max_retries or 0)
    try:
        outcome = indexing.index_person(
            lambda: self.tenant_session(agency), uuid.UUID(person_id), agency_id=agency
        )
    except indexing.IndexingMisconfigured as exc:
        log.error("index_failed", reason="misconfigured", error=str(exc))
        return None
    except AIQuotaExceeded as exc:
        if give_up:
            log.error("index_failed", reason="quota_exceeded", retries=retries)
            return None
        countdown = quota_retry_delay(exc)
        log.warning("index_quota_retry_scheduled", countdown=countdown, retries=retries)
        raise self.retry(countdown=countdown) from exc
    except Exception as exc:
        if give_up:
            log.error("index_failed", reason="error", error=str(exc), retries=retries)
            return None
        log.warning("index_retry_scheduled", error=str(exc), countdown=AI_RETRY_DELAY)
        raise self.retry(exc=exc, countdown=AI_RETRY_DELAY) from exc
    fields = outcome.log_fields()
    log.info("person_indexed", **fields)
    return fields


BRIEF_MAX_RETRIES = 3


@celery_app.task(
    bind=True,
    base=ResumeTask,
    name=BRIEF_TASK,
    max_retries=BRIEF_MAX_RETRIES,
    queue="ai_queue",
)
def read_campaign_brief(
    self: ResumeTask, campaign_id: str, agency_id: str | None = None
) -> dict[str, object] | None:
    """Read a campaign's brief (:func:`app.modules.ingestion.briefs.read_brief`, E7-02): safe to
    run any number of times; a run for a brief already read from the campaign's current role,
    description and skills makes no model call.

    **Failures.** A quota error is retried after the provider's retry delay, any other error
    after :data:`AI_RETRY_DELAY` seconds, :data:`BRIEF_MAX_RETRIES` times; then the brief is
    marked ``failed`` (the recruiter sees Retry; scoring keeps the last good version) and, if
    the campaign has none, the fallback brief is stored (spec EPIC-07 §5.2). The task ends
    without raising.
    """
    agency = self.agency_from(agency_id)
    campaign = uuid.UUID(campaign_id)
    log = logger.bind(task="read_campaign_brief", campaign_id=campaign_id)
    retries = self.request.retries
    give_up = retries >= (self.max_retries or 0)

    def fail(reason: str, **fields: object) -> None:
        fallback = briefs.give_up(lambda: self.tenant_session(agency), campaign)
        log.error("brief_failed", reason=reason, retries=retries, fallback=fallback, **fields)

    try:
        outcome = briefs.read_brief(lambda: self.tenant_session(agency), campaign, agency_id=agency)
    except AIQuotaExceeded as exc:
        if give_up:
            fail("quota_exceeded")
            return None
        countdown = quota_retry_delay(exc)
        log.warning("brief_quota_retry_scheduled", countdown=countdown, retries=retries)
        raise self.retry(countdown=countdown) from exc
    except Exception as exc:
        if give_up:
            fail("error", error=str(exc))
            return None
        log.warning("brief_retry_scheduled", error=str(exc), countdown=AI_RETRY_DELAY)
        raise self.retry(exc=exc, countdown=AI_RETRY_DELAY) from exc
    fields = outcome.log_fields()
    log.info("campaign_brief_read", **fields)
    return fields


# ── Rescoring (E7-03, spec EPIC-07 §6.6) ──
RESCORE_MAX_RETRIES = 3


@celery_app.task(
    bind=True,
    base=ResumeTask,
    name=RESCORE_TASK,
    max_retries=RESCORE_MAX_RETRIES,
    queue="ai_queue",
)
def rescore_application(
    self: ResumeTask, application_id: str, requested_by: str, agency_id: str | None = None
) -> dict[str, object] | None:
    """Score an application's current resume again against its campaign's brief
    (:mod:`app.modules.ingestion.scoring`), as ``requested_by`` asked: a new assessment, which
    becomes the application's score (``hiring.record_rescore``). One model call, or two when
    the resume's extraction isn't stored. An application or resume deleted meanwhile is
    skipped.

    **Failures.** A quota error is retried after the provider's retry delay, any other error
    after :data:`AI_RETRY_DELAY` seconds, :data:`RESCORE_MAX_RETRIES` times; then the old score
    stays and the task ends without raising.
    """
    agency = self.agency_from(agency_id)
    aid = uuid.UUID(application_id)
    log = logger.bind(task="rescore_application", application_id=application_id)
    retries = self.request.retries
    give_up = retries >= (self.max_retries or 0)

    def open_session() -> Session:
        return self.tenant_session(agency)

    try:
        with open_session() as db:
            target = hiring_service.get_rescore_target(db, aid)
        if target is None:
            log.info("rescore_skipped", reason="gone")
            return None
        # The integrity guard (E7-04, spec EPIC-07 §7.4): a resume stored before the check is
        # checked first; hidden text it held is removed and its extraction made again below.
        try:
            integrity.ensure_checked(open_session, target.resume_id)
        except integrity.PdfMissing:
            log.warning("rescore_skipped", reason="pdf_missing")
            return None
        with open_session() as db:
            resume = repository.get_sync(db, target.resume_id)
            if resume is None or not resume.raw_text:
                log.info("rescore_skipped", reason="gone")
                return None
            raw_text, snapshot = resume.raw_text, resume.extracted

        if snapshot is None:
            extraction = get_ai_service().extract_profile(raw_text)
            with open_session() as db:
                _require_resume(db, target.resume_id).extracted = extraction.model_dump(mode="json")
                db.commit()
        else:
            extraction = ExtractionResult.model_validate(snapshot)

        brief = scoring.brief_for_scoring(open_session, target.campaign_id, agency_id=agency)
        scored = scoring.assess(
            brief,
            person_profile(extraction),
            extraction.years_of_experience,
            raw_text,
            resume_id=target.resume_id,
            requested_by_user_id=uuid.UUID(requested_by),
        )
        with open_session() as db:
            current = hiring_service.record_rescore(db, aid, scored.assessment)
            indexing.record_usage(db, agency, scored.meter)
            db.commit()
    except AIQuotaExceeded as exc:
        if give_up:
            log.warning("rescore_failed", reason="quota_exceeded", retries=retries)
            return None
        countdown = quota_retry_delay(exc)
        log.warning("rescore_quota_retry_scheduled", countdown=countdown, retries=retries)
        raise self.retry(countdown=countdown) from exc
    except Exception as exc:
        if give_up:
            log.error("rescore_failed", reason="error", error=str(exc), retries=retries)
            return None
        log.warning("rescore_retry_scheduled", error=str(exc), countdown=AI_RETRY_DELAY)
        raise self.retry(exc=exc, countdown=AI_RETRY_DELAY) from exc
    computed = scored.assessment.computed
    fields: dict[str, object] = {
        "score": computed.score,
        "category": computed.category,
        "brief_version": brief.version,
        "current": current,
    }
    log.info("application_rescored", **fields)
    return fields


@celery_app.task(bind=True, base=ResumeTask, name=INDEX_BACKFILL_TASK, queue=DEFAULT_QUEUE)
def backfill_agency(
    self: ResumeTask,
    agency_id: str | None = None,
    rate: int | None = None,
    after: str | None = None,
    queued: int = 0,
) -> int:
    """Queue :func:`index_person` for the agency's People without chunks of the configured
    embedding model, ``rate`` a minute (default ``INDEX_BACKFILL_PEOPLE_PER_MINUTE``): one page
    of ``rate`` People, spread over the minute, then this task again a minute later for the next
    page (``after``: the last Person queued). Every countdown stays at a minute, far below the
    broker's visibility timeout. Stops when the agency's flag is off. Returns how many People it
    has queued so far."""
    agency = self.agency_from(agency_id)
    per_minute = rate or settings.INDEX_BACKFILL_PEOPLE_PER_MINUTE
    log = logger.bind(task="backfill_agency")
    with self.tenant_session(agency) as db:
        if not indexing.is_flagged(db, agency):
            log.info("backfill_stopped", reason="flag_off", queued=queued)
            return queued
        people = talent_service.people_to_index(
            db,
            agency_ids=[agency],
            model=get_ai_service().embedding_model,
            only_missing=True,
            after=uuid.UUID(after) if after else None,
            limit=per_minute,
        )
    interval = 60.0 / per_minute
    for i, (person_id, _) in enumerate(people):
        enqueue_index_person(person_id, agency, countdown=round(i * interval, 1) or None)
    total = queued + len(people)
    if len(people) == per_minute:
        backfill_agency.apply_async(
            kwargs={
                AGENCY_ID_ARG: str(agency),
                "rate": per_minute,
                "after": str(people[-1][0]),
                "queued": total,
            },
            queue=DEFAULT_QUEUE,
            countdown=60,
        )
        log.info("backfill_page_queued", queued=total, rate=per_minute)
    else:
        log.info("backfill_done", queued=total)
    return total


@celery_app.task(name=CHECK_TASK_NAME, queue=DEFAULT_QUEUE)
def check_unindexed() -> dict[str, dict[str, int]]:
    """The daily check (beat, spec §6.7): for every agency with ``semantic_search`` on, how many
    People with a profile have **no chunk** (``without_chunks``: an indexing that failed or
    never ran) and how many have chunks of **another model only** (``other_model_only``: a
    ``reindex`` is due after a model change). Logs ``unindexed_people`` (a warning, with a few
    ids) for an agency with either, ``index_check_ok`` otherwise, and returns the counts by
    agency slug. Reads each agency in a session bound to it, as the application role."""
    model = get_ai_service().embedding_model
    with SyncSession() as db:
        agencies = identity_service.agencies_with_feature_sync(db, indexing.SEARCH)
        if agencies:
            try:
                indexing.check_dimensions(db)
            except indexing.IndexingMisconfigured as exc:
                logger.error("index_misconfigured", error=str(exc))
    report: dict[str, dict[str, int]] = {}
    for agency in agencies:
        with SyncSession() as db:
            bind(db, agency.id)
            gaps = talent_service.index_gaps(db, agency.id, model=model)
        report[agency.slug] = {
            "without_chunks": gaps.without_chunks,
            "other_model_only": gaps.other_model_only,
        }
        fields = {
            "agency_id": str(agency.id),
            "agency": agency.slug,
            "model": model,
            **report[agency.slug],
            "sample": [str(person_id) for person_id in gaps.sample],
        }
        if gaps.without_chunks or gaps.other_model_only:
            logger.warning("unindexed_people", **fields)
        else:
            logger.info("index_check_ok", **fields)
    return report
