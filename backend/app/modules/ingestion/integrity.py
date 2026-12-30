"""Integrity checks (E7-04, spec EPIC-07 §7): hidden text and instructions aimed at the AI.

**At extraction** (``tasks.extract_resume``) the PDF is read by :func:`pdf.read_pdf`, which leaves
hidden characters out of the text (§7.1). :func:`assess` turns what it found into the resume's
integrity record (§7.3), stored in ``resume_integrity`` with the text:

- a ``hidden_text`` flag with up to three of the hidden runs (an OCR layer under a scanned page is
  left out, not flagged: see :mod:`app.modules.ingestion.pdf`);
- an ``instructions`` flag with up to three excerpts that read as instructions to an AI or a
  screener (``ai.service.find_instructions``, §7.2): hidden ones first, then visible ones of
  each page, or of the OCR text when the PDF was read by OCR (no page then). Visible text that
  matches stays in the text: a person reading the PDF sees it too;
- ``hidden_text``: the hidden runs, one per line, at most :data:`HIDDEN_TEXT_LIMIT` characters;
- ``checked`` false with ``reason = "scanned"`` when the text came from OCR, which reads only
  what is visible.

A flag never changes the score or the stage.

**Resumes stored before E7-04** (§7.4) have no record. :func:`check_stored` checks one from its
stored PDF, with no model call: when the PDF holds hidden text, the resume's ``raw_text`` is
replaced by the visible text and its extraction (``resumes.extracted``) is cleared, so it is
extracted again before it is scored. The backfill command (:mod:`check_integrity`) runs it on
every such resume; the AI task and the rescore run it first on a resume without a record (the
guard), so no unchecked text reaches a model. A scan read by OCR before E7-04 keeps its text,
which came from what was visible.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Final, Literal

import structlog
from sqlalchemy.orm import Session

from app.modules.ai.service import find_instructions
from app.modules.ingestion import pdf, repository
from app.platform import storage

logger = structlog.get_logger()

HIDDEN_TEXT_LIMIT: Final = 2000
MAX_EXCERPTS: Final = 3
EXCERPT_LIMIT: Final = 200
SCANNED: Final = "scanned"
SEEDED: Final = "seeded"

FlagKind = Literal["hidden_text", "instructions"]


@dataclass(frozen=True, slots=True)
class Excerpt:
    text: str
    page: int | None  # 1-based; None for text read by OCR
    hidden: bool


@dataclass(frozen=True, slots=True)
class Flag:
    kind: FlagKind
    excerpts: tuple[Excerpt, ...]


@dataclass(frozen=True, slots=True)
class Integrity:
    """A resume's integrity record (``resume_integrity``)."""

    checked: bool
    reason: str | None = None
    flags: tuple[Flag, ...] = ()
    hidden_text: str | None = None

    def flags_json(self) -> list[dict[str, Any]]:
        return [
            {
                "kind": flag.kind,
                "excerpts": [
                    {"text": e.text, "page": e.page, "hidden": e.hidden} for e in flag.excerpts
                ],
            }
            for flag in self.flags
        ]

    def save(self, db: Session, resume_id: uuid.UUID) -> None:
        repository.save_integrity_sync(
            db,
            resume_id,
            checked=self.checked,
            reason=self.reason,
            flags=self.flags_json(),
            hidden_text=self.hidden_text,
        )


def seeded() -> Integrity:
    """The record of a seeded resume: generated text, no PDF to check."""
    return Integrity(checked=False, reason=SEEDED)


