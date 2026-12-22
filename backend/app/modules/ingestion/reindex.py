"""Re-index People for talent search (spec EPIC-06-08 §6.7, E6-03): the backfill.

Usage (inside the backend container)::

    docker compose exec backend python -m app.modules.ingestion.reindex \\
        [--agency SLUG] [--model NAME] [--only-missing] [--rate N] [--dry-run]

It lists the People to index and **enqueues one** ``ingestion.index_person`` **per Person, with
that Person's own agency**; the ``worker_ai`` workers do the work. Which People:

- of every agency with ``semantic_search`` on, or only ``--agency`` (refused when its flag is
  off: indexing is not on for an agency until its flag is, spec §13);
- who have a profile (a skill, a job, a project, a degree or a certificate);
- all of them by default. Indexing is idempotent, so a Person whose chunks are current costs a
  task and no embedding call;
- ``--only-missing``: only those with no chunk made by the configured embedding model
  (``gemini-embedding-2@768``, ``fake-hash@768``, …): never indexed, or indexed by another model;
- ``--model NAME``: only those with chunks made by ``NAME``, e.g. the old model after a change of
  ``GEMINI_EMBEDDING_MODEL`` (the workers always embed with the configured one).

**Throttled:** at most ``--rate`` People a minute (default ``INDEX_BACKFILL_PEOPLE_PER_MINUTE``,
30), the enqueues spaced evenly, so the provider's free-tier limits are not hit all at once; the
command runs until the last one is queued and then prints how many it queued and how long that
took. ``--dry-run`` only counts.

It refuses (exit 1) when ``EMBEDDING_DIMENSIONS`` is not the vector column's size. Like the other
operator commands it connects as the owner role (``MIGRATION_DATABASE_URL``,
``app.platform.maintenance``): it reads every agency's People, which the application role's
row-level security would not show.

The same work, for one agency and paced by Celery instead, starts by itself when an operator
turns ``semantic_search`` on (``python -m app.modules.identity.cli features``): the
``ingestion.backfill_agency`` task, which queues only the missing People.
"""

from __future__ import annotations

import argparse
import sys
import time
import uuid
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from sqlalchemy.orm import Session

from app.modules.ai.service import get_ai_service
from app.modules.identity import service as identity_service
from app.modules.ingestion import indexing, tasks
from app.modules.talent import service as talent_service
from app.platform import maintenance
from app.platform.config import settings


class ReindexRefused(Exception):
    """The command cannot run as asked (a misconfiguration, an unknown or unflagged agency)."""


@dataclass(frozen=True, slots=True)
class Plan:
    model: str
    people: list[tuple[uuid.UUID, uuid.UUID]]  # (person, its agency)
    agencies: dict[uuid.UUID, str]  # id -> slug, the flagged agencies considered


def plan(db: Session, *, agency: str | None, model: str | None, only_missing: bool) -> Plan:
    """Who to enqueue (see the module docstring)."""
    try:
        indexing.check_dimensions(db)
    except indexing.IndexingMisconfigured as exc:
        raise ReindexRefused(str(exc)) from exc
    flagged = {
        a.id: a.slug for a in identity_service.agencies_with_feature_sync(db, indexing.SEARCH)
    }
    if agency is not None:
        agency_id = identity_service.agency_id_by_slug(db, agency)
        if agency_id is None:
            raise ReindexRefused(f"there is no agency with the slug {agency!r}")
        if agency_id not in flagged:
            raise ReindexRefused(
                f"{agency!r} does not have semantic_search on: turn it on first "
                f"(python -m app.modules.identity.cli features --agency {agency} "
                "--enable semantic_search), which also queues its backfill"
            )
        flagged = {agency_id: flagged[agency_id]}
    current = get_ai_service().embedding_model
    people = talent_service.people_to_index(
        db,
        agency_ids=list(flagged),
        model=current,
        only_missing=only_missing,
        from_model=model,
    )
    return Plan(current, people, flagged)


def enqueue_paced(
    people: Sequence[tuple[uuid.UUID, uuid.UUID]],
    *,
    rate: int,
    enqueue: Callable[[uuid.UUID, uuid.UUID], None],
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> float:
    """Enqueue every Person, at most ``rate`` a minute (the i-th at ``i * 60 / rate`` seconds
    from the start); the seconds it took."""
    interval = 60.0 / rate
    start = clock()
    for i, (person_id, agency_id) in enumerate(people):
        wait = start + i * interval - clock()
        if wait > 0:
            sleep(wait)
        enqueue(person_id, agency_id)
    return clock() - start


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m app.modules.ingestion.reindex",
        description="Queue the indexing of People for talent search (one task per Person).",
    )
    parser.add_argument(
        "--agency",
        metavar="SLUG",
        help="only this agency (default: every one with semantic_search on)",
    )
    parser.add_argument(
        "--model",
        metavar="NAME",
        help="only People with chunks made by this embedding model (e.g. the previous one)",
    )
    parser.add_argument(
        "--only-missing",
        action="store_true",
        help="only People without chunks of the configured embedding model",
    )
    parser.add_argument(
        "--rate",
        type=int,
        default=settings.INDEX_BACKFILL_PEOPLE_PER_MINUTE,
        help="People queued per minute (default %(default)s)",
    )
    parser.add_argument("--dry-run", action="store_true", help="only count")
    return parser


def main(
    argv: Sequence[str] | None = None,
    *,
    session_factory: Callable[[], Session] | None = None,
    enqueue: Callable[[uuid.UUID, uuid.UUID], None] = tasks.enqueue_index_person,
    sleep: Callable[[float], None] = time.sleep,
) -> int:
    args = _parser().parse_args(argv)
    if args.rate < 1:
        print("reindex: --rate must be at least 1", file=sys.stderr)
        return 2
    try:
        with (session_factory or maintenance.owner_session)() as db:  # every agency, on purpose
            todo = plan(db, agency=args.agency, model=args.model, only_missing=args.only_missing)
    except ReindexRefused as exc:
        print(f"reindex: {exc}", file=sys.stderr)
        return 1

    per_agency = Counter(agency_id for _, agency_id in todo.people)
    where = (
        ", ".join(
            f"{slug}: {per_agency[agency_id]}"
            for agency_id, slug in sorted(todo.agencies.items(), key=lambda item: item[1])
        )
        or "no agency has semantic_search on"
    )
    print(f"reindex: {len(todo.people)} People to index with {todo.model} ({where})")
    if args.dry_run or not todo.people:
        return 0
    minutes = len(todo.people) / args.rate
    print(f"reindex: queueing at {args.rate} a minute (about {minutes:.1f} min)")
    elapsed = enqueue_paced(todo.people, rate=args.rate, enqueue=enqueue, sleep=sleep)
    print(f"reindex: queued {len(todo.people)} index_person tasks in {elapsed:.1f} s")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
