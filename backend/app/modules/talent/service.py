"""talent public interface: decide which Person a resume belongs to (EPIC-00 spec §5.3–5.4).

Other modules call :func:`resolve_person` (and use the types in ``app.modules.talent.schemas``);
they never touch talent's tables. The callers are the upload pipeline (E0-16) and the seed
generator (``app.devtools.seed``; until E0-20 also the backfill), all running a synchronous
``Session``. The rediscovery agent (E8-04) searches with :func:`search_sync` and reads the
People's stored chunks with :func:`profile_chunks` (and :func:`normalise_terms`, the index's
term normalisation, for its coverage check). The verification
(``app.modules.ingestion.verify_people_applications``) reads
through the functions under "Reads for the verification", and the tenancy backfill
(``app.modules.ingestion.backfill_tenancy``, E2-02) fills talent's tables through
:func:`fill_tenancy_batch`. The ``/api/v2`` people endpoints
(``app.api.v2``, E1-02) read through the functions under "People (v2)", with the request's
``AsyncSession``.

Matching policy: ADR 0004 and its 2026-10-16 amendment (phones without a country code).

**Search chunks (E6-02, spec EPIC-06-08 §6.1).** :func:`build_chunks` (pure, from
:mod:`app.modules.talent.chunks`) turns a profile into the ``Chunk`` values of
``app.modules.talent.schemas`` that the search index (``profile_chunks``) stores; the indexing
task (E6-03) embeds them through ``ai`` and writes them back through talent.

**Transactions.** :func:`resolve_person` works inside the caller's transaction and never commits:
the caller commits (or rolls back) together with its own writes, so a Person is never created for
a resume whose processing then fails. The advisory locks it takes are held until that commit, so
callers should commit promptly after it returns. It needs ``READ COMMITTED`` (Postgres' default):
each statement must see rows committed while it waited for a lock.

**Tenancy (E2-01 to E2-03).** :func:`resolve_person` works within one agency: the caller passes
it (``agency_id``, the agency its session is bound to, ``app.platform.tenancy.agency_id_of``) and
it must be the session's (:class:`~app.platform.tenancy.TenantMismatch` otherwise). Every row it
inserts (the Person, its identifiers, a conflict, the resume's resolution) gets that agency; its
lookups (identifiers, the Person it locks, the stored resolution) are filtered to it with
``tenant_filter``, which matches ``UNIQUE(agency_id, kind, value_normalized)``; and its
advisory-lock keys start with the agency (``agency_id:kind:value``), so two agencies never wait
on each other's locks and the same human in two agencies is two People (spec §3.4). Row-level
security (E2-04) holds the same line underneath.
"""

import re
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import structlog
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from app.modules.talent import repository
from app.modules.talent import schemas_v2 as v2
from app.modules.talent import search as _search
from app.modules.talent.chunks import build_chunks as build_chunks
from app.modules.talent.identity import classify_phone, normalize_email, normalize_phone
from app.modules.talent.index_store import IndexGaps as IndexGaps
from app.modules.talent.index_store import IndexSource as IndexSource
from app.modules.talent.index_store import ReplaceResult as ReplaceResult
from app.modules.talent.index_store import StoredChunk as StoredChunk
from app.modules.talent.index_store import (
    embedding_column_dimensions as embedding_column_dimensions,
)
from app.modules.talent.index_store import index_gaps as index_gaps
from app.modules.talent.index_store import index_source as index_source
from app.modules.talent.index_store import people_to_index as people_to_index
from app.modules.talent.index_store import profile_chunks as profile_chunks
from app.modules.talent.index_store import replace_chunks as replace_chunks
from app.modules.talent.index_store import stored_chunks as stored_chunks
from app.modules.talent.models import IdentityConflict, Person, PersonIdentifier, PersonResume
from app.modules.talent.schemas import PersonProfile, ResolveResult
from app.modules.talent.search import PersonScoring as PersonScoring
from app.modules.talent.search import SearchHit as SearchHit
from app.modules.talent.search import SearchMethod as SearchMethod
from app.modules.talent.text import normalise_terms as normalise_terms
from app.platform.config import settings
from app.platform.tenancy import TenantMismatch, agency_id_of

