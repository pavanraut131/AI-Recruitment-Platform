"""Run one rediscovery run on the golden set and report it (E8-04, spec EPIC-06-08 §7, §14).

Usage (inside the backend container, with the golden set loaded: ``make eval-search`` or
``python -m app.devtools.golden_talent``)::

    python -m app.devtools.run_rediscovery [--max-candidates N] [--out PATH] [--keep]
                                           [--expect-provider fake|gemini]

For the owner: the real-model run of E8-04 (and after a prompt or model change). It makes a
campaign in the golden agency (a Backend Engineer asking for Go and Kafka, Redis a plus), runs
the whole graph **in this process** with the stack's AI provider up to the point where it waits
for decisions (no Celery: :func:`app.modules.agents.rediscovery.run`), and prints a Markdown
report: the outcome, the duration, the model calls, the tokens and the cost (from
``AI_PRICES_USD_PER_MTOKEN``), every step, the queries of each round, and each suggestion with
its verdicts and verified quotes. ``--out`` also writes it (e.g. ``docs/evals/rediscovery-<date>.md``).

Requests: one ``brief_job``, one ``plan_queries`` per round (at most 3), one
``assess_candidate`` per candidate checked (``--max-candidates``, default 5; the product's 15
would use most of Gemini's free daily allowance of generation requests) and one
``draft_outreach``: about 10 with the default, plus a repair or a retry when an answer is
invalid. Each query is also embedded. Only fictional data is sent.

Afterwards the run, its rows and its checkpoints, and the campaign are deleted, unless
``--keep`` (to look at the run in the app). Exit status 0 when the run reached its decisions or
completed, 1 otherwise. Refused with ``APP_ENV=production``.
"""

from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import sys
import time
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from sqlalchemy import create_engine, delete, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

from app.devtools import eval_search, golden_data, golden_talent
from app.modules.agents import checkpointer, rediscovery
from app.modules.agents.models import AgentRun, AgentStep, AgentSuggestion
from app.modules.ai.service import get_ai_service
from app.modules.hiring import service as hiring_service
from app.modules.hiring.models import Campaign
from app.modules.talent import service as talent_service
from app.modules.talent.models import Person
from app.platform.config import settings
from app.platform.tenancy import bind

CAMPAIGN_TITLE: Final = "Agent check: Go and Kafka (run_rediscovery)"
ROLE: Final = "Backend Engineer"
REQUIRED_SKILLS: Final = ("Go", "Kafka")
DESCRIPTION: Final = (
    "We run a payments platform on event streams and need a backend engineer to build its "
    "services. Redis is a plus."
)
DEFAULT_MAX_CANDIDATES: Final = 5

SessionFactory = Callable[[], Session]


class RunRefused(RuntimeError):
    """The run cannot be made here (no golden set, or not indexed with this provider)."""


@dataclass
class Outcome:
    report: str
    ok: bool


def check_index(open_session: SessionFactory, agency_id: uuid.UUID) -> int:
    """How many People the agency has, every one indexed with the provider's embedding model;
    :class:`RunRefused` otherwise (the run would search vectors of another model)."""
    model = get_ai_service().embedding_model
    with open_session() as db:
        people = len(list(db.scalars(select(Person.id))))
        gaps = talent_service.index_gaps(db, agency_id, model=model)
    if not people:
        raise RunRefused("the agency has no People: load the golden set first")
    if gaps.without_chunks or gaps.other_model_only:
        raise RunRefused(
            f"{gaps.without_chunks + gaps.other_model_only} People are not indexed with {model}: "
            "load the golden set again with this provider (golden_talent --reset)"
        )
    return people


def create_run(
    open_session: SessionFactory,
    agency_id: uuid.UUID,
    *,
    title: str = CAMPAIGN_TITLE,
    role: str = ROLE,
    description: str = DESCRIPTION,
    required_skills: Sequence[str] = REQUIRED_SKILLS,
) -> tuple[uuid.UUID, uuid.UUID]:
    """A campaign (this command's, unless given; ``eval_agent`` gives its briefs') and a queued
    run for it; their ids."""
    with open_session() as db:
        client_id = hiring_service.first_client_id(db, agency_id)
        if client_id is None:
            raise RunRefused("the agency has no active client")
        campaign = Campaign(
            id=uuid.uuid4(), agency_id=agency_id, client_id=client_id, title=title, role=role,
            description=description, required_skills=list(required_skills), status="active",
        )  # fmt: skip
        run_id = uuid.uuid4()
        db.add(campaign)
        db.add(
            AgentRun(
                id=run_id, agency_id=agency_id, campaign_id=campaign.id, kind="rediscovery",
                status="queued", thread_id=checkpointer.thread_id(agency_id, run_id),
                started_by_user_id=uuid.UUID(int=0),
            )
        )  # fmt: skip
        db.commit()
        return campaign.id, run_id


