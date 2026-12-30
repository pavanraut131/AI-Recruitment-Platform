"""Give existing campaigns a brief (E7-02, spec EPIC-07 §5): the backfill.

Usage (inside the backend container)::

    docker compose exec backend python -m app.modules.ingestion.backfill_briefs \\
        [--agency SLUG] [--rate N] [--dry-run]

Campaigns made before E7-02 have no brief; one whose role, description or skills changed while
no worker was reading has a brief that is not current. For each such campaign of every agency
(or only ``--agency``), not being read already, the command marks its brief ``reading`` and
queues one ``ingestion.read_campaign_brief`` with the campaign's agency; the ``worker_ai``
workers do the reading. Not done in the migration: a migration makes no model calls.

**Throttled:** at most ``--rate`` campaigns a minute (default 10), so the provider's free-tier
limits are not hit all at once. ``--dry-run`` only counts.

The spec names ``app.modules.hiring.backfill_briefs``; it lives here because queueing the
reading belongs with the task that does it, and hiring may not import ingestion.
"""

from __future__ import annotations

import argparse
import sys
import time
import uuid
from collections.abc import Callable, Sequence

from sqlalchemy.orm import Session

from app.modules.hiring import service as hiring
from app.modules.identity import service as identity_service
from app.modules.ingestion import tasks
from app.modules.ingestion.reindex import enqueue_paced
from app.platform import maintenance
from app.platform.tenancy import bind

DEFAULT_RATE = 10


def _tenant_session(agency_id: uuid.UUID) -> Session:
    session = tasks.SyncSession()
    bind(session, agency_id)
    return session


def plan(
    agencies: Sequence[tuple[uuid.UUID, str]],
    open_session: Callable[[uuid.UUID], Session],
) -> dict[str, list[tuple[uuid.UUID, uuid.UUID]]]:
    """The campaigns needing a brief, per agency slug, as (campaign, its agency)."""
    todo = {}
    for agency_id, slug in agencies:
        with open_session(agency_id) as db:
            todo[slug] = [(c, agency_id) for c in hiring.campaigns_needing_brief(db)]
    return todo


def mark_and_enqueue(
    open_session: Callable[[uuid.UUID], Session], campaign_id: uuid.UUID, agency_id: uuid.UUID
) -> None:
    """Mark one campaign's brief ``reading`` and queue its reading."""
    with open_session(agency_id) as db:
        hiring.set_brief_status(db, campaign_id, hiring.BRIEF_READING)
        db.commit()
    hiring.enqueue_brief(agency_id, campaign_id)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m app.modules.ingestion.backfill_briefs",
        description="Queue the reading of a brief for every campaign without a current one.",
    )
    parser.add_argument("--agency", metavar="SLUG", help="only this agency (default: every one)")
    parser.add_argument(
        "--rate",
        type=int,
        default=DEFAULT_RATE,
        help="campaigns queued per minute (default %(default)s)",
    )
    parser.add_argument("--dry-run", action="store_true", help="only count")
    return parser


def main(
    argv: Sequence[str] | None = None,
    *,
    owner_session: Callable[[], Session] = maintenance.owner_session,
    open_session: Callable[[uuid.UUID], Session] = _tenant_session,
    sleep: Callable[[float], None] = time.sleep,
) -> int:
    args = _parser().parse_args(argv)
    if args.rate < 1:
        print("backfill_briefs: --rate must be at least 1", file=sys.stderr)
        return 2
    with owner_session() as db:  # every agency, on purpose
        agencies = [(a.id, a.slug) for a in identity_service.all_agencies_sync(db)]
    if args.agency is not None:
        agencies = [(i, slug) for i, slug in agencies if slug == args.agency]
        if not agencies:
            print(
                f"backfill_briefs: there is no agency with the slug {args.agency!r}",
                file=sys.stderr,
            )
            return 1

    todo = plan(agencies, open_session)
    campaigns = [item for items in todo.values() for item in items]
    where = (
        ", ".join(f"{slug}: {len(items)}" for slug, items in sorted(todo.items())) or "no agency"
    )
    print(f"backfill_briefs: {len(campaigns)} campaigns need a brief ({where})")
    if args.dry_run or not campaigns:
        return 0
    elapsed = enqueue_paced(
        campaigns,
        rate=args.rate,
        enqueue=lambda campaign_id, agency_id: mark_and_enqueue(
            open_session, campaign_id, agency_id
        ),
        sleep=sleep,
    )
    print(f"backfill_briefs: queued {len(campaigns)} read_campaign_brief tasks in {elapsed:.1f} s")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