logger = structlog.get_logger()

EMAIL = "email"
PHONE = "phone"

# person_identifiers.value_normalized / raw_value are varchar(320).
_MAX_IDENTIFIER_LENGTH = 320

_STRING_LIMITS = {"full_name": 255, "github_url": 500, "linkedin_url": 500}
_PROFILE_FIELDS = tuple(PersonProfile.model_fields)


@dataclass(frozen=True)
class _Identifier:
    kind: str
    value: str  # normalised
    raw: str
    # Option A (ADR 0004 amendment): stored, but never used to match.
    inferred: bool

    @property
    def key(self) -> tuple[str, str]:
        return (self.kind, self.value)


def _lock_key(agency_id: uuid.UUID, ident: _Identifier) -> str:
    """The advisory-lock key of an identifier: per agency (spec §3.4)."""
    return f"{agency_id}:{ident.kind}:{ident.value}"


def resolve_person(
    session: Session,
    *,
    agency_id: uuid.UUID,
    email: str | None,
    phone: str | None,
    profile: PersonProfile,
    resume_id: uuid.UUID,
    uploaded_at: datetime,
    default_region: str,
) -> ResolveResult:
    """Attach a resume to an existing Person or create one, and refresh the Person's profile.

    ``agency_id`` is the agency the resume belongs to, and must be the one ``session`` is bound
    to (``TenantMismatch`` otherwise): matching, the locks and every row written stay within it
    (see the module docstring).

    ``email`` and ``phone`` are the raw values from the resume; they are normalised here
    (``talent.identity``). ``default_region`` is normally ``settings.PHONE_DEFAULT_REGION``.
    ``uploaded_at`` (timezone-aware) is when the resume was uploaded: it decides which resume's
    profile wins, whatever order resumes are processed in.

    Rules (spec §5.3). Only *match-eligible* identifiers match: every valid email, and a phone
    written with its country code or that is a mobile number (``identity.classify_phone``). An
    *inferred* phone is stored for the Person but never matches anyone.

    - Nothing matches, or no usable identifiers: create a Person.
    - Every match is the same Person: attach to it and add the identifiers it lacks.
    - The email matches Person A and the phone Person B: attach to **A** and record an
      ``identity_conflicts`` row. People are never merged.

    An identifier already stored for a *different* Person of the agency (an inferred phone, or
    the phone of a conflict) is not added: ``UNIQUE(agency_id, kind, value_normalized)`` allows
    one owner per value in an agency.

    Idempotent per ``resume_id``: once a resume is resolved (and committed), calling again
    returns the stored result and changes nothing, even with different arguments.

    Concurrency (spec §5.4): before reading anything it takes a transaction-level advisory lock
    on the resume and on every normalised identifier of the agency (``agency_id:kind:value``),
    in one global order, so concurrent calls that share any identifier in the same agency run
    one after the other. Should an insert still hit the unique
    constraint, the attempt is rolled back to a savepoint, re-read and retried once.
    """
    if uploaded_at.tzinfo is None:
        raise ValueError("uploaded_at must be timezone-aware")
    if agency_id != agency_id_of(session):
        raise TenantMismatch(
            f"resolve_person for agency {agency_id} on a session of {agency_id_of(session)}"
        )

    identifiers = _normalise(email, phone, default_region)
    repository.take_advisory_locks(
        session, [f"resume:{resume_id}", *(_lock_key(agency_id, ident) for ident in identifiers)]
    )
    args: dict[str, Any] = {
        "agency_id": agency_id,
        "identifiers": identifiers,
        "profile": profile,
        "resume_id": resume_id,
        "uploaded_at": uploaded_at,
    }
    try:
        with session.begin_nested():
            return _resolve_locked(session, **args)
    except IntegrityError as exc:
        # The locks make this unreachable for writers that go through resolve_person; it guards
        # against one that does not. The savepoint is rolled back, so re-reading sees the row.
        logger.warning(
            "resolve_person_unique_violation_retry",
            resume_id=str(resume_id),
            constraint=getattr(getattr(exc.orig, "diag", None), "constraint_name", None),
        )
    with session.begin_nested():
        return _resolve_locked(session, **args)


