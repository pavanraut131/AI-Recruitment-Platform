"""Load the golden set for talent search (spec EPIC-06-08 §11.2, E6-05).

Usage (inside the backend container of a running stack)::

    python -m app.devtools.golden_talent [--if-empty | --reset] [--api-url URL] [--timeout S]
                                         [--in-process] [--expect-provider fake|gemini]

``make eval-search`` runs it with ``--if-empty``, then :mod:`app.devtools.eval_search`.

What it loads (:mod:`app.devtools.golden_data` has the plan): 144 fictional People in their own
agency, **Golden Test Agency** (slug ``golden``), as resumes uploaded to one campaign, so the
evaluation measures the whole path: extraction by the stack's AI provider, matching, chunking and
embedding. Other agencies are not touched, and nothing else is in this one.

How
    =====================================  ===================================================
    step                                   how
    =====================================  ===================================================
    the agency and its owner's account     ``identity.ensure_agency`` / ``ensure_user`` /
                                           ``ensure_membership`` (services: no endpoint creates
                                           either); ``owner@golden.example``, with the seed
                                           accounts' password (``seed_users.seed_password``)
    talent search on                       ``identity.mark_demo_agency`` (fictional data only:
                                           every feature flag on, E6-07)
    the client and the campaign            ``POST /clients``, ``POST /campaigns`` (API)
    the resumes                            ``POST /campaigns/{id}/uploads`` in batches of
                                           ``MAX_FILES_PER_BATCH`` (API); the workers extract,
                                           match and index them
    waiting                                for the resumes (``GET .../resumes?status=``, failed
                                           ones retried twice), then for the indexing (every
                                           golden Person has chunks of the stack's embedding
                                           model: ``talent.index_gaps``)
    ``--reset``                            ``DELETE /campaigns/{id}`` (API), then the golden
                                           People left without a resume (database)
    =====================================  ===================================================

Idempotency. The golden set exists when the golden campaign does: then a plain run refuses,
``--if-empty`` only waits for any indexing still due (exit 0), and ``--reset`` deletes it and loads
it again. After switching ``AI_PROVIDER`` (fake to gemini), run ``--reset``: the extraction and
the vectors are the provider's.

Safety. Refused with ``APP_ENV=production``.

``--in-process``: the same load without the API and the workers (:func:`load_in_process`: the
extraction, the matching and the indexing services called in turn), with the **fake** provider's
extraction of the resumes' text and the **stack's** embeddings, paced at
``INDEX_BACKFILL_PEOPLE_PER_MINUTE`` and waiting out quota errors. It measures the embedding
model's search without the extraction and scoring calls, which Gemini's free tier allows only 20
of a day (about 288 for the set); E6-05's run on ``gemini-embedding-2`` used it. The CI test of
the evaluation (``tests/talent/test_search_quality.py``) uses it with the fake provider throughout.
"""

from __future__ import annotations

import argparse
import asyncio
import functools
import hashlib
import logging
import os
import sys
import time
import uuid
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from typing import Final, TypeVar

from sqlalchemy import create_engine, delete, exists, func, select
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

from app.devtools import golden_data, seed_users
from app.devtools.golden_data import GoldenSet
from app.devtools.seed_demo import (
    DEFAULT_API_URL,
    FAILED,
    IN_PROGRESS,
    POLL_SECONDS,
    RETRIES,
    ApiSession,
    DemoFailed,
    wait_for_api,
)
from app.modules.ai.fake import FakeAIService
from app.modules.ai.service import AIQuotaExceeded, AIService, get_ai_service
from app.modules.hiring import service as hiring_service
from app.modules.hiring.models import Campaign
from app.modules.identity import service as identity
from app.modules.identity.schemas import Role
from app.modules.ingestion import indexing
from app.modules.ingestion.models import Resume
from app.modules.ingestion.tasks import person_profile
from app.modules.talent import service as talent_service
from app.modules.talent.models import Person, PersonIdentifier
from app.platform.config import settings
from app.platform.tenancy import agency_id_of, bind

OWNER_EMAIL: Final = f"owner@{golden_data.AGENCY_SLUG}.example"
DEFAULT_TIMEOUT: Final = 1800.0
QUOTA_RETRIES: Final = 5
T = TypeVar("T")
BASE_TIME: Final = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)


class GoldenRefused(RuntimeError):
    """The golden set may not be loaded here (production), or already is."""


