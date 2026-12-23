"""Measure talent search on the golden set (spec EPIC-06-08 §11.3, E6-05).

Usage (inside the backend container, after ``python -m app.devtools.golden_talent``)::

    python -m app.devtools.eval_search [--json PATH] [--check BASELINE] [--write-baseline PATH]
                                       [--expect-provider fake|gemini]

For each of the golden set's 40 queries (:mod:`app.devtools.golden_data`), embedded with the
stack's AI provider, it runs the search three ways (``text`` only, ``vector`` only, and the
product's ``hybrid`` fusion) with both ways of scoring a Person (``max``, ``top3_sum``), as the
application role in the golden agency, and scores the top :data:`K` People against the grades the
golden set knows by construction:

- **recall@10:** the share of the fully relevant People (grade 2) found in the top 10, out of at
  most 10 (a query with 30 relevant People can find only 10 in a top 10, which scores 1).
- **MRR:** the mean of 1 / the rank of the first fully relevant Person (0 when none is in the top
  10).
- **nDCG@10:** the top 10's discounted gain (2^grade - 1, so partly relevant People count a
  little) against the best possible order.

It prints a table (all queries, then by kind: words, paraphrase, skills) and can write the full
report as JSON (``--json``, per query too). ``--check`` compares with a baseline report and exits
1 when any metric of any method fell by more than :data:`TOLERANCE`; ``--write-baseline`` writes
one. With the fake provider the numbers are deterministic, which is what CI checks
(``tests/talent/test_search_quality.py``, against :data:`FAKE_BASELINE`). They say whether the
plumbing still ranks as it did, **not** how good the search is: the fake's vectors only count
shared words, so paraphrases find little. Quality is the real model's run (``make eval-search
EVAL_PROVIDER=gemini``), written up under ``docs/evals/``.
"""

from __future__ import annotations

import argparse
import asyncio
import functools
import json
import math
import sys
import uuid
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

from sqlalchemy import create_engine, select
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

from app.devtools import golden_data, golden_talent
from app.devtools.golden_data import GoldenQuery, GoldenSet
from app.modules.ai.service import AIService, get_ai_service
from app.modules.identity import service as identity
from app.modules.talent import service as talent_service
from app.modules.talent.models import PersonIdentifier
from app.platform.config import settings
from app.platform.tenancy import bind

K: Final = 10
METHODS: Final[tuple[talent_service.SearchMethod, ...]] = ("text", "vector", "hybrid")
SCORINGS: Final[tuple[talent_service.PersonScoring, ...]] = ("max", "top3_sum")
METRICS: Final = ("recall@10", "mrr", "ndcg@10")
TOLERANCE: Final = 0.001
FAKE_BASELINE: Final = Path(__file__).with_name("search_baseline_fake.json")


class EvalFailed(RuntimeError):
    """The evaluation cannot run (no golden agency, People missing, the wrong provider)."""


# ── Metrics (pure) ───────────────────────────────────────────
def recall_at(ranked: Sequence[str], grades: Mapping[str, int], k: int = K) -> float:
    """Fully relevant People in the top ``k``, out of ``min(their number, k)``."""
    full = {key for key, g in grades.items() if g == 2}
    if not full:
        raise ValueError("a golden query has at least one fully relevant Person")
    return len(full.intersection(ranked[:k])) / min(len(full), k)


def reciprocal_rank(ranked: Sequence[str], grades: Mapping[str, int], k: int = K) -> float:
    """1 / the rank of the first fully relevant Person in the top ``k``; 0 without one."""
    for rank, key in enumerate(ranked[:k], start=1):
        if grades.get(key) == 2:
            return 1 / rank
    return 0.0


def ndcg_at(ranked: Sequence[str], grades: Mapping[str, int], k: int = K) -> float:
    """Normalised discounted cumulative gain of the top ``k`` (gain ``2^grade - 1``)."""

    def dcg(gs: Iterable[int]) -> float:
        return sum((2**g - 1) / math.log2(i + 2) for i, g in enumerate(gs))

    ideal = dcg(sorted(grades.values(), reverse=True)[:k])
    return dcg(grades.get(key, 0) for key in ranked[:k]) / ideal if ideal else 0.0


