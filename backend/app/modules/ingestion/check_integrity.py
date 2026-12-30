"""Check resumes stored before E7-04 for hidden text and instructions (spec EPIC-07 §7.4).

Usage (inside the backend container)::

    docker compose exec backend python -m app.modules.ingestion.check_integrity \\
        [--agency SLUG] [--dry-run]

Every resume of every agency (or only ``--agency``) that has text and no ``resume_integrity``
row is checked from its stored PDF (:func:`integrity.check_stored`): the row is written, and when
the PDF holds hidden text, the resume's ``raw_text`` loses it and its extraction is cleared, so
the next scoring extracts it again. No model call, so nothing is throttled. ``--dry-run`` checks
and counts, and writes nothing.

Run it once on each environment after E7-04 merges (§13). Until it has run, the AI task and the
rescore check a resume without a row before it reaches a model (the guard), so skipping it
costs only time at the first rescore. A resume whose PDF is missing or unreadable is reported
and left without a row: it can't be scored again until it is uploaded again.
"""

from __future__ import annotations

import argparse
import functools
import sys
import uuid
from collections import Counter
from collections.abc import Callable, Sequence

from sqlalchemy.orm import Session

from app.modules.identity import service as identity_service
from app.modules.ingestion import integrity, repository, tasks
from app.platform import maintenance
from app.platform.tenancy import bind


def _tenant_session(agency_id: uuid.UUID) -> Session:
    session = tasks.SyncSession()
    bind(session, agency_id)
    return session


def check_agency(open_session: Callable[[], Session], *, dry_run: bool = False) -> Counter[str]:
    """Check the agency's unchecked resumes; the tally of what happened."""
    with open_session() as db:
        resume_ids = repository.unchecked_resume_ids_sync(db)
    tally: Counter[str] = Counter()
    for resume_id in resume_ids:
        result = integrity.check_stored(open_session, resume_id, dry_run=dry_run)
        tally[result.outcome] += 1
        if result.text_removed:
            tally["text_removed"] += 1
        for kind in result.flags:
            tally[kind] += 1
    return tally


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m app.modules.ingestion.check_integrity",
        description="Check stored resumes that have no integrity check (hidden text, "
        "instructions aimed at the AI).",
    )
    parser.add_argument("--agency", metavar="SLUG", help="only this agency (default: every one)")
    parser.add_argument("--dry-run", action="store_true", help="check and count, write nothing")
    return parser


def _summary(slug: str, tally: Counter[str]) -> str:
    return (
        f"{slug}: {tally['checked']} checked, {tally['text_removed']} with hidden text removed "
        f"(extraction cleared), {tally['hidden_text']} flagged for hidden text, "
        f"{tally['instructions']} for instructions, {tally['pdf_missing']} without a readable PDF"
    )


def main(
    argv: Sequence[str] | None = None,
    *,
    owner_session: Callable[[], Session] = maintenance.owner_session,
    open_session: Callable[[uuid.UUID], Session] = _tenant_session,
) -> int:
    args = _parser().parse_args(argv)
    with owner_session() as db:  # every agency, on purpose
        agencies = [(a.id, a.slug) for a in identity_service.all_agencies_sync(db)]
    if args.agency is not None:
        agencies = [(i, slug) for i, slug in agencies if slug == args.agency]
        if not agencies:
            print(
                f"check_integrity: there is no agency with the slug {args.agency!r}",
                file=sys.stderr,
            )
            return 1
    mode = " (dry run: nothing written)" if args.dry_run else ""
    total: Counter[str] = Counter()
    for agency_id, slug in agencies:
        tally = check_agency(functools.partial(open_session, agency_id), dry_run=args.dry_run)
        total += tally
        print(f"check_integrity{mode}: {_summary(slug, tally)}")
    print(f"check_integrity{mode}: {_summary('all agencies', total)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
