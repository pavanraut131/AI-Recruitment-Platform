"""Operator commands for agencies and their owners (EPIC-02 spec §2, §15 Q7). There is no
self-serve sign-up: an operator creates an agency and its first owner, who invites the team
(E2-07).

Usage (from ``backend/``, or inside the backend container)::

    python -m app.modules.identity.cli create-agency --name "Northbank Talent" \\
        --owner-email owner@northbank.example [--owner-name "Asha Rao"] [--slug northbank]

    python -m app.modules.identity.cli create-owner --email you@agency.example \\
        [--name "Your Name"] [--agency-name "Your Agency"]

    python -m app.modules.identity.cli features --agency <slug> \\
        [--enable semantic_search talent_rediscovery] [--disable talent_rediscovery]

``create-agency`` creates an agency and makes the user its owner. ``create-owner`` makes the
user an owner of the **default agency** (the one every pre-E2 row belongs to: the E2-01 migration
created it as "Default agency", slug ``default``, :data:`service.DEFAULT_AGENCY_SLUG`) and, with
``--agency-name``, renames that agency.

``features`` (E6-07, spec EPIC-06-08 §13) turns an agency's feature flags on and off, and
prints them (with neither option it only prints them): ``semantic_search`` (indexing and the
search) and ``talent_rediscovery`` (the agent; it needs ``semantic_search``). **The paid-tier
guard** (§10.6): turning a flag on is refused for an agency that is not a demo one (marked by
``app.devtools.seed_demo``) unless ``AI_PAID_TIER=true``, because these features send profile
text to the AI provider and its free tier may use what it receives. Turning a flag off is always
allowed. Every change is audited (``agency.features_changed``, ``details.by = "operator"``).
Turning ``semantic_search`` on also queues the agency's backfill (E6-03,
``ingestion.backfill_agency``): its People are indexed in the background, a few a minute
(``INDEX_BACKFILL_PEOPLE_PER_MINUTE``).

A user who does not exist yet is created, with a password read from the terminal (asked twice)
or, with ``--password-stdin``, from the first line of standard input (for scripts:
``printf '%s\\n' "$PASSWORD" | python -m … --password-stdin``). It must meet the password policy
(12 to 128 characters, not the email). An existing user keeps their password and gets the
membership. Each command is one transaction and prints what it did; it exits 1 with a message
when it cannot.

Like the other operator commands (spec §6.2), it connects as the owner role
(``MIGRATION_DATABASE_URL``, ``app.platform.maintenance``), not as the application role.
"""

from __future__ import annotations

import argparse
import asyncio
import getpass
import sys
from collections.abc import Sequence

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.identity import service, tasks
from app.modules.identity.schemas import Feature, Role
from app.platform import maintenance


def _read_password(from_stdin: bool) -> str:
    if from_stdin:
        return sys.stdin.readline().rstrip("\r\n")
    first = getpass.getpass("Password for the new user: ")
    if getpass.getpass("Repeat it: ") != first:
        raise service.OperatorError("the passwords do not match")
    return first


async def _password_if_new(db: AsyncSession, email: str, from_stdin: bool) -> str | None:
    """A password only when the account does not exist yet (asked lazily)."""
    if await service.user_exists(db, email):
        return None
    return _read_password(from_stdin)


async def create_agency(
    db: AsyncSession,
    *,
    name: str,
    owner_email: str,
    owner_name: str | None,
    slug: str | None,
    password: str | None,
) -> list[str]:
    agency = await service.create_agency(db, name, slug=slug)
    user = await service.ensure_user(db, owner_email, display_name=owner_name, password=password)
    await service.ensure_membership(db, agency.id, user.id, Role.owner)
    return [
        f"created agency {agency.name!r} (slug {agency.slug}, id {agency.id})",
        f"{'created user' if user.created else 'existing user'} {user.email} is its owner",
    ]


async def create_owner(
    db: AsyncSession,
    *,
    email: str,
    name: str | None,
    agency_name: str | None,
    password: str | None,
) -> list[str]:
    lines = []
    default = await service.get_agency_by_slug(db, service.DEFAULT_AGENCY_SLUG)
    if default is None:
        raise service.OperatorError(
            f"there is no agency with the slug {service.DEFAULT_AGENCY_SLUG!r} (the migrations "
            "create it): use create-agency"
        )
    if agency_name:
        agency = await service.rename_agency(db, default.id, agency_name)
        lines.append(f"default agency renamed to {agency.name!r}")
    user = await service.ensure_user(db, email, display_name=name, password=password)
    created = await service.ensure_membership(db, default.id, user.id, Role.owner)
    lines.append(
        f"{'created user' if user.created else 'existing user'} {user.email} "
        f"{'is now an' if created else 'is an'} owner of the default agency"
    )
    return lines