def remove_run(
    open_session: SessionFactory, agency_id: uuid.UUID, campaign_id: uuid.UUID, run_id: uuid.UUID
) -> None:
    """Delete the run (its suggestions, decisions and steps go with it), its checkpoints and
    the campaign."""
    with checkpointer.open_for(agency_id) as saver:
        saver.delete_thread(checkpointer.thread_id(agency_id, run_id))
    with open_session() as db:
        db.execute(delete(AgentRun).where(AgentRun.id == run_id))
        db.execute(delete(Campaign).where(Campaign.id == campaign_id))
        db.commit()


def run(
    open_session: SessionFactory,
    agency_id: uuid.UUID,
    *,
    max_candidates: int = DEFAULT_MAX_CANDIDATES,
    keep: bool = False,
    today: dt.date | None = None,
) -> Outcome:
    """Make, run, report and (unless ``keep``) remove one run in ``agency_id``."""
    people = check_index(open_session, agency_id)
    campaign_id, run_id = create_run(open_session, agency_id)
    ctx = rediscovery.RunContext(agency_id=agency_id, run_id=run_id, session=open_session)
    shortlist = rediscovery.SHORTLIST
    rediscovery.SHORTLIST = max_candidates
    started = time.monotonic()
    try:
        outcome = rediscovery.run(ctx)
        seconds = time.monotonic() - started
        report = _report(open_session, run_id, outcome, seconds, people, today or dt.date.today())
    finally:
        rediscovery.SHORTLIST = shortlist
        if not keep:
            remove_run(open_session, agency_id, campaign_id, run_id)
    return Outcome(report=report, ok=outcome in ("waiting", "completed"))