def ensure_not_production() -> None:
    if settings.APP_ENV.strip().lower() == "production":
        raise GoldenRefused("refusing to load the golden set: APP_ENV=production")


def ensure_provider(expected: str | None) -> None:
    """Refuse when the stack's ``AI_PROVIDER`` is not ``expected`` (``make eval-search
    EVAL_PROVIDER=...``): the golden set is extracted and embedded by the stack's provider."""
    provider = settings.AI_PROVIDER.strip().lower()
    if expected and provider != expected:
        raise GoldenRefused(
            f"the stack runs AI_PROVIDER={provider}, not {expected}: restart it with "
            f"AI_PROVIDER={expected}, then load the golden set again (--reset)"
        )


def _log(line: str) -> None:
    print(f"golden-talent: {line}", flush=True)


def with_quota_retries(call: Callable[[], T], sleep: Callable[[float], None] = time.sleep) -> T:
    """``call()``, waiting out the provider's quota errors (its ``retry_after``, else a minute)
    up to :data:`QUOTA_RETRIES` times."""
    for attempt in range(QUOTA_RETRIES + 1):
        try:
            return call()
        except AIQuotaExceeded as exc:
            if attempt == QUOTA_RETRIES:
                raise
            wait = exc.retry_after if exc.retry_after else 60.0
            _log(f"  quota error; waiting {wait:.0f} s")
            sleep(wait)
    raise AssertionError("unreachable")


# ── In process (CI, and --in-process) ───────────────────────
def load_in_process(
    open_session: Callable[[], Session],
    golden: GoldenSet,
    *,
    extractor: AIService | None = None,
    per_minute: int | None = None,
) -> list[uuid.UUID]:
    """Store every golden resume in the agency ``open_session``'s sessions are bound to (which
    needs an active client and ``semantic_search`` on), extracted by ``extractor`` (default: the
    configured AI provider) and matched to a Person as the pipeline does, then index every Person
    with the configured provider's embeddings, at most ``per_minute`` a minute; the People's ids.

    No files, no API, no workers: the resumes are rows with their text, which is what the
    extraction, the matching and the indexing read.
    """
    ensure_not_production()
    ai = extractor or get_ai_service()
    with open_session() as session:
        agency_id = agency_id_of(session)
        client_id = hiring_service.first_client_id(session, agency_id)
        if client_id is None:
            raise GoldenRefused(f"agency {agency_id} has no active client")
        campaign = Campaign(
            agency_id=agency_id,
            client_id=client_id,
            title=golden_data.CAMPAIGN_TITLE,
            role="Engineer",
            description="The golden set's resumes (search evaluation).",
            required_skills=[],
        )
        session.add(campaign)
        session.flush()
        people: list[uuid.UUID] = []
        for i, person in enumerate(golden.people):
            text = golden_data.resume_text(person)
            extraction = ai.extract_profile(text)
            uploaded = BASE_TIME + timedelta(minutes=i)
            filename = golden_data.resume_filename(person)
            resume = Resume(
                agency_id=agency_id,
                campaign_id=campaign.id,
                original_filename=filename,
                file_hash=hashlib.sha256(text.encode()).hexdigest(),
                storage_path=f"golden/{person.key}/{filename}",
                file_size_bytes=len(text),
                status="done",
                uploaded_at=uploaded,
                updated_at=uploaded,
                raw_text=text,
                extracted=extraction.model_dump(mode="json"),
            )
            session.add(resume)
            session.flush()
            resolution = talent_service.resolve_person(
                session,
                agency_id=agency_id,
                email=extraction.email,
                phone=extraction.phone,
                profile=person_profile(extraction),
                resume_id=resume.id,
                uploaded_at=uploaded,
                default_region=settings.PHONE_DEFAULT_REGION,
            )
            resume.person_id = resolution.person_id
            people.append(resolution.person_id)
        session.commit()
    pause = 60 / per_minute if per_minute else 0.0
    for n, person_id in enumerate(people, start=1):
        started = time.monotonic()
        outcome = with_quota_retries(
            functools.partial(indexing.index_person, open_session, person_id, agency_id=agency_id)
        )
        if outcome.status != "indexed":
            raise GoldenRefused(f"indexing {person_id} gave {outcome.status}")
        if per_minute and n % 20 == 0:
            _log(f"  {n} / {len(people)} People indexed")
        time.sleep(max(0.0, pause - (time.monotonic() - started)))
    return people