def scores(ranked: Sequence[str], grades: Mapping[str, int]) -> dict[str, float]:
    return {
        "recall@10": recall_at(ranked, grades),
        "mrr": reciprocal_rank(ranked, grades),
        "ndcg@10": ndcg_at(ranked, grades),
    }


def _mean(rows: Sequence[Mapping[str, float]]) -> dict[str, float]:
    return {m: round(sum(r[m] for r in rows) / len(rows), 4) for m in METRICS}


# ── The run ─────────────────────────────────────────────────
@dataclass(frozen=True, slots=True)
class Run:
    """One query's ranked People (golden emails) per ``method/scoring``."""

    query: GoldenQuery
    ranked: dict[str, list[str]]


def variant(method: str, scoring: str) -> str:
    return f"{method}/{scoring}"


def golden_emails(session: Session) -> dict[uuid.UUID, str]:
    """Every Person of the session's agency with a golden email, by id."""
    rows = session.execute(
        select(PersonIdentifier.person_id, PersonIdentifier.value_normalized).where(
            PersonIdentifier.kind == "email",
            PersonIdentifier.value_normalized.like(f"%@{golden_data.EMAIL_DOMAIN}"),
        )
    ).all()
    return {person_id: email for person_id, email in rows}


def run_queries(session: Session, golden: GoldenSet, ai: AIService, k: int = K) -> list[Run]:
    """Every golden query, every method and scoring, in the session's agency (which must hold
    every golden Person: :class:`EvalFailed` otherwise)."""
    emails = golden_emails(session)
    missing = set(golden.by_email) - set(emails.values())
    if missing:
        raise EvalFailed(
            f"{len(missing)} of the {len(golden.people)} golden People are not in this agency "
            "(load them: python -m app.devtools.golden_talent)"
        )
    model = ai.embedding_model
    runs: list[Run] = []
    for query in golden.queries:
        vector = golden_talent.with_quota_retries(
            functools.partial(ai.embed_query, query.text)
        ).values
        ranked: dict[str, list[str]] = {}
        for method in METHODS:
            for scoring in SCORINGS:
                hits = talent_service.search_sync(
                    session, query.text, vector, model=model, k=k, scoring=scoring, method=method
                )
                ranked[variant(method, scoring)] = [
                    emails[h.person_id] for h in hits if h.person_id in emails
                ]
                session.rollback()  # each search in its own transaction, as the API's
        runs.append(Run(query, ranked))
    return runs


def report(golden: GoldenSet, runs: Sequence[Run], *, model: str) -> dict[str, Any]:
    """The JSON report: means for every variant (all queries and per kind), and per query."""
    variants = [variant(m, s) for m in METHODS for s in SCORINGS]
    per_query: dict[str, dict[str, Any]] = {}
    for run in runs:
        grades = golden.grades(run.query)
        per_query[run.query.key] = {
            "text": run.query.text,
            "kind": run.query.kind,
            "fully_relevant": sum(g == 2 for g in grades.values()),
            **{v: {m: round(x, 4) for m, x in scores(run.ranked[v], grades).items()}
               for v in variants},
        }  # fmt: skip
    kinds = sorted({run.query.kind for run in runs})
    results = {}
    for v in variants:
        rows = [q[v] for q in per_query.values()]
        results[v] = {"all": _mean(rows)} | {
            kind: _mean([q[v] for q in per_query.values() if q["kind"] == kind]) for kind in kinds
        }
    return {
        "embedding_model": model,
        "k": K,
        "people": len(golden.people),
        "queries": len(runs),
        "results": results,
        "per_query": per_query,
    }