def assess(read: pdf.PdfText, *, ocr_text: str | None = None) -> Integrity:
    """The integrity record of a PDF read by :func:`pdf.read_pdf`. ``ocr_text``: the text OCR
    read, when the text layer had too little (then that is the visible text scanned for
    instructions, and the record says the PDF was not checked)."""
    flagged = [run for run in read.hidden if not run.ocr_layer]
    flags: list[Flag] = []
    if flagged:
        flags.append(
            Flag(
                "hidden_text",
                tuple(
                    Excerpt(run.text[:EXCERPT_LIMIT], run.page, True)
                    for run in flagged[:MAX_EXCERPTS]
                ),
            )
        )
    instructions = [
        Excerpt(found, run.page, True) for run in flagged for found in find_instructions(run.text)
    ]
    if ocr_text is None:
        instructions += [
            Excerpt(found, number, False)
            for number, page in enumerate(read.pages, start=1)
            for found in find_instructions(page)
        ]
    else:
        instructions += [Excerpt(found, None, False) for found in find_instructions(ocr_text)]
    if instructions:
        flags.append(Flag("instructions", tuple(instructions[:MAX_EXCERPTS])))
    hidden = "\n".join(run.text for run in flagged)[:HIDDEN_TEXT_LIMIT] or None
    scanned = ocr_text is not None
    return Integrity(
        checked=not scanned,
        reason=SCANNED if scanned else None,
        flags=tuple(flags),
        hidden_text=hidden,
    )


# ── Resumes stored before the check (§7.4) ────────────────────
Outcome = Literal["checked", "already_checked", "gone", "pdf_missing"]


@dataclass(frozen=True)
class StoredCheck:
    """What :func:`check_stored` did with one resume."""

    resume_id: uuid.UUID
    outcome: Outcome
    integrity: Integrity | None = None
    text_removed: bool = False  # hidden text taken out of raw_text, extraction cleared
    flags: list[FlagKind] = field(default_factory=list)


class PdfMissing(Exception):
    """The resume's PDF is not stored or can't be read, so its text can't be checked."""


def check_stored(
    open_session: Callable[[], Session], resume_id: uuid.UUID, *, dry_run: bool = False
) -> StoredCheck:
    """Check a stored resume that has no integrity record (see the module docstring).
    ``open_session`` gives a new session bound to the resume's agency. A resume already checked
    is left alone (``already_checked``, one query); a deleted one is ``gone``; one whose PDF is
    not stored, or can't be read, is ``pdf_missing`` and nothing is written. ``dry_run``: check, write nothing."""
    with open_session() as db:
        resume = repository.get_sync(db, resume_id)
        if resume is None:
            return StoredCheck(resume_id, "gone")
        if repository.get_integrity_sync(db, resume_id) is not None:
            return StoredCheck(resume_id, "already_checked")
        storage_path, raw_text = resume.storage_path, resume.raw_text

    pdf_bytes = storage.download_file_if_stored(storage_path)
    try:
        if pdf_bytes is None or not pdf.is_valid_pdf(pdf_bytes):
            raise ValueError("not stored" if pdf_bytes is None else "not a PDF")
        read = pdf.read_pdf(pdf_bytes)
    except ValueError as exc:
        logger.warning("integrity_pdf_missing", resume_id=str(resume_id), error=str(exc))
        return StoredCheck(resume_id, "pdf_missing")
    if read.has_text_layer:
        found = assess(read)
        visible = pdf.clean_text(read.text)
        text_removed = bool(read.hidden) and visible != raw_text
    else:  # read by OCR when it was uploaded: its text is what was visible
        found = assess(read, ocr_text=raw_text or "")
        visible, text_removed = raw_text or "", False
    checked = StoredCheck(
        resume_id, "checked", found, text_removed, [flag.kind for flag in found.flags]
    )
    if dry_run:
        return checked

    with open_session() as db:
        resume = repository.get_sync(db, resume_id)
        if resume is None:
            return StoredCheck(resume_id, "gone")
        if repository.get_integrity_sync(db, resume_id) is not None:  # checked meanwhile
            return StoredCheck(resume_id, "already_checked")
        if text_removed:
            resume.raw_text = visible
            resume.extracted = None  # stale: made from text that held hidden characters
        found.save(db, resume_id)
        db.commit()
    logger.info(
        "integrity_checked",
        resume_id=str(resume_id),
        text_removed=text_removed,
        flags=checked.flags,
    )
    return checked


def ensure_checked(open_session: Callable[[], Session], resume_id: uuid.UUID) -> Outcome:
    """The guard before a stored resume reaches a model (§7.4): check it if it has no record.
    Raises :class:`PdfMissing` when it can't be checked."""
    outcome = check_stored(open_session, resume_id).outcome
    if outcome == "pdf_missing":
        raise PdfMissing("The resume's PDF is missing or unreadable, so its text can't be checked")
    return outcome