def get_resolution(session: Session, resume_id: uuid.UUID) -> ResolveResult | None:
    """The stored result of resolving ``resume_id``, or ``None`` if it was never resolved.

    A plain read: no locks, no writes. For callers that already know the resume is resolved
    (the pipeline skips :func:`resolve_person` when ``resumes.person_id`` is set) and still
    need the result, e.g. ``matched_existing``.
    """
    done = repository.get_person_resume(session, resume_id)
    if done is None:
        return None
    return ResolveResult(
        person_id=done.person_id,
        matched_existing=done.matched_existing,
        conflict_id=done.conflict_id,
    )


def latest_resume_id(session: Session, person_id: uuid.UUID) -> uuid.UUID | None:
    """The resume the Person's current profile came from (``people.latest_resume_id``), or
    ``None`` for no such Person in the session's agency or a profile with no recorded source.
    The resume itself may since have been deleted with its campaign (ingestion's to check)."""
    return repository.latest_resume_id(session, person_id)


def link_copied_resume(
    session: Session, *, resume_id: uuid.UUID, person_id: uuid.UUID, uploaded_at: datetime
) -> None:
    """Record a copy of one of the Person's resumes (E8-05: an agent approval copies it into a
    campaign) as resolved to them, as an existing Person (``person_resumes``), so the pipeline
    reads the resolution instead of resolving again. Idempotent; in the caller's transaction.

    The profile is **not** touched: the copy has its source's text and upload time, and the
    profile already came from the source. So the copy never becomes ``latest_resume_id``, and
    deleting it (with its application or campaign) leaves the Person as they were."""
    repository.insert_person_resume_if_absent(
        session,
        agency_id=agency_id_of(session),
        resume_id=resume_id,
        person_id=person_id,
        uploaded_at=uploaded_at,
    )


def has_match_eligible_identifier(
    *, email: str | None, phone: str | None, default_region: str
) -> bool:
    """Whether a resume with these raw contact details has an identifier that can match a
    Person (spec §5.3): a valid email, or a match-eligible phone (ADR 0004 amendment, option A).
    An inferred phone does not count. Pure; used by the verification (spec §6.3)."""
    return any(not ident.inferred for ident in _normalise(email, phone, default_region))


# ── Reads for the verification (spec §6.3) ────────────────────
@dataclass(frozen=True)
class TalentCounts:
    people: int
    identifiers: int
    identity_conflicts: int
    resolved_resumes: int


def counts(session: Session) -> TalentCounts:
    return TalentCounts(**repository.table_counts(session))


def person_ids(session: Session) -> set[uuid.UUID]:
    return repository.person_ids(session)


def resolutions(session: Session) -> dict[uuid.UUID, uuid.UUID]:
    """``resume_id -> person_id`` for every resolved resume (``person_resumes``)."""
    return repository.resolutions(session)


def duplicate_identifiers(session: Session) -> list[tuple[uuid.UUID | None, str, str, int]]:
    """``(agency_id, kind, value_normalized, rows)`` stored more than once in one agency. Always
    empty while ``UNIQUE(agency_id, kind, value_normalized)`` exists; checked anyway, it is what
    matching relies on. The same value in two agencies is two People, by design."""
    return repository.duplicate_identifiers(session)


def person_agencies(session: Session) -> dict[uuid.UUID, uuid.UUID | None]:
    """``person_id -> agency_id`` of every Person."""
    return repository.person_agencies(session)


def agency_census(session: Session) -> dict[str, dict[uuid.UUID | None, int]]:
    """``table -> {agency_id: rows}`` for talent's four tables (``None``: no agency yet)."""
    return repository.agency_census(session)


# ── Tenancy backfill (``app.modules.ingestion.backfill_tenancy``, E2-02) ──
TENANCY_TABLES: tuple[str, ...] = repository.TENANCY_TABLES