# ── Through the API and the workers (the CLI) ───────────────
async def ensure_agency(password: str) -> uuid.UUID:
    """The golden agency and its owner (created if missing), every flag on; the agency's id."""
    engine = create_async_engine(settings.DATABASE_URL, poolclass=NullPool)
    try:
        async with AsyncSession(engine, expire_on_commit=False) as db:
            agency = await identity.ensure_agency(
                db, golden_data.AGENCY_NAME, golden_data.AGENCY_SLUG
            )
            user = await identity.ensure_user(
                db, OWNER_EMAIL, display_name="Owner (Golden Test Agency)", password=password
            )
            await identity.ensure_membership(db, agency.id, user.id, Role.owner)
            await identity.mark_demo_agency(db, agency.id)
            await db.commit()
            return agency.id
    finally:
        await engine.dispose()


def _app_session(agency_id: uuid.UUID) -> Session:
    session = Session(create_engine(settings.SYNC_DATABASE_URL, poolclass=NullPool))
    bind(session, agency_id)
    return session


def remove_people(agency_id: uuid.UUID) -> int:
    """Delete the golden agency's People that no resume refers to any more (after the campaign
    was deleted through the API); how many."""
    with _app_session(agency_id) as session:
        golden = select(PersonIdentifier.person_id).where(
            PersonIdentifier.kind == "email",
            PersonIdentifier.value_normalized.like(f"%@{golden_data.EMAIL_DOMAIN}"),
        )
        deleted = session.execute(
            delete(Person).where(
                Person.id.in_(golden), ~exists().where(Resume.person_id == Person.id)
            )
        ).rowcount
        session.commit()
    return int(deleted or 0)


def index_status(agency_id: uuid.UUID) -> tuple[int, int]:
    """(golden People, those without a chunk of the stack's embedding model)."""
    model = get_ai_service().embedding_model
    with _app_session(agency_id) as session:
        people = session.scalar(select(func.count()).select_from(Person)) or 0
        gaps = talent_service.index_gaps(session, agency_id, model=model)
    return people, gaps.without_chunks + gaps.other_model_only


class GoldenLoader:
    def __init__(self, owner: ApiSession, golden: GoldenSet, timeout: float) -> None:
        self.owner = owner
        self.golden = golden
        self.timeout = timeout

    def campaign_id(self) -> str | None:
        found = [
            c for c in self.owner.items("campaigns") if c["title"] == golden_data.CAMPAIGN_TITLE
        ]
        return found[0]["id"] if found else None

    def client_id(self) -> str:
        for client in self.owner.items("clients"):
            if client["name"] == golden_data.CLIENT_NAME:
                return str(client["id"])
        created = self.owner.request("POST", "clients", json={"name": golden_data.CLIENT_NAME})
        return str(created["id"])

    def create_campaign(self) -> str:
        body = {
            "title": golden_data.CAMPAIGN_TITLE,
            "role": "Engineer",
            "description": "The golden set's resumes for the search evaluation (E6-05).",
            "required_skills": [],
            "client_id": self.client_id(),
        }
        return str(self.owner.request("POST", "campaigns", json=body)["id"])

    def upload(self, campaign_id: str) -> None:
        people = list(self.golden.people)
        size = settings.MAX_FILES_PER_BATCH
        for start in range(0, len(people), size):
            files = [
                (
                    "files",
                    (
                        golden_data.resume_filename(p),
                        golden_data.resume_pdf(p),
                        "application/pdf",
                    ),
                )
                for p in people[start : start + size]
            ]
            result = self.owner.request("POST", f"campaigns/{campaign_id}/uploads", files=files)
            if result["rejected"]:
                raise DemoFailed(f"uploads rejected: {result['rejected']}")
        _log(f"uploaded {len(people)} resumes; waiting for the workers")

    def _count(self, campaign_id: str, statuses: Sequence[str]) -> int:
        body = self.owner.get(
            f"campaigns/{campaign_id}/resumes", status=list(statuses), page_size=1
        )
        return int(body["total"])

    def wait_for_resumes(self, campaign_id: str) -> None:
        deadline = time.monotonic() + self.timeout
        retries = RETRIES
        while True:
            pending = self._count(campaign_id, IN_PROGRESS)
            failed = self._count(campaign_id, FAILED)
            if not pending and not failed:
                return
            if not pending and retries:
                retries -= 1
                _log(f"{failed} resumes failed or hit the AI quota; retrying them")
                self.owner.request("POST", f"campaigns/{campaign_id}/resumes/retry-failed")
                continue
            if not pending:
                raise DemoFailed(
                    f"{failed} resumes failed after {RETRIES} retries (with AI_PROVIDER=gemini: "
                    "the key's quota); look at the worker logs, then run again with --reset"
                )
            if time.monotonic() > deadline:
                raise DemoFailed(
                    f"timed out with {pending} resumes still processing (are the workers up?)"
                )
            time.sleep(POLL_SECONDS)

    def wait_for_indexing(self) -> None:
        deadline = time.monotonic() + self.timeout
        last = -1
        while True:
            people, gaps = index_status(self.owner.agency_id)
            if people >= len(self.golden.people) and not gaps:
                _log(f"{people} People indexed")
                return
            if gaps != last:
                _log(f"  {people} People, {gaps} still to index")
                last = gaps
            if time.monotonic() > deadline:
                raise DemoFailed(
                    f"timed out with {gaps} People not indexed (worker_ai's logs say why; "
                    "python -m app.modules.ingestion.reindex --agency golden --only-missing)"
                )
            time.sleep(POLL_SECONDS)


