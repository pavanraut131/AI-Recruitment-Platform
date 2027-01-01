"""ingestion resources of the ``/api/v2`` API (EPIC-01 spec §6): resumes, uploads and the
progress events.

Public, like ``schemas.py`` (import-linter allows ``app.modules.<name>.schemas_v2``). Kept apart
from the frozen v1 schemas so the class names, which are the v2 OpenAPI component names, can be
plain resource names.
"""

import enum
import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

from app.modules.hiring.schemas_v2 import ApplicationCategory
from app.platform.pagination import Page


class ResumeStatus(str, enum.Enum):
    """``pending`` (queued) → ``extracting`` (PDF text) → ``processing`` (AI) → ``done``; or
    ``failed`` / ``quota_exceeded`` (the AI provider's quota; retry later)."""

    pending = "pending"
    extracting = "extracting"
    processing = "processing"
    done = "done"
    failed = "failed"
    quota_exceeded = "quota_exceeded"


class ProcessingStep(str, enum.Enum):
    """The step in progress, or the one that failed."""

    extract_text = "extract_text"
    extract_profile = "extract_profile"
    resolve_person = "resolve_person"
    score = "score"
    save = "save"


class Resume(BaseModel):
    id: uuid.UUID
    campaign_id: uuid.UUID
    filename: str
    size_bytes: int
    status: ResumeStatus
    processing_step: ProcessingStep | None
    error_message: str | None
    retry_count: int
    application_id: uuid.UUID | None = Field(
        description="The application the resume belongs to, once it is scored."
    )
    uploaded_at: datetime
    updated_at: datetime


class IntegrityFlagKind(str, enum.Enum):
    """``hidden_text``: text the PDF holds but doesn't show (removed before any model saw it);
    ``instructions``: text that reads as instructions to an AI or a screener."""

    hidden_text = "hidden_text"
    instructions = "instructions"


class IntegrityReason(str, enum.Enum):
    """Why a resume's text layer was not checked: ``scanned`` (read by OCR, which sees only what
    is visible) or ``seeded`` (a seeded resume with no PDF)."""

    scanned = "scanned"
    seeded = "seeded"


class IntegrityExcerpt(BaseModel):
    text: str = Field(description="At most 200 characters.")
    page: int | None = Field(description="1-based; null for text read by OCR.")
    hidden: bool = Field(description="The excerpt was hidden in the PDF (and removed).")


class IntegrityFlag(BaseModel):
    kind: IntegrityFlagKind
    excerpts: list[IntegrityExcerpt] = Field(description="At most three.")


class Integrity(BaseModel):
    """A resume's integrity check (E7-04, spec EPIC-07 §7). A flag is for a person to look at;
    it never changes the score or the stage."""

    checked: bool = Field(description="False when the text layer couldn't be checked (reason).")
    reason: IntegrityReason | None
    flags: list[IntegrityFlag]
    hidden_text: str | None = Field(
        description="The hidden text removed from the resume's text, at most 2,000 characters."
    )
    dismissed: bool = Field(
        default=False, description="A person dismissed the flags for this application."
    )


class ResumePage(Page[Resume]):
    pass


class RejectedFile(BaseModel):
    filename: str
    reason: str = Field(description="Why it was not accepted (type, size, duplicate, ...).")


class UploadResult(BaseModel):
    accepted: list[Resume] = Field(description="Stored and queued for processing.")
    rejected: list[RejectedFile]


class RetryResult(BaseModel):
    retried: list[uuid.UUID] = Field(description="The resumes queued again.")


RESUME_EVENT = "resume_update"
"""The campaign stream's event for a resume's status change (data: :class:`ResumeEvent`)."""


class ResumeEvent(BaseModel):
    """The data of a ``resume_update`` event: a resume of the campaign changed status. Every
    field is always present; those a status does not carry are ``null``: ``filename``
    (``extracting``, ``done``), ``error`` (``failed``, ``quota_exceeded``), and for ``done`` the
    scoring summary, the Person the resume was attached to and the application.

    In a blind campaign (E7-08) everyone watching gets ``filename`` "Resume.pdf" and the
    application's label ("Candidate 4F2A") for ``candidate_name``: a live event is never
    revealed, the lists are."""

    model_config = ConfigDict(extra="ignore")

    resume_id: uuid.UUID
    status: ResumeStatus
    filename: str | None = None
    error: str | None = None
    candidate_name: str | None = None
    score: float | None = None
    category: ApplicationCategory | None = None
    person_id: uuid.UUID | None = None
    matched_existing: bool | None = Field(
        default=None, description="Whether the Person existed before this resume (done only)."
    )
    application_id: uuid.UUID | None = Field(
        default=None, description="The application the resume is part of now (done only)."
    )


class ConnectedEvent(BaseModel):
    """The data of the first event, ``connected``: the stream is subscribed."""

    campaign_id: uuid.UUID