# ── The report ────────────────────────────────────────────────
def _report(
    open_session: SessionFactory,
    run_id: uuid.UUID,
    outcome: str,
    seconds: float,
    people: int,
    today: dt.date,
) -> str:
    with open_session() as db:
        agent_run = db.get(AgentRun, run_id)
        assert agent_run is not None
        steps = list(
            db.scalars(select(AgentStep).where(AgentStep.run_id == run_id).order_by(AgentStep.seq))
        )
        found = list(
            db.scalars(
                select(AgentSuggestion)
                .where(AgentSuggestion.run_id == run_id)
                .order_by(AgentSuggestion.rank)
            )
        )
        names = {p.id: p.full_name for p in db.scalars(select(Person))}
        texts = {}
        if found:
            stored = talent_service.profile_chunks(db, [s.person_id for s in found])
            texts = {str(c.id): c.text for chunks in stored.values() for c in chunks}

    model = settings.GEMINI_AGENT_MODEL if settings.AI_PROVIDER == "gemini" else "fake"
    lines = [
        f"# Rediscovery run on the golden set, {today.isoformat()}",
        "",
        f"`python -m app.devtools.run_rediscovery` (E8-04): a campaign for a **{ROLE}** asking for "
        f"{' and '.join(REQUIRED_SKILLS)} (Redis a plus), on the golden agency's {people} "
        f"fictional People. Provider `{settings.AI_PROVIDER}`, agent model `{model}`, embeddings "
        f"`{get_ai_service().embedding_model}`; at most {rediscovery.SHORTLIST} candidates checked.",
    ]
    lines += [
        "",
        "## Result",
        "",
        "| | |",
        "|---|---|",
        f"| outcome | {outcome} (status `{agent_run.status}`"
        + (f", error `{agent_run.error_code}`" if agent_run.error_code else "")
        + ") |",
        f"| duration | {seconds:.1f} s |",
        f"| rounds | {agent_run.rounds} |",
        f"| candidates checked | {agent_run.candidates_checked} |",
        f"| suggestions | {agent_run.suggestion_count} |",
        f"| model calls | {agent_run.model_calls} (budget {rediscovery.MAX_MODEL_CALLS}) |",
        f"| tokens in / out | {agent_run.input_tokens} / {agent_run.output_tokens} "
        f"(budget {rediscovery.MAX_TOKENS}) |",
        f"| embedding tokens | {agent_run.embedding_tokens} |",
        f"| cost | ${float(agent_run.cost_usd):.4f} |",
        f"| calls per model | {_pairs(agent_run.models or {})} |",
        f"| prompt versions | {', '.join(sorted((agent_run.prompt_versions or {}).values()))} |",
        "",
        "## Queries",
        "",
    ]
    for entry in agent_run.queries or []:
        texts_of_round = "; ".join(f"`{q['text']}`" for q in entry["queries"])
        lines.append(f"- round {entry['round']}: {texts_of_round}")
    lines += [
        "",
        "## Steps",
        "",
        "| # | node | attempt | status | ms | model | prompt | in | out | cost | detail |",
        "|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for step in steps:
        lines.append(
            f"| {step.seq} | {step.node} | {step.attempt} | {step.status} | {step.duration_ms} "
            f"| {step.model or ''} | {step.prompt_version or ''} | {step.input_tokens} "
            f"| {step.output_tokens} | {float(step.cost_usd):.5f} | {_pairs(step.detail or {})} |"
        )
    lines += ["", "## Suggestions", ""]
    if not found:
        lines.append("None.")
    for suggestion in found:
        lines += [
            f"### {suggestion.rank}. {names.get(suggestion.person_id, suggestion.person_id)}",
            "",
            f"Must-have score {suggestion.must_have_score:.2f} "
            f"({suggestion.met_count}/{suggestion.must_have_count} met), RRF "
            f"{(suggestion.rrf or 0):.4f}, quotes dropped {suggestion.dropped_quotes}.",
            "",
        ]
        for verdict in suggestion.verdicts:
            kind = "must" if verdict["must_have"] else "nice"
            lines.append(f"- **{verdict['requirement']}** ({kind}): {verdict['verdict']}")
            for quote in verdict["evidence"]:
                found_in = (
                    "in its chunk"
                    if quote["quote"] in texts.get(quote["chunk_id"], "")
                    else "NOT FOUND"
                )
                lines.append(
                    f"  - \u201c{quote['quote']}\u201d \u2014 {quote['label']} ({found_in})"
                )
        if suggestion.outreach_line:
            lines += ["", f"Outreach line: {suggestion.outreach_line}"]
        lines.append("")
    if agent_run.outreach_template:
        lines += ["## Outreach template", "", "```", agent_run.outreach_template, "```", ""]
    return "\n".join(lines)


def _pairs(values: dict[str, object]) -> str:
    return ", ".join(f"{k} {v}" for k, v in sorted(values.items()))


# ── The command ───────────────────────────────────────────────
def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m app.devtools.run_rediscovery",
        description="One rediscovery run on the golden set, reported (E8-04).",
    )
    parser.add_argument("--agency", default=golden_data.AGENCY_SLUG, help="the golden agency")
    parser.add_argument(
        "--max-candidates", type=int, default=DEFAULT_MAX_CANDIDATES,
        help=f"candidates to check, 1-{rediscovery.SHORTLIST} (one model call each)",
    )  # fmt: skip
    parser.add_argument("--out", type=Path, help="also write the report to this file")
    parser.add_argument("--keep", action="store_true", help="keep the run and its campaign")
    parser.add_argument("--expect-provider", choices=("fake", "gemini"))
    args = parser.parse_args(argv)
    if not 1 <= args.max_candidates <= rediscovery.SHORTLIST:
        parser.error(f"--max-candidates must be between 1 and {rediscovery.SHORTLIST}")
    try:
        golden_talent.ensure_not_production()
        golden_talent.ensure_provider(args.expect_provider)
        agency_id = asyncio.run(eval_search._agency_id(args.agency))
    except (golden_talent.GoldenRefused, eval_search.EvalFailed) as exc:
        print(exc, file=sys.stderr)
        return 1
    engine = create_engine(settings.SYNC_DATABASE_URL, poolclass=NullPool)

    def open_session() -> Session:
        session = Session(engine, expire_on_commit=False)
        bind(session, agency_id)
        return session

    try:
        outcome = run(open_session, agency_id, max_candidates=args.max_candidates, keep=args.keep)
    except RunRefused as exc:
        print(exc, file=sys.stderr)
        return 1
    finally:
        engine.dispose()
    print(outcome.report)
    if args.out:
        args.out.write_text(outcome.report + "\n", encoding="utf-8")
        print(f"\nreport written to {args.out}", file=sys.stderr)
    return 0 if outcome.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