def _feature_names(features: Sequence[Feature]) -> str:
    return ", ".join(feature.value for feature in features) or "none"


async def features(
    db: AsyncSession,
    *,
    slug: str,
    enable: Sequence[Feature],
    disable: Sequence[Feature],
) -> tuple[service.FeatureChange, list[str]]:
    """Change (or, with neither list, show) an agency's flags; the change and what to print."""
    change = await service.set_features(db, slug, enable=enable, disable=disable)
    agency = change.agency
    lines = []
    if change.enabled:
        lines.append(f"turned on {_feature_names(change.enabled)} for {agency.slug}")
    if change.disabled:
        lines.append(f"turned off {_feature_names(change.disabled)} for {agency.slug}")
    if (enable or disable) and not (change.enabled or change.disabled):
        lines.append(f"no change for {agency.slug}")
    on = service.ordered_features(change.after)
    kind = "demo agency" if agency.demo else "agency"
    lines.append(f"{kind} {agency.slug} ({agency.name!r}): features {_feature_names(on)}")
    return change, lines


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m app.modules.identity.cli",
        description="Create agencies and their owners, and turn agencies' features on or off.",
    )
    commands = parser.add_subparsers(dest="command", required=True)

    agency = commands.add_parser("create-agency", help="create an agency and its owner")
    agency.add_argument("--name", required=True, help="the agency's name")
    agency.add_argument("--owner-email", required=True)
    agency.add_argument("--owner-name", help="display name of a new owner (default: email)")
    agency.add_argument("--slug", help="URL-safe handle (default: from the name)")
    agency.add_argument("--password-stdin", action="store_true")

    owner = commands.add_parser("create-owner", help="add an owner to the default agency")
    owner.add_argument("--email", required=True)
    owner.add_argument("--name", help="display name of a new user (default: email)")
    owner.add_argument("--agency-name", help="rename the default agency")
    owner.add_argument("--password-stdin", action="store_true")

    names = [feature.value for feature in Feature]
    flags = commands.add_parser(
        "features",
        help="turn an agency's feature flags on or off (and show them)",
        description="Without --enable or --disable, show the agency's flags. Turning one on "
        "needs a demo agency or AI_PAID_TIER=true.",
    )
    flags.add_argument("--agency", required=True, metavar="SLUG", help="the agency's slug")
    flags.add_argument("--enable", nargs="+", choices=names, default=[], metavar="FEATURE")
    flags.add_argument("--disable", nargs="+", choices=names, default=[], metavar="FEATURE")
    return parser


async def run(args: argparse.Namespace) -> list[str]:
    engine = maintenance.owner_async_engine()
    try:
        async with AsyncSession(engine, expire_on_commit=False) as db:
            change: service.FeatureChange | None = None
            if args.command == "features":
                change, lines = await features(
                    db,
                    slug=args.agency,
                    enable=[Feature(name) for name in args.enable],
                    disable=[Feature(name) for name in args.disable],
                )
            elif args.command == "create-agency":
                password = await _password_if_new(db, args.owner_email, args.password_stdin)
                lines = await create_agency(
                    db,
                    name=args.name,
                    owner_email=args.owner_email,
                    owner_name=args.owner_name,
                    slug=args.slug,
                    password=password,
                )
            else:
                password = await _password_if_new(db, args.email, args.password_stdin)
                lines = await create_owner(
                    db,
                    email=args.email,
                    name=args.name,
                    agency_name=args.agency_name,
                    password=password,
                )
            await db.commit()
            if change is not None and Feature.semantic_search in change.enabled:
                tasks.enqueue_backfill(change.agency.id)  # after the commit: the flag is on
                lines.append(
                    f"queued the talent-search backfill of {change.agency.slug} "
                    "(ingestion.backfill_agency: its People are indexed in the background)"
                )
            return lines
    finally:
        await engine.dispose()


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        lines = asyncio.run(run(args))
    except service.OperatorError as exc:
        print(f"identity: {exc}", file=sys.stderr)
        return 1
    for line in lines:
        print(f"identity: {line}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