def fill_tenancy_batch(
    session: Session, table: str, *, agency_id: uuid.UUID, after: uuid.UUID | None, limit: int
) -> list[uuid.UUID]:
    """One backfill batch of ``table`` (one of :data:`TENANCY_TABLES`): the next ``limit`` rows
    after ``after`` (by primary key) without an agency get ``agency_id``. Returns the keys
    updated, ascending (empty: the table is done after ``after``). Does not commit."""
    return repository.fill_tenancy_batch(
        session, table, agency_id=agency_id, after=after, limit=limit
    )


def count_tenancy_gaps(session: Session, table: str) -> int:
    """Rows of ``table`` still without an agency."""
    return repository.count_tenancy_gaps(session, table)


def people_without_identifiers(session: Session) -> dict[uuid.UUID, list[uuid.UUID]]:
    """People with no stored identifier, each with the resumes resolved to them."""
    return repository.people_without_identifiers(session)


def identity_conflict_resume_ids(session: Session) -> list[uuid.UUID]:
    """The resume of every ``identity_conflicts`` row (one entry per row)."""
    return repository.identity_conflict_resume_ids(session)


# ── People (v2, E1-02) ────────────────────────────────────────
class TalentError(Exception):
    """A talent read failed; ``detail`` is the message returned to the client."""

    def __init__(self, detail: str) -> None:
        super().__init__(detail)
        self.detail = detail


class NotFoundError(TalentError):
    """The Person does not exist."""


def _latest_role(work_experience: Sequence[Any] | None) -> str | None:
    """The role of the first work-experience entry (resumes list the most recent first).

    The extraction writes it as ``role`` (``ai.prompts``, and the fake provider); ``title`` is
    read too, for profiles written another way. Reading ``title`` only left Talent's "Latest
    role" empty for every extracted resume (found by the R3 walkthrough)."""
    entry = _first_entry(work_experience)
    if entry is None:
        return None
    role = entry.get("role") or entry.get("title")
    return str(role) if role else None


def _first_entry(work_experience: Sequence[Any] | None) -> dict[str, Any] | None:
    """The first work-experience entry, if it is an object."""
    for entry in work_experience or []:
        return entry if isinstance(entry, dict) else None
    return None


def current_role(work_experience: Sequence[Any] | None) -> str | None:
    """The first work-experience entry in a few words, for a candidate's row (Home's queue,
    H1): "Backend lead at Finch Pay"; the role alone when the entry names no company; ``None``
    without a role. The role is read as in :func:`_latest_role`. Pure: hiring passes the
    extraction snapshot of an application's resume."""
    role = _latest_role(work_experience)
    if role is None or not role.strip():
        return None
    entry = _first_entry(work_experience) or {}
    company = str(entry.get("company") or "").strip()
    return f"{role.strip()} at {company}" if company else role.strip()


def _summary(person: Person, email: str | None) -> v2.PersonSummary:
    return v2.PersonSummary(
        id=person.id,
        name=person.full_name,
        email=email,
        latest_role=_latest_role(person.work_experience),
        skills=person.skills or [],
        years_of_experience=person.years_of_experience,
        created_at=person.created_at,
        updated_at=person.updated_at,
    )


async def list_people(
    db: AsyncSession, q: str | None, offset: int, limit: int
) -> tuple[list[v2.PersonSummary], int]:
    """A page of people, most recently updated first, and how many match: ``q`` is contained in
    the name or one of the emails (case-insensitive). Three queries whatever the page size."""
    people, total = await repository.search_people(db, q or None, offset=offset, limit=limit)
    emails = await repository.first_emails(db, [p.id for p in people])
    return [_summary(p, emails.get(p.id)) for p in people], total


async def people_summaries(
    db: AsyncSession, person_ids: Sequence[uuid.UUID]
) -> dict[uuid.UUID, v2.PersonSummary]:
    """``id -> PersonSummary`` for the ids that exist in the session's agency, for another
    module's list of People (the agent's suggestions, E8-02). Two queries whatever the count."""
    people = await repository.people_by_ids(db, list(person_ids))
    emails = await repository.first_emails(db, list(people))
    return {pid: _summary(p, emails.get(pid)) for pid, p in people.items()}