def table(data: Mapping[str, Any]) -> str:
    """The report's means as a Markdown table, all queries then per kind."""
    results: dict[str, dict[str, dict[str, float]]] = data["results"]
    groups = list(next(iter(results.values())))
    lines = [
        f"embedding model `{data['embedding_model']}`, {data['people']} People, "
        f"{data['queries']} queries, top {data['k']}",
        "",
        "| method / scoring | " + " | ".join(f"{g}: {m}" for g in groups for m in METRICS) + " |",
        "|---|" + "---:|" * (len(groups) * len(METRICS)),
    ]
    for v, by_group in results.items():
        cells = [f"{by_group[g][m]:.3f}" for g in groups for m in METRICS]
        lines.append(f"| {v} | " + " | ".join(cells) + " |")
    return "\n".join(lines)


def regressions(
    current: Mapping[str, Any], baseline: Mapping[str, Any], tolerance: float = TOLERANCE
) -> list[str]:
    """Every metric that fell by more than ``tolerance`` from the baseline, as a sentence."""
    found = []
    for v, by_group in baseline["results"].items():
        for group, metrics in by_group.items():
            for metric, before in metrics.items():
                now = current["results"].get(v, {}).get(group, {}).get(metric)
                if now is None:
                    found.append(f"{v} {group} {metric}: missing (baseline {before:.4f})")
                elif now < before - tolerance:
                    found.append(f"{v} {group} {metric}: {now:.4f} < baseline {before:.4f}")
    return found


def baseline_of(data: Mapping[str, Any]) -> dict[str, Any]:
    """What a baseline keeps: the model and the means (not the per-query detail)."""
    return {k: data[k] for k in ("embedding_model", "k", "people", "queries", "results")}


# ── The CLI ─────────────────────────────────────────────────
async def _agency_id(slug: str) -> uuid.UUID:
    engine = create_async_engine(settings.DATABASE_URL, poolclass=NullPool)
    try:
        async with AsyncSession(engine) as db:
            agency = await identity.get_agency_by_slug(db, slug)
    finally:
        await engine.dispose()
    if agency is None:
        raise EvalFailed(
            f"no agency {slug!r}: load the golden set first (python -m app.devtools.golden_talent)"
        )
    return agency.id


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m app.devtools.eval_search",
        description="Search quality on the golden set: recall@10, MRR, nDCG@10 (E6-05).",
    )
    parser.add_argument("--agency", default=golden_data.AGENCY_SLUG, help="the golden agency")
    parser.add_argument("--json", type=Path, help="write the full report here")
    parser.add_argument("--check", type=Path, help="fail on a regression against this baseline")
    parser.add_argument("--write-baseline", type=Path, help="write the means here as a baseline")
    parser.add_argument(
        "--expect-provider", choices=("fake", "gemini"), help="refuse if the stack uses another"
    )
    args = parser.parse_args(argv)
    try:
        golden_talent.ensure_provider(args.expect_provider)
        agency_id = asyncio.run(_agency_id(args.agency))
        ai = get_ai_service()
        golden = golden_data.build()
        engine = create_engine(settings.SYNC_DATABASE_URL, poolclass=NullPool)
        try:
            with Session(engine) as session:
                bind(session, agency_id)
                runs = run_queries(session, golden, ai)
        finally:
            engine.dispose()
    except (EvalFailed, golden_talent.GoldenRefused) as exc:
        print(exc, file=sys.stderr)
        return 1
    data = report(golden, runs, model=ai.embedding_model)
    print(table(data))
    if args.json:
        args.json.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        print(f"\nreport written to {args.json}")
    if args.write_baseline:
        args.write_baseline.write_text(
            json.dumps(baseline_of(data), indent=2) + "\n", encoding="utf-8"
        )
        print(f"baseline written to {args.write_baseline}")
    if args.check:
        found = regressions(data, json.loads(args.check.read_text(encoding="utf-8")))
        if found:
            print(f"\n{len(found)} regressions against {args.check}:", file=sys.stderr)
            for line in found:
                print(f"  {line}", file=sys.stderr)
            return 1
        print(f"\nno regression against {args.check}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
