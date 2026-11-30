"""Seeded sign-in accounts (EPIC-02 spec §11.4): two agencies and one user per role in each, all
with the same password: the **development-only** one in development and test, a generated one
on the release stack (below).

``python -m app.devtools.seed`` calls :func:`seed_users` first, on every run (``--if-empty`` and
``--reset`` included): it is idempotent (existing agencies, users and memberships are kept, and an
existing user's password is never changed) and touches nothing else. The seeded campaigns,
People and Applications stay in the default agency; the second agency starts empty.

======================================  =========  ======================================
email                                   role       agency
======================================  =========  ======================================
``owner@default.example``               owner      Default agency (the existing data)
``admin@default.example``               admin      Default agency
``recruiter@default.example``           recruiter  Default agency
``viewer@default.example``              viewer     Default agency
``owner@northbank.example``             owner      Northbank Talent (slug ``northbank``)
``admin@northbank.example``             admin      Northbank Talent
``recruiter@northbank.example``         recruiter  Northbank Talent
``viewer@northbank.example``            viewer     Northbank Talent
======================================  =========  ======================================

The password (:func:`seed_password`):

* ``APP_ENV`` ``development`` or ``test``: :data:`DEV_PASSWORD` (``hireflow-dev-password``) for all
  of them, printed with the accounts.
* ``APP_ENV=production``: refused. A production database gets its first owner from the operator
  command (``python -m app.modules.identity.cli create-owner``), never seeded accounts.
* Any other ``APP_ENV`` (``staging``: the release stack, ``make release-up``; sprint 9, R1): the
  value of ``SEED_USERS_PASSWORD``, which the release stack generates into its ``.env.release``.
  Refused when it is unset or is the development password: a known password must never reach a
  deployment. It is not printed (the accounts are; the operator reads the password from where it
  was generated).

``python -m app.devtools.seed_users`` creates the accounts on their own (what ``make release-up``
runs); ``python -m app.devtools.seed`` creates them before its campaigns.

Each seeded agency has a client to run campaigns for (E2-06): the default agency its "General"
from the E2-01 migration, Northbank Talent one named "General" too, created by :func:`run` if it
has no client yet (:func:`ensure_clients`).
"""

from __future__ import annotations

import asyncio
import sys
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final

from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from app.modules.hiring import service as hiring
from app.modules.identity import service as identity
from app.modules.identity.schemas import Role
from app.platform.config import settings
from app.platform.tenancy import bind

DEV_PASSWORD: Final = "hireflow-dev-password"
SECOND_AGENCY_NAME: Final = "Northbank Talent"
SECOND_AGENCY_SLUG: Final = "northbank"
ROLES: Final = (Role.owner, Role.admin, Role.recruiter, Role.viewer)


class SeedUsersRefused(RuntimeError):
    """The seeded accounts are not created with ``APP_ENV=production``, nor in another
    deployment without ``SEED_USERS_PASSWORD``."""


def seed_password() -> str:
    """The seeded accounts' password for this ``APP_ENV`` (see the module docstring); raises
    :class:`SeedUsersRefused` where no account may be seeded."""
    env = settings.APP_ENV.strip().lower()
    if env == "production":
        raise SeedUsersRefused("refusing to create seeded accounts: APP_ENV=production")
    if settings.is_development:
        return DEV_PASSWORD
    password = (settings.SEED_USERS_PASSWORD or "").strip()
    if not password:
        raise SeedUsersRefused(
            f"refusing to create seeded accounts: APP_ENV={settings.APP_ENV} needs "
            "SEED_USERS_PASSWORD (the development password is for development and test only)"
        )
    if password == DEV_PASSWORD:
        raise SeedUsersRefused(
            f"refusing to create seeded accounts: APP_ENV={settings.APP_ENV} must not use the "
            "development password; set another SEED_USERS_PASSWORD"
        )
    return password


@dataclass(frozen=True, slots=True)
class SeededUser:
    email: str
    role: Role
    agency_name: str
    created: bool
    agency_id: uuid.UUID


async def seed_users(db: AsyncSession) -> list[SeededUser]:
    """Create (if missing) the second agency and the eight accounts; flushes, the caller
    commits."""
    password = seed_password()
    default = await identity.get_agency_by_slug(db, identity.DEFAULT_AGENCY_SLUG)
    if default is None:
        raise SeedUsersRefused("the default agency is missing: run the migrations first")
    second = await identity.ensure_agency(db, SECOND_AGENCY_NAME, SECOND_AGENCY_SLUG)
    seeded: list[SeededUser] = []
    agencies: tuple[tuple[uuid.UUID, str, str], ...] = (
        (default.id, default.name, identity.DEFAULT_AGENCY_SLUG),
        (second.id, second.name, SECOND_AGENCY_SLUG),
    )
    for agency_id, agency_name, domain in agencies:
        for role in ROLES:
            user = await identity.ensure_user(
                db,
                f"{role.value}@{domain}.example",
                display_name=f"{role.value.capitalize()} ({agency_name})",
                password=password,
            )
            created = await identity.ensure_membership(db, agency_id, user.id, role)
            seeded.append(
                SeededUser(user.email, role, agency_name, user.created or created, agency_id)
            )
    return seeded


async def ensure_clients(engine: AsyncEngine, agency_ids: set[uuid.UUID]) -> int:
    """Give each of these agencies a "General" client if it has no client at all
    (``hiring.service.ensure_first_client``), each in a session bound to it (clients are under
    row-level security). Returns how many it created."""
    created = 0
    for agency_id in sorted(agency_ids):
        async with AsyncSession(engine, expire_on_commit=False) as db:
            bind(db, agency_id)
            created += await hiring.ensure_first_client(db)
            await db.commit()
    return created


async def run() -> list[SeededUser]:
    """:func:`seed_users` in its own transaction on ``DATABASE_URL``, then
    :func:`ensure_clients` for the seeded agencies."""
    engine = create_async_engine(settings.DATABASE_URL, poolclass=NullPool)
    try:
        async with AsyncSession(engine, expire_on_commit=False) as db:
            seeded = await seed_users(db)
            await db.commit()
        await ensure_clients(engine, {user.agency_id for user in seeded})
        return seeded
    finally:
        await engine.dispose()


def describe(seeded: list[SeededUser]) -> list[str]:
    """The accounts, one per line; the password only when it is the development one (outside
    development the operator reads ``SEED_USERS_PASSWORD`` where it was generated)."""
    created = sum(1 for user in seeded if user.created)
    if settings.is_development:
        password = f"development password {DEV_PASSWORD!r}"
    else:
        password = "password: SEED_USERS_PASSWORD (not printed)"
    lines = [f"seed: sign-in accounts ({created} new), {password}:"]
    lines += [f"seed:   {u.email:<30} {u.role.value:<10} {u.agency_name}" for u in seeded]
    return lines


def main(argv: Sequence[str] | None = None) -> int:
    """``python -m app.devtools.seed_users``: create the accounts (idempotent) and print them."""
    if argv:
        print("usage: python -m app.devtools.seed_users", file=sys.stderr)
        return 2
    try:
        seeded = asyncio.run(run())
    except SeedUsersRefused as exc:
        print(f"seed: {exc}", file=sys.stderr)
        return 1
    for line in describe(seeded):
        print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