async def get_person(db: AsyncSession, person_id: uuid.UUID) -> v2.PersonDetail:
    """The Person with their profile, identifiers (raw values) and identity conflicts (three
    queries). Raises :class:`NotFoundError`."""
    person = await repository.get_person(db, person_id)
    if person is None:
        raise NotFoundError("Person not found")
    identifiers = await repository.identifiers_of(db, person_id)
    conflicts = await repository.conflicts_of(db, person_id)
    return v2.PersonDetail(
        id=person.id,
        name=person.full_name,
        github_url=person.github_url,
        linkedin_url=person.linkedin_url,
        profile=v2.Profile(
            skills=person.skills or [],
            education=person.education or [],
            work_experience=person.work_experience or [],
            certifications=person.certifications or [],
            projects=person.projects or [],
            years_of_experience=person.years_of_experience,
        ),
        identifiers=[
            v2.Identifier(kind=v2.IdentifierKind(i.kind), value=i.raw_value, inferred=i.inferred)
            for i in identifiers
        ],
        conflicts=[_conflict_flag(c, person_id) for c in conflicts],
        has_unresolved_conflicts=any(c.resolved_at is None for c in conflicts),
        created_at=person.created_at,
        updated_at=person.updated_at,
    )


def _conflict_flag(conflict: IdentityConflict, person_id: uuid.UUID) -> v2.IdentityConflictFlag:
    chosen = conflict.chosen_person_id == person_id
    return v2.IdentityConflictFlag(
        id=conflict.id,
        role=v2.ConflictRole.chosen if chosen else v2.ConflictRole.conflicting,
        resume_id=conflict.resume_id,
        other_person_id=conflict.conflicting_person_id if chosen else conflict.chosen_person_id,
        reason=conflict.reason,
        created_at=conflict.created_at,
        resolved_at=conflict.resolved_at,
    )


async def count_people(db: AsyncSession) -> int:
    return await repository.count_people(db)


# ── Talent search (E6-04, spec EPIC-06-08 §6.4, §9) ───────────
_PHONE_PUNCTUATION = re.compile(r"[\s()+./\-]")


def is_contact_query(query: str) -> bool:
    """Whether ``query`` looks like an email address or a phone number (§9: it contains ``@``,
    or it is mostly digits). Such queries go to :func:`search_contacts`: the index holds no
    contact details (§6.1), so the hybrid search could never find them."""
    if "@" in query:
        return True
    compact = _PHONE_PUNCTUATION.sub("", query)
    digits = sum(ch.isdigit() for ch in compact)
    return digits >= 5 and digits * 2 > len(compact)


def search_sync(
    session: Session,
    query: str,
    embedding: list[float],
    *,
    model: str,
    k: int,
    exclude: Sequence[uuid.UUID] = (),
    scoring: PersonScoring = "max",
    method: SearchMethod = "hybrid",
) -> list[SearchHit]:
    """The ``k`` People of the session's agency who best match ``query`` (its text) and
    ``embedding`` (its vector, made by ``model``: only chunks of the same model are compared),
    best first, without the ``exclude``\\ d ones. For the agent (E8), in a worker, and the
    golden-set evaluation (``method`` other than ``hybrid``: one side alone, E6-05)."""
    return _search.search_sync(
        session,
        query,
        embedding,
        model=model,
        k=k,
        exclude=exclude,
        scoring=scoring,
        method=method,
    )