def run(
    mode: str,
    api_url: str,
    timeout: float,
    provider: str | None = None,
    in_process: bool = False,
) -> None:
    ensure_not_production()
    ensure_provider(provider)
    password = seed_users.seed_password()
    agency_id = asyncio.run(ensure_agency(password))
    golden = golden_data.build()
    _log(
        f"{len(golden.people)} People, {len(golden.queries)} queries; the workers use "
        f"AI_PROVIDER={settings.AI_PROVIDER}"
    )
    wait_for_api(api_url, timeout=120)
    owner = ApiSession.sign_in(api_url, OWNER_EMAIL, password)
    try:
        if owner.agency_id != agency_id:
            raise DemoFailed(f"{OWNER_EMAIL} is signed in to another agency")
        loader = GoldenLoader(owner, golden, timeout)
        existing = loader.campaign_id()
        if existing is not None:
            if mode == "create":
                raise GoldenRefused("the golden set is loaded (use --if-empty or --reset)")
            if mode == "if_empty":
                loader.wait_for_indexing()
                _log("already loaded")
                return
            owner.request("DELETE", f"campaigns/{existing}")
            _log(f"deleted the golden campaign and {remove_people(agency_id)} People")
        if in_process:
            loader.client_id()  # the campaign's client
            _log(
                "loading in process: fake extraction, embeddings by "
                f"{get_ai_service().embedding_model}, "
                f"{settings.INDEX_BACKFILL_PEOPLE_PER_MINUTE} People a minute"
            )
            load_in_process(
                lambda: _app_session(agency_id),
                golden,
                extractor=FakeAIService(),
                per_minute=settings.INDEX_BACKFILL_PEOPLE_PER_MINUTE,
            )
            _log(f"{len(golden.people)} People indexed")
            return
        campaign_id = loader.create_campaign()
        loader.upload(campaign_id)
        loader.wait_for_resumes(campaign_id)
        loader.wait_for_indexing()
    finally:
        owner.close()


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m app.devtools.golden_talent",
        description="Load the search golden set (144 People) through the API and the workers.",
    )
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--reset", action="store_true", help="delete it first")
    group.add_argument("--if-empty", action="store_true", help="do nothing if it is loaded")
    parser.add_argument(
        "--api-url", default=os.environ.get("DEMO_API_URL", DEFAULT_API_URL), help="the /api/v2"
    )
    parser.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT, help="seconds per wait")
    parser.add_argument(
        "--expect-provider", choices=("fake", "gemini"), help="refuse if the stack uses another"
    )
    parser.add_argument(
        "--in-process",
        action="store_true",
        help="no upload: fake extraction of the text, the stack's embeddings (no extraction quota)",
    )
    args = parser.parse_args(argv)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    mode = "reset" if args.reset else "if_empty" if args.if_empty else "create"
    try:
        run(mode, args.api_url, args.timeout, args.expect_provider, args.in_process)
    except (GoldenRefused, DemoFailed, seed_users.SeedUsersRefused, identity.OperatorError) as exc:
        _log(str(exc))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
