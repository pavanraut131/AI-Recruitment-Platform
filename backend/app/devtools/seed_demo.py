"""Load the pitch-ready demo data through the real API and workers (sprint 9, R2).

Usage (inside the backend container of a running stack; README "Demo data")::

    python -m app.devtools.seed_demo [--if-empty | --reset] [--api-url URL] [--timeout SECONDS]

``make demo-data`` runs it in the dev stack, ``make release-demo`` (``scripts/release.sh demo``)
in the release stack.

What it creates (:mod:`app.devtools.demo_data` has the plan): in each of the two seeded agencies
(``default`` and ``northbank``, :mod:`app.devtools.seed_users`) two named clients, three or four
campaigns with job descriptions, a recruiter limited to one client and a pending invitation; and
40 fictional candidates whose generated PDF resumes are **uploaded through the API and processed
by the workers** (storage, extraction, scoring, matching), then moved through the pipeline stages
with notes, as a recruiter would. The campaigns the plan marks ``close`` (the default agency's
Machine Learning Engineer) are closed last, after their hire.

How (the API wherever there is an endpoint; the services only where there is none)
    =====================================  ===================================================
    step                                   how
    =====================================  ===================================================
    the agencies and their eight accounts  ``seed_users.run()`` (services; no endpoint creates
                                           agencies or users)
    the client-limited recruiter's account ``identity.ensure_user`` / ``ensure_membership``
                                           (services: an account is otherwise only made by
                                           accepting an emailed invitation), then
                                           ``PATCH /team/members/{id}`` limits it (API)
    clients, campaigns, the invitation     ``POST /clients``, ``POST /campaigns``,
                                           ``POST /team/invitations`` (API, as the owner)
    resumes                                ``POST /campaigns/{id}/uploads`` (API, as the
                                           recruiter); the workers do the rest
    waiting for the workers                ``GET /campaigns/{id}/resumes?status=...`` every
                                           two seconds until nothing is pending, extracting
                                           or processing, at most ``--timeout`` seconds;
                                           failed or quota-exceeded resumes are retried
                                           (``POST .../resumes/retry-failed``) twice, then
                                           the run fails and says how many
    stages and notes                       ``PATCH /applications/{id}`` (API, as the recruiter;
                                           recorded in the decision log as theirs)
    closing a campaign                     ``PATCH /campaigns/{id}`` (API, as the owner)
    ``--reset``: campaigns, invitations    ``DELETE /campaigns/{id}`` (applications, resumes,
                                           stored PDFs), ``DELETE /team/invitations/{id}``
    ``--reset``: People and clients        deleted in the database (no endpoint deletes
                                           either): the People known only by a demo email
                                           domain with no application left, and the demo
                                           clients once they have no campaign
    =====================================  ===================================================

Talent search and the agent (E6-07). Before anything else, every run (``--if-empty`` too) marks
both agencies as demo ones (``agencies.demo``: they hold fictional data only) and turns every
feature flag on for them (``semantic_search``, ``talent_rediscovery``): the paid-tier guard of
``python -m app.modules.identity.cli features`` (spec EPIC-06-08 §10.6) allows that without
``AI_PAID_TIER`` only for such agencies. So the "demo agencies" are exactly the ones this script
has marked; the marker is never set by the API or an operator command.

Signing in. The script talks to the API like a browser: ``GET /auth/csrf``, ``POST /auth/login``
with the token, then the session cookie and the ``X-CSRF-Token`` header on every write. Inside
the backend container that is ``http://localhost:8000/api/v2`` (``--api-url``, or
``DEMO_API_URL``), plain HTTP even where the cookies are ``Secure`` (the release stack); the
client keeps and sends them itself (:class:`ApiSession`). It sends no ``Origin``, which the CSRF
check allows.

The AI. The workers use the stack's ``AI_PROVIDER``: ``fake`` by default (deterministic, no
key; the resumes are written so its scores spread over every category), ``gemini`` with a key
(the owner's run; this script never reads ``.env``).

Idempotency. The demo data exists when one of its clients exists in either agency. Then a plain
run refuses, ``--if-empty`` does nothing (exit 0), and ``--reset`` deletes it (above) and loads
it again. ``--reset`` deletes every campaign run for a demo client, including ones made by hand
afterwards; it touches nothing else (the dev seed's campaigns stay). A run that failed part-way
leaves part of the data: run again with ``--reset``.

Safety. Refused with ``APP_ENV=production`` (:class:`DemoRefused`), like the other seeds; outside
development the accounts' password is ``SEED_USERS_PASSWORD`` and is never printed.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import logging
import os
import sys
import time
import uuid
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from http.cookies import SimpleCookie
from typing import Any, Final, Literal

import httpx
from sqlalchemy import delete, exists, or_, select
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from app.devtools import demo_data, seed_users
from app.devtools.demo_data import AgencySpec, DemoPlan, Upload
from app.modules.hiring.models import Application, Campaign, Client
from app.modules.identity import service as identity
from app.modules.identity import tasks as identity_tasks
from app.modules.identity.models import MembershipClient
from app.modules.identity.schemas import Feature, Role
from app.modules.ingestion.models import Resume
from app.modules.talent.models import Person, PersonIdentifier
from app.platform.config import settings
from app.platform.tenancy import bind

DEFAULT_API_URL: Final = "http://localhost:8000/api/v2"
DEFAULT_TIMEOUT: Final = 600.0
POLL_SECONDS: Final = 2.0
RETRIES: Final = 2
IN_PROGRESS: Final = ("pending", "extracting", "processing")
FAILED: Final = ("failed", "quota_exceeded")
PAGE: Final = {"page_size": 100}

Mode = Literal["create", "if_empty", "reset"]
Log = Callable[[str], None]


class DemoRefused(RuntimeError):
    """Not run: ``APP_ENV=production``, or the demo data exists and neither flag was given."""


class DemoFailed(RuntimeError):
    """The API refused a step, or the workers did not finish."""


def ensure_not_production() -> None:
    if settings.APP_ENV.strip().lower() == "production":
        raise DemoRefused("refusing to load demo data: APP_ENV=production")


def _log(line: str) -> None:
    print(f"seed-demo: {line}", flush=True)


# ── Talking to the API ───────────────────────────────────────
@dataclass
class ApiSession:
    """One signed-in user: the session cookie, and the CSRF token for writes."""

    email: str
    http: httpx.Client
    csrf_token: str = ""
    me: dict[str, Any] = field(default_factory=dict)
    # The cookies the API set, sent back by hand: httpx's cookie jar does not send ``Secure``
    # cookies over plain HTTP, which is how the script reaches the release stack's API.
    cookies: dict[str, str] = field(default_factory=dict)

    @classmethod
    def sign_in(
        cls,
        base_url: str,
        email: str,
        password: str,
        transport: httpx.BaseTransport | None = None,
    ) -> ApiSession:
        http = httpx.Client(base_url=base_url.rstrip("/") + "/", timeout=60, transport=transport)
        session = cls(email, http)
        session.csrf_token = session.request("GET", "auth/csrf")["csrf_token"]
        session.me = session.request(
            "POST", "auth/login", json={"email": email, "password": password}
        )
        session.csrf_token = session.me["csrf_token"]  # sign-in starts a new session and token
        return session

    @property
    def agency_id(self) -> uuid.UUID:
        return uuid.UUID(self.me["active_agency"]["id"])

    def request(self, method: str, path: str, **kwargs: Any) -> Any:
        headers = kwargs.pop("headers", {})
        if method != "GET" and self.csrf_token:
            headers["X-CSRF-Token"] = self.csrf_token
        if self.cookies:
            headers["Cookie"] = "; ".join(f"{k}={v}" for k, v in self.cookies.items())
        response = self.http.request(method, path, headers=headers, **kwargs)
        self._keep_cookies(response)
        if response.status_code >= 400:
            try:
                detail = response.json().get("detail") or response.text
            except ValueError:
                detail = response.text
            raise DemoFailed(
                f"{method} /{path} as {self.email}: {response.status_code} {detail}".strip()
            )
        if response.status_code == 204 or not response.content:
            return None
        return response.json()

    def _keep_cookies(self, response: httpx.Response) -> None:
        self.http.cookies.clear()
        for header in response.headers.get_list("set-cookie"):
            for name, morsel in SimpleCookie(header).items():
                if morsel.value and morsel["max-age"] != "0":
                    self.cookies[name] = morsel.value
                else:
                    self.cookies.pop(name, None)

    def get(self, path: str, **params: Any) -> Any:
        return self.request("GET", path, params=params)

    def items(self, path: str, **params: Any) -> list[dict[str, Any]]:
        """Every item of a paged list (pages of 100)."""
        found: list[dict[str, Any]] = []
        page = 1
        while True:
            body = self.get(path, **PAGE, page=page, **params)
            found += body["items"]
            if len(found) >= body["total"] or not body["items"]:
                return found
            page += 1

    def close(self) -> None:
        with contextlib.suppress(DemoFailed, httpx.HTTPError):
            self.request("POST", "auth/logout")
        self.http.close()


def wait_for_api(
    base_url: str, timeout: float, transport: httpx.BaseTransport | None = None
) -> None:
    """Until the API answers (a stack that has just started), at most ``timeout`` seconds."""
    deadline = time.monotonic() + timeout
    with httpx.Client(base_url=base_url.rstrip("/") + "/", timeout=10, transport=transport) as http:
        while True:
            try:
                if http.get("auth/csrf").status_code == 200:
                    return
            except httpx.HTTPError:
                pass
            if time.monotonic() > deadline:
                raise DemoFailed(f"the API at {base_url} does not answer (is the backend up?)")
            time.sleep(POLL_SECONDS)


# ── Where there is no endpoint: the database ─────────────────
@dataclass(frozen=True, slots=True)
class Leftovers:
    people: int
    clients: int


async def remove_leftovers(
    db: AsyncSession, agency_id: uuid.UUID, client_names: Sequence[str], domains: Sequence[str]
) -> Leftovers:
    """In ``db`` (bound to the agency): delete the People known by an email on one of
    ``domains`` that no application or resume refers to any more (their identifiers and
    resolutions go with them), and the clients named ``client_names`` that no campaign runs for,
    with the client limits that name them. Run after the demo's campaigns were deleted through
    the API. Flushes; the caller commits."""
    demo_people = select(PersonIdentifier.person_id).where(
        PersonIdentifier.agency_id == agency_id,
        PersonIdentifier.kind == "email",
        or_(*(PersonIdentifier.value_normalized.like(f"%@{domain}") for domain in domains)),
    )
    people = await db.execute(
        delete(Person).where(
            Person.agency_id == agency_id,
            Person.id.in_(demo_people),
            ~exists().where(Application.person_id == Person.id),
            ~exists().where(Resume.person_id == Person.id),
        )
    )
    client_ids = (
        await db.scalars(
            select(Client.id).where(
                Client.agency_id == agency_id,
                Client.name.in_(list(client_names)),
                ~exists().where(Campaign.client_id == Client.id),
            )
        )
    ).all()
    if client_ids:
        await db.execute(delete(MembershipClient).where(MembershipClient.client_id.in_(client_ids)))
        await db.execute(delete(Client).where(Client.id.in_(client_ids)))
    await db.flush()
    return Leftovers(people=people.rowcount or 0, clients=len(client_ids))


async def _in_agency(agency_id: uuid.UUID, work: Callable[[AsyncSession], Any]) -> Any:
    engine = create_async_engine(settings.DATABASE_URL, poolclass=NullPool)
    try:
        async with AsyncSession(engine, expire_on_commit=False) as db:
            bind(db, agency_id)
            result = await work(db)
            await db.commit()
            return result
    finally:
        await engine.dispose()


async def ensure_member(email: str, display_name: str, agency_id: uuid.UUID, password: str) -> bool:
    """The user (created if missing, with ``password``) as a recruiter of the agency; whether
    the account is new. The client limit is set through the API afterwards."""
    engine = create_async_engine(settings.DATABASE_URL, poolclass=NullPool)
    try:
        async with AsyncSession(engine, expire_on_commit=False) as db:
            user = await identity.ensure_user(
                db, email, display_name=display_name, password=password
            )
            created = await identity.ensure_membership(db, agency_id, user.id, Role.recruiter)
            await db.commit()
            return user.created or created
    finally:
        await engine.dispose()


async def mark_demo_agencies(agency_ids: Iterable[uuid.UUID]) -> list[identity.FeatureChange]:
    """Mark the agencies as demo ones (``agencies.demo``: fictional data only) and turn every
    feature flag on for them (E6-07, spec EPIC-06-08 §13): talent search and the agent are part
    of the demo, and the paid-tier guard (§10.6) lets them on without a paid key only for such an
    agency. Idempotent; one transaction."""
    engine = create_async_engine(settings.DATABASE_URL, poolclass=NullPool)
    try:
        async with AsyncSession(engine, expire_on_commit=False) as db:
            changes = [await identity.mark_demo_agency(db, agency_id) for agency_id in agency_ids]
            await db.commit()
            return changes
    finally:
        await engine.dispose()


def describe_features(changes: Sequence[identity.FeatureChange]) -> str:
    slugs = ", ".join(change.agency.slug for change in changes)
    turned_on = sorted({f.value for change in changes for f in change.enabled})
    now = " (turned on now)" if turned_on else ""
    names = ", ".join(f.value for f in Feature)
    return f"demo agencies {slugs}: features {names}{now}"


# ── The run ──────────────────────────────────────────────────
@dataclass
class _Agency:
    spec: AgencySpec
    owner: ApiSession
    recruiter: ApiSession | None = None
    clients: dict[str, str] = field(default_factory=dict)  # name -> id
    campaigns: dict[str, str] = field(default_factory=dict)  # key -> id


@dataclass
class Result:
    skipped: bool = False
    accounts: list[str] = field(default_factory=list)
    summary: list[str] = field(default_factory=list)


class DemoSeeder:
    def __init__(
        self,
        plan: DemoPlan,
        *,
        api_url: str,
        password: str,
        timeout: float = DEFAULT_TIMEOUT,
        log: Log = _log,
    ) -> None:
        self.plan = plan
        self.api_url = api_url
        self.password = password
        self.timeout = timeout
        self.log = log
        self.agencies: list[_Agency] = []

    def _session(self, email: str) -> ApiSession:
        return ApiSession.sign_in(self.api_url, email, self.password)

    def run(self, mode: Mode) -> Result:
        wait_for_api(self.api_url, 60)
        try:
            return self._run(mode)
        finally:
            for agency in self.agencies:
                agency.owner.close()
                if agency.recruiter is not None:
                    agency.recruiter.close()

    def _run(self, mode: Mode) -> Result:
        for spec in self.plan.agencies:
            owner = self._session(f"owner@{spec.domain}")
            self.agencies.append(_Agency(spec, owner))
        present = {a.spec.slug: self._demo_clients(a) for a in self.agencies}
        if any(present.values()):
            where = ", ".join(f"{slug}: {', '.join(c)}" for slug, c in present.items() if c)
            if mode == "if_empty":
                self.log(f"skipped: the demo data exists ({where}); --reset loads it again")
                return Result(skipped=True)
            if mode == "create":
                raise DemoRefused(
                    f"the demo data exists ({where}): use --reset to load it again, "
                    "or --if-empty to leave it"
                )
        if mode == "reset":
            for agency in self.agencies:
                self._reset(agency)

        started = time.monotonic()
        result = Result()
        for agency in self.agencies:
            result.accounts += self._structure(agency)
        for agency in self.agencies:
            agency.recruiter = self._session(f"recruiter@{agency.spec.domain}")
        for wave in sorted({u.wave for u in self.plan.uploads}):
            self._upload([u for u in self.plan.uploads if u.wave == wave])
            self._wait([u for u in self.plan.uploads if u.wave == wave])
        for agency in self.agencies:
            self._stages(agency)
        self.log(f"loaded in {time.monotonic() - started:.0f}s")
        result.summary = [line for agency in self.agencies for line in self._summary(agency)]
        return result

    # Existing data and --reset
    def _demo_clients(self, agency: _Agency) -> list[str]:
        names = set(agency.spec.clients)
        return sorted(c["name"] for c in agency.owner.items("clients") if c["name"] in names)

    def _reset(self, agency: _Agency) -> None:
        owner, spec = agency.owner, agency.spec
        client_ids = {c["id"] for c in owner.items("clients") if c["name"] in spec.clients}
        campaigns = [c for c in owner.items("campaigns") if c["client"]["id"] in client_ids]
        for campaign in campaigns:
            owner.request("DELETE", f"campaigns/{campaign['id']}")
        invitations = [
            i for i in owner.items("team/invitations") if i["email"] == spec.invitation_email
        ]
        for invitation in invitations:
            owner.request("DELETE", f"team/invitations/{invitation['id']}")
        left = asyncio.run(
            _in_agency(
                owner.agency_id,
                lambda db: remove_leftovers(
                    db, owner.agency_id, spec.clients, demo_data.EMAIL_DOMAINS
                ),
            )
        )
        self.log(
            f"--reset {spec.slug}: deleted {len(campaigns)} campaigns (with their applications, "
            f"resumes and PDFs), {len(invitations)} invitations, {left.people} people and "
            f"{left.clients} clients"
        )

    # Clients, campaigns, the limited recruiter and the invitation (as the owner)
    def _structure(self, agency: _Agency) -> list[str]:
        owner, spec = agency.owner, agency.spec
        for name in spec.clients:
            agency.clients[name] = owner.request("POST", "clients", json={"name": name})["id"]
        for campaign in spec.campaigns:
            body = {
                "title": campaign.title,
                "role": campaign.role,
                "description": campaign.description,
                "required_skills": list(campaign.required_skills),
                "client_id": agency.clients[campaign.client],
            }
            agency.campaigns[campaign.key] = owner.request("POST", "campaigns", json=body)["id"]
        agency_name = owner.me["active_agency"]["name"]
        email = spec.limited_recruiter_email
        asyncio.run(
            ensure_member(
                email, f"Client recruiter ({agency_name})", owner.agency_id, self.password
            )
        )
        member = next(m for m in owner.items("team/members") if m["user"]["email"] == email)
        owner.request(
            "PATCH",
            f"team/members/{member['id']}",
            json={"all_clients": False, "client_ids": [agency.clients[spec.limited_client]]},
        )
        owner.request(
            "POST",
            "team/invitations",
            json={"email": spec.invitation_email, "role": "recruiter", "all_clients": True},
        )
        self.log(
            f"{spec.slug}: {len(spec.clients)} clients, {len(spec.campaigns)} campaigns, "
            f"{email} limited to {spec.limited_client}, {spec.invitation_email} invited"
        )
        return [
            f"{email:<38} recruiter, only {spec.limited_client} ({agency_name})",
            f"{spec.invitation_email:<38} invited as recruiter, pending ({agency_name})",
        ]

    # Uploads and the workers (as the recruiter)
    def _agency(self, slug: str) -> _Agency:
        return next(a for a in self.agencies if a.spec.slug == slug)

    def _upload(self, uploads: Sequence[Upload]) -> None:
        by_campaign: dict[tuple[str, str], list[Upload]] = {}
        for upload in uploads:
            by_campaign.setdefault((upload.agency, upload.campaign), []).append(upload)
        for (slug, key), batch in by_campaign.items():
            agency = self._agency(slug)
            assert agency.recruiter is not None
            files = []
            for upload in batch:
                person = self.plan.candidate(upload.candidate)
                dup = upload.near_duplicate
                name = demo_data.resume_filename(person, near_duplicate=dup)
                files.append(
                    (
                        "files",
                        (name, demo_data.resume_pdf(person, near_duplicate=dup), "application/pdf"),
                    )
                )
            result = agency.recruiter.request(
                "POST", f"campaigns/{agency.campaigns[key]}/uploads", files=files
            )
            if result["rejected"]:
                raise DemoFailed(f"uploads to {key} rejected: {result['rejected']}")
        self.log(f"uploaded {len(uploads)} resumes; waiting for the workers")

    def _count(self, session: ApiSession, campaign_id: str, statuses: Iterable[str]) -> int:
        body = session.get(f"campaigns/{campaign_id}/resumes", status=list(statuses), page_size=1)
        return int(body["total"])

    def _wait(self, uploads: Sequence[Upload]) -> None:
        targets = sorted({(u.agency, u.campaign) for u in uploads})
        deadline = time.monotonic() + self.timeout
        retries = RETRIES
        last_report = 0.0
        while True:
            pending = failed = 0
            failing: list[tuple[ApiSession, str]] = []
            for slug, key in targets:
                agency = self._agency(slug)
                assert agency.recruiter is not None
                campaign_id = agency.campaigns[key]
                pending += self._count(agency.recruiter, campaign_id, IN_PROGRESS)
                n_failed = self._count(agency.recruiter, campaign_id, FAILED)
                failed += n_failed
                if n_failed:
                    failing.append((agency.recruiter, campaign_id))
            if not pending and not failed:
                return
            if not pending and retries:
                retries -= 1
                self.log(f"{failed} resumes failed or hit the AI quota; retrying them")
                for session, campaign_id in failing:
                    session.request("POST", f"campaigns/{campaign_id}/resumes/retry-failed")
                continue
            if not pending:
                raise DemoFailed(
                    f"{failed} resumes failed or hit the AI quota after {RETRIES} retries "
                    "(with AI_PROVIDER=gemini: the key's quota). Look at the campaign's failed "
                    "resumes or the worker logs, then run again with --reset."
                )
            now = time.monotonic()
            if now > deadline:
                raise DemoFailed(
                    f"timed out after {self.timeout:.0f}s with {pending} resumes still pending, "
                    "extracting or processing: are the workers running (worker_extract, "
                    "worker_ai)? Their logs say why; run again with --reset (or a longer "
                    "--timeout)."
                )
            if now - last_report >= 10:
                self.log(f"  {pending} resumes still being processed")
                last_report = now
            time.sleep(POLL_SECONDS)

    # Stages, notes and closing (as the recruiter, then the owner)
    def _stages(self, agency: _Agency) -> None:
        assert agency.recruiter is not None
        staged = 0
        for campaign in agency.spec.campaigns:
            campaign_id = agency.campaigns[campaign.key]
            ranked = agency.recruiter.items(f"campaigns/{campaign_id}/applications", sort="-score")
            for application, (stage, note) in zip(
                ranked,
                demo_data.stage_plan([a["category"] for a in ranked], closed=campaign.close),
                strict=True,
            ):
                if stage is None:
                    continue
                agency.recruiter.request(
                    "PATCH",
                    f"applications/{application['id']}",
                    json=demo_data.stage_request(stage, note),
                )
                staged += 1
            if campaign.close:
                agency.owner.request("PATCH", f"campaigns/{campaign_id}", json={"status": "closed"})
        self.log(f"{agency.spec.slug}: {staged} applications moved through the stages, with notes")

    def _summary(self, agency: _Agency) -> list[str]:
        stats = agency.owner.get("stats")
        apps = stats["applications"]
        stages = ", ".join(f"{k} {v}" for k, v in apps["by_stage"].items() if v)
        categories = ", ".join(f"{k} {v}" for k, v in apps["by_category"].items() if v)
        return [
            f"{agency.owner.me['active_agency']['name']}: {stats['campaigns']['total']} campaigns "
            f"({stats['campaigns']['closed']} closed), {stats['people']} people, "
            f"{apps['total']} applications, {stats['resumes']['done']} resumes processed",
            f"  by category: {categories}",
            f"  by stage: {stages}",
        ]


def describe_plan(plan: DemoPlan) -> str:
    campaigns = sum(len(a.campaigns) for a in plan.agencies)
    return (
        f"{len(plan.agencies)} agencies, {campaigns} campaigns, {len(plan.candidates)} "
        f"candidates, {len(plan.uploads)} resumes"
    )


# ── CLI ──────────────────────────────────────────────────────
def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m app.devtools.seed_demo",
        description="Load the demo data (two agencies, 40 candidates) through the API and the "
        "workers.",
    )
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--reset", action="store_true", help="delete the demo data first")
    group.add_argument(
        "--if-empty", action="store_true", help="do nothing (exit 0) if the demo data exists"
    )
    parser.add_argument(
        "--api-url",
        default=os.environ.get("DEMO_API_URL", DEFAULT_API_URL),
        help=f"the API's /api/v2 (default {DEFAULT_API_URL}: inside the backend container)",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=DEFAULT_TIMEOUT,
        help="seconds to wait for the workers per wave of uploads (default %(default)s)",
    )
    args = parser.parse_args(argv)
    logging.getLogger("httpx").setLevel(logging.WARNING)  # one line per request otherwise
    mode: Mode = "reset" if args.reset else "if_empty" if args.if_empty else "create"

    try:
        ensure_not_production()
        password = seed_users.seed_password()
        seeded = asyncio.run(seed_users.run())
        demo_agencies = sorted({user.agency_id for user in seeded}, key=str)
        changes = asyncio.run(mark_demo_agencies(demo_agencies))
        _log(describe_features(changes))
        for change in changes:  # E6-03: index the People already there (new uploads index
            if Feature.semantic_search in change.enabled:  # themselves once the flag is on)
                identity_tasks.enqueue_backfill(change.agency.id)
        plan = demo_data.build_plan()
        _log(f"{describe_plan(plan)}; the workers score with AI_PROVIDER={settings.AI_PROVIDER}")
        result = DemoSeeder(
            plan, api_url=args.api_url, password=password, timeout=args.timeout
        ).run(mode)
    except (DemoRefused, DemoFailed, seed_users.SeedUsersRefused, identity.OperatorError) as exc:
        _log(str(exc))
        return 1
    for line in result.summary:
        _log(line)
    for line in seed_users.describe(seeded):
        print(line.replace("seed:", "seed-demo:", 1))
    for line in result.accounts:
        _log(f"  {line}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