async def search(
    db: AsyncSession,
    query: str,
    embedding: list[float],
    *,
    model: str,
    k: int,
    exclude: Sequence[uuid.UUID] = (),
    scoring: PersonScoring = "max",
) -> list[v2.TalentSearchHit]:
    """:func:`search_sync` for a request, with each Person's summary (three queries)."""
    hits = await _search.search(
        db, query, embedding, model=model, k=k, exclude=exclude, scoring=scoring
    )
    ids = [hit.person_id for hit in hits]
    people = await repository.people_by_ids(db, ids)
    emails = await repository.first_emails(db, ids)
    return [
        v2.TalentSearchHit(
            person=_summary(people[hit.person_id], emails.get(hit.person_id)),
            score=hit.score,
            matches=[
                v2.TalentMatch(
                    section=match.section,
                    label=match.label,
                    snippet=[v2.SnippetPart(text=p.text, matched=p.matched) for p in match.snippet],
                )
                for match in hit.matches
            ],
        )
        for hit in hits
        if hit.person_id in people
    ]


async def search_contacts(db: AsyncSession, query: str, limit: int) -> list[v2.TalentSearchHit]:
    """People found by an email- or phone-like ``query``: the name and email search of the
    talent list, and for a phone-like one its phones too (the number as written, its digits, and
    without a leading trunk 0; or exactly, normalised with ``PHONE_DEFAULT_REGION``). Most
    recently updated first, no score and no matches."""
    phone_digits: list[str] = []
    phone_e164: str | None = None
    if "@" not in query:
        digits = "".join(ch for ch in query if ch.isdigit())
        phone_digits = sorted({digits, digits.lstrip("0")} - {""})
        phone_e164 = normalize_phone(query, settings.PHONE_DEFAULT_REGION)
    people = await repository.search_contacts(
        db,
        text_query=query.strip(),
        phone_digits=phone_digits,
        phone_e164=phone_e164,
        limit=limit,
    )
    emails = await repository.first_emails(db, [p.id for p in people])
    return [
        v2.TalentSearchHit(person=_summary(p, emails.get(p.id)), score=None, matches=[])
        for p in people
    ]


# ── Steps ─────────────────────────────────────────────────────
def _normalise(email: str | None, phone: str | None, default_region: str) -> list[_Identifier]:
    identifiers: list[_Identifier] = []
    normalised_email = normalize_email(email)
    if email is not None and normalised_email is not None:
        identifiers.append(_Identifier(EMAIL, normalised_email, email.strip(), inferred=False))
    classified = classify_phone(phone, default_region)
    if phone is not None and classified is not None:
        identifiers.append(
            _Identifier(PHONE, classified.e164, phone.strip(), not classified.match_eligible)
        )
    usable = [ident for ident in identifiers if len(ident.value) <= _MAX_IDENTIFIER_LENGTH]
    if len(usable) < len(identifiers):
        logger.info("identifier_too_long_discarded")
    return usable


def _resolve_locked(
    session: Session,
    *,
    agency_id: uuid.UUID,
    identifiers: Sequence[_Identifier],
    profile: PersonProfile,
    resume_id: uuid.UUID,
    uploaded_at: datetime,
) -> ResolveResult:
    done = repository.get_person_resume(session, resume_id)
    if done is not None:
        return ResolveResult(
            person_id=done.person_id,
            matched_existing=done.matched_existing,
            conflict_id=done.conflict_id,
        )

    stored = repository.find_identifiers(session, [ident.key for ident in identifiers])
    owners: dict[str, uuid.UUID] = {}
    for ident in identifiers:
        row = stored.get(ident.key)
        if row is not None and not ident.inferred and not row.inferred:
            owners[ident.kind] = row.person_id
    # The email wins (ADR 0004): it is the stronger identifier.
    chosen_id = owners.get(EMAIL, owners.get(PHONE))
    conflicting_id = owners.get(PHONE) if owners.get(PHONE) not in (None, chosen_id) else None

    if chosen_id is None:
        person = Person(id=uuid.uuid4(), agency_id=agency_id)
        _refresh_profile(person, profile, resume_id, newer=True)
        session.add(person)
        session.flush()
    else:
        person = repository.lock_person(session, chosen_id)
        _refresh_profile(
            person, profile, resume_id, newer=_is_newer(session, person, resume_id, uploaded_at)
        )

    conflict_id: uuid.UUID | None = None
    if conflicting_id is not None:
        conflict_id = uuid.uuid4()
        session.add(
            IdentityConflict(
                id=conflict_id,
                agency_id=agency_id,
                resume_id=resume_id,
                chosen_person_id=person.id,
                conflicting_person_id=conflicting_id,
                reason="email matched one person and phone matched another; "
                "attached to the email match (ADR 0004)",
            )
        )
        logger.info(
            "identity_conflict_recorded",
            resume_id=str(resume_id),
            chosen_person_id=str(person.id),
            conflicting_person_id=str(conflicting_id),
        )

    for ident in identifiers:
        _attach(
            session, agency_id, person.id, ident, stored.get(ident.key), resume_id, conflicting_id
        )

    session.flush()  # the conflict row before the reference to it
    session.add(
        PersonResume(
            resume_id=resume_id,
            agency_id=agency_id,
            person_id=person.id,
            uploaded_at=uploaded_at,
            matched_existing=chosen_id is not None,
            conflict_id=conflict_id,
        )
    )
    session.flush()
    return ResolveResult(
        person_id=person.id, matched_existing=chosen_id is not None, conflict_id=conflict_id
    )


