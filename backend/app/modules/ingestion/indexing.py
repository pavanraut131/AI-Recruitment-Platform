"""Indexing People for talent search (spec EPIC-06-08 §6.7, E6-03): the work behind the
``ingestion.index_person`` task, the backfill and the daily check.

Indexing lives in ``ingestion`` because it needs both ``talent`` (the profile, its chunks) and
``ai`` (the embeddings), and ``talent`` is a leaf module that may not import ``ai``
(``.importlinter``, contract ``leaf-modules``). The Celery tasks that run it are in
:mod:`app.modules.ingestion.tasks`; the operator command is :mod:`app.modules.ingestion.reindex`.

:func:`index_person` (one Person, in the agency its sessions are bound to):

1. **Read** (one short transaction): the agency's ``semantic_search`` flag (off: nothing is sent
   to the provider, spec §13), the vector column's size against ``EMBEDDING_DIMENSIONS``
   (:class:`IndexingMisconfigured`: no call is made), the Person's profile, the raw text and the
   extraction summary of the resume the profile came from, and the Person's stored chunks.
2. **Chunk** (``talent.build_chunks``, pure) and hash each chunk with the configured embedding
   model (``Chunk.content_hash``).
3. **Embed only what changed**: the chunks whose hash no stored chunk of this Person has, in one
   batched ``embed_documents`` call (none when nothing changed: a second run makes no call). The
   provider's usage goes to ``ai_usage_daily`` at once, in its own transaction: it was spent
   whether or not the write below succeeds.
4. **Replace** the Person's chunks in one transaction (``talent.replace_chunks``: keep the
   unchanged rows, update the changed ones, insert the new, delete the stale), under a lock on the
   Person's row; skipped as ``superseded`` when the profile changed since step 1 (the upload that
   changed it queued its own indexing).

Errors are the caller's: the task retries quota errors after the provider's delay and anything
else after a minute, then logs ``index_failed``. Indexing never touches the resume, so an upload
stays ``done`` whatever happens here.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Final, Literal

from sqlalchemy.orm import Session

from app.modules.ai.schemas import Embedding
from app.modules.ai.service import AIService, UsageMeter, get_ai_service, metered
from app.modules.identity import service as identity_service
from app.modules.identity.schemas import Feature
from app.modules.ingestion import repository
from app.modules.talent import service as talent_service
from app.modules.talent.schemas import Chunk
from app.platform.config import settings

SEARCH: Final = Feature.semantic_search

Status = Literal["indexed", "flag_off", "gone", "no_resume", "superseded"]


class IndexingMisconfigured(Exception):
    """Indexing cannot run as configured (e.g. ``EMBEDDING_DIMENSIONS`` is not the vector
    column's size). Retrying does not help: an operator must fix the configuration."""


@dataclass(frozen=True, slots=True)
class IndexOutcome:
    """What :func:`index_person` did, for the task's log line and the tests."""

    status: Status
    chunks: int = 0
    embedded: int = 0
    requests: int = 0
    embedding_tokens: int = 0
    inserted: int = 0
    updated: int = 0
    deleted: int = 0
    kept: int = 0

    def log_fields(self) -> dict[str, object]:
        return {
            "status": self.status,
            "chunks": self.chunks,
            "embedded": self.embedded,
            "requests": self.requests,
            "embedding_tokens": self.embedding_tokens,
            "inserted": self.inserted,
            "updated": self.updated,
            "deleted": self.deleted,
            "kept": self.kept,
        }


def check_dimensions(db: Session) -> None:
    """Refuse (:class:`IndexingMisconfigured`) when the ``EMBEDDING_DIMENSIONS`` setting is not
    the size of the vector column in this database: the column would refuse every vector."""
    column = talent_service.embedding_column_dimensions(db)
    if column != settings.EMBEDDING_DIMENSIONS:
        raise IndexingMisconfigured(
            f"EMBEDDING_DIMENSIONS is {settings.EMBEDDING_DIMENSIONS} but "
            f"profile_chunks.embedding holds {column} dimensions: set EMBEDDING_DIMENSIONS="
            f"{column}, or change the column (a migration) and re-index everyone"
        )


def is_flagged(db: Session, agency_id: uuid.UUID) -> bool:
    """Whether the agency has ``semantic_search`` on (indexing is off for it otherwise)."""
    return identity_service.agency_has_feature_sync(db, agency_id, SEARCH)


def record_usage(db: Session, agency_id: uuid.UUID, meter: UsageMeter) -> None:
    """Add what the metered calls used to the agency's counters for today (UTC), per model.
    Flushes; the caller commits."""
    by_model = meter.by_model()
    if by_model:
        repository.add_usage_sync(db, agency_id, datetime.now(UTC).date(), by_model.values())


def _embed(ai: AIService, chunks: Sequence[Chunk]) -> list[Embedding]:
    """One batched call (the provider splits it at its batch size); each chunk titled with its
    section, as the provider's document prefix asks (spec §6.2)."""
    return ai.embed_documents([c.text for c in chunks], [c.section for c in chunks])


def index_person(
    open_session: Callable[[], Session], person_id: uuid.UUID, *, agency_id: uuid.UUID
) -> IndexOutcome:
    """Index one Person (see the module docstring). ``open_session`` gives a new session bound
    to ``agency_id`` (the task's ``tenant_session``)."""
    ai = get_ai_service()
    model = ai.embedding_model

    # 1. Read.
    with open_session() as db:
        if not is_flagged(db, agency_id):
            return IndexOutcome("flag_off")
        check_dimensions(db)
        source = talent_service.index_source(db, person_id)
        if source is None:
            return IndexOutcome("gone")
        if source.latest_resume_id is None:
            return IndexOutcome("no_resume")
        resume = repository.get_sync(db, source.latest_resume_id)
        raw_text = resume.raw_text if resume is not None else None
        extracted = resume.extracted if resume is not None else None
        summary = extracted.get("summary") if isinstance(extracted, dict) else None
        stored = talent_service.stored_chunks(db, person_id)

    # 2. Chunk and hash.
    chunks = talent_service.build_chunks(
        source.profile, raw_text, summary=summary if isinstance(summary, str) else None
    )
    hashes = [chunk.content_hash(model) for chunk in chunks]
    vectors: dict[bytes, list[float]] = {
        s.content_hash: s.embedding for s in stored if s.embedding_model == model
    }

    # 3. Embed what no stored chunk has (each new text once).
    missing: dict[bytes, Chunk] = {}
    for chunk, digest in zip(chunks, hashes, strict=True):
        if digest not in vectors:
            missing.setdefault(digest, chunk)
    with metered() as meter:
        embeddings = _embed(ai, list(missing.values())) if missing else []
    for digest, embedding in zip(missing, embeddings, strict=True):
        if embedding.model != model:
            raise IndexingMisconfigured(f"asked for {model} vectors, got {embedding.model}")
        vectors[digest] = embedding.values
    usage = meter.total
    if usage.calls:
        with open_session() as db:
            record_usage(db, agency_id, meter)
            db.commit()

    # 4. Replace, in one transaction.
    with open_session() as db:
        result = talent_service.replace_chunks(
            db,
            person_id,
            source_resume_id=source.latest_resume_id,
            embedding_model=model,
            chunks=[(chunk, vectors[digest]) for chunk, digest in zip(chunks, hashes, strict=True)],
            profile_version=source.updated_at,
        )
        db.commit()

    counts = {
        "chunks": len(chunks),
        "embedded": len(missing),
        "requests": usage.calls,
        "embedding_tokens": usage.embedding_tokens,
    }
    if result is None:
        return IndexOutcome("gone", **counts)
    if result.superseded:
        return IndexOutcome("superseded", **counts)
    return IndexOutcome(
        "indexed",
        **counts,
        inserted=result.inserted,
        updated=result.updated,
        deleted=result.deleted,
        kept=result.kept,
    )