def _attach(
    session: Session,
    agency_id: uuid.UUID,
    person_id: uuid.UUID,
    ident: _Identifier,
    row: PersonIdentifier | None,
    resume_id: uuid.UUID,
    conflicting_id: uuid.UUID | None,
) -> None:
    """Store ``ident`` for the Person unless it is already stored."""
    if row is None:
        session.add(
            PersonIdentifier(
                agency_id=agency_id,
                person_id=person_id,
                kind=ident.kind,
                value_normalized=ident.value,
                raw_value=ident.raw[:_MAX_IDENTIFIER_LENGTH],
                inferred=ident.inferred,
                source_resume_id=resume_id,
            )
        )
    elif row.person_id == person_id:
        if row.inferred and not ident.inferred:
            # The Person was matched on another identifier, and this resume writes the same
            # number with its country code (or it now classifies as a mobile): the number is
            # theirs, so it may match from now on.
            row.inferred = False
            logger.info("inferred_phone_confirmed", person_id=str(person_id))
    elif row.person_id != conflicting_id:
        # Owned by someone else and not used to match (an inferred phone on either side):
        # one owner per value, so it is not stored for this Person. Not an error, not a conflict.
        logger.info(
            "identifier_owned_by_other_person",
            kind=ident.kind,
            inferred=ident.inferred or row.inferred,
            resume_id=str(resume_id),
            person_id=str(person_id),
            owner_person_id=str(row.person_id),
        )


def _is_newer(
    session: Session, person: Person, resume_id: uuid.UUID, uploaded_at: datetime
) -> bool:
    """Whether this resume was uploaded after the one the Person's profile came from.

    Ties on ``uploaded_at`` are broken by resume id, so the outcome never depends on processing
    order. A profile with no recorded source counts as older.
    """
    if person.latest_resume_id is None:
        return True
    source = repository.get_person_resume(session, person.latest_resume_id)
    if source is None:
        return True
    return (uploaded_at, resume_id) > (source.uploaded_at, source.resume_id)


def _refresh_profile(
    person: Person, profile: PersonProfile, resume_id: uuid.UUID, *, newer: bool
) -> None:
    """Spec §5.3 profile refresh.

    A newer resume sets every field it has and becomes ``latest_resume_id``; fields it lacks keep
    their value. An older resume (processed late) only fills fields the Person still lacks: it
    never overwrites a value from a newer resume.
    """
    for field in _PROFILE_FIELDS:
        value = _usable(field, getattr(profile, field))
        current = getattr(person, field)
        if value is not None and (newer or _missing(current)):
            setattr(person, field, value)
    if newer:
        person.latest_resume_id = resume_id


def _usable(field: str, value: Any) -> Any:
    if _missing(value):
        return None
    limit = _STRING_LIMITS.get(field)
    if limit is not None and len(value) > limit:
        # A clipped name is still a name; a clipped URL is a wrong URL.
        return value[:limit] if field == "full_name" else None
    return value


def _missing(value: Any) -> bool:
    return value is None or value == "" or value == []
