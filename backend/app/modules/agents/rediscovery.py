"""The rediscovery run on LangGraph (spec EPIC-06-08 §7.2–7.7; E8-02, E8-04, E8-05).

::

    START → understand → plan_search → retrieve → evaluate ─┬─ enough, or round 3 ─▶ check_each × N
                             ▲   └─ no new query ──────────────────────────────────▶ (Send, ≤ 15)
                             └──── too few (round < 3) ─────┘
    check_each ─▶ select ─┬─ no suggestion ─▶ END (completed)
                          └─▶ draft ─▶ wait ⇄ apply ─▶ END (every suggestion decided)

- ``understand``: the campaign's brief through ``ai.brief_job`` → ``agent_runs.brief``.
- ``plan_search``: ``ai.plan_queries``, plus one plain query of the searchable must-haves →
  ``agent_runs.queries`` (one entry per round).
- ``retrieve``: each query embedded and searched (``talent.search_sync``, k 30, without the
  People already in the campaign or skipped for it in the last 90 days); the lists fused by
  Reciprocal Rank Fusion; the 15 best People with their best chunks.
- ``evaluate`` (no model): each candidate's **coverage**, the share of searchable must-haves
  whose words appear in their retrieved chunks. Enough: 5 candidates at 0.5 or more. Otherwise,
  before round 3, back to ``plan_search`` with the weakly covered must-haves as feedback (unless
  the round found no new query to try).
- ``check_each``, one per candidate, 4 at a time: ``ai.assess_candidate`` on their chunks (at
  most 7 retrieved, plus their skills chunk), then **every quote verified** against the stored
  text (:mod:`app.modules.agents.evidence`) → an ``agent_suggestions`` row (``pending``). A
  candidate whose answer stays invalid is dropped, not the run: only quota, cancellation, the
  budget and the time limit stop it.
- ``select`` (no model): rank by must-have score, then nice-to-haves, then RRF; keep the 10 best
  with at least one verified ``met``; delete the rest.
- ``draft``: ``ai.draft_outreach`` → ``agent_runs.outreach_template`` (unless the person who
  started the run gave one) and each suggestion's ``outreach_line``.
- ``wait`` (no model): publishes the run as waiting and interrupts; nothing else (a resume runs
  it again from its start). ``apply`` (no model, plain code): each suggestion decided since the
  last time, once. An approval copies the Person's latest resume into the campaign (row and PDF),
  creates the application on the copy in the ``sourced`` stage and queues its scoring
  (:func:`_apply_one`: every step safe to repeat after a crash). Back to ``wait`` while any
  suggestion is undecided; :func:`expire` ends a run left waiting for 14 days.

**What the checkpoint holds: control flow and ids**, never facts (§7.1): the round, the feedback
(requirement ids), the search hits (Person and chunk ids), the shortlist (ids and scores) and the
assessments (ids and scores). The brief, the queries, the suggestions and their evidence are rows,
written by the nodes.

**A step** (:func:`_step`) per node attempt: it checks for cancellation and marks the run's step
in a short transaction, runs the node's work (reads and model calls) **outside any lock**, then
in a second short transaction checks for cancellation again (a cancelled run's work is
discarded), writes the node's results with an ``agent_steps`` row (attempt, duration, tokens,
model, prompt version, cost) and adds them to the run's totals. So the parallel assessments and
the API's cancel never wait behind a model call. Then the **budgets** (§7.7): more than
:data:`MAX_MODEL_CALLS` model calls or :data:`MAX_TOKENS` tokens fail the run
(``budget_exceeded``) and discard its suggestions.

**Retries** (§7.7): the model nodes have LangGraph's ``RetryPolicy`` (3 attempts) for transient
errors (an answer still invalid after its repair, a network failure). A quota error is not
retried in the graph: the run waits (``waiting_quota``, ``retry_at``) and its task is queued again
with the provider's delay; the next invocation continues from the last checkpoint. The Celery
soft time limit continues the run once in a new task, then fails it (``timeout``).

The run's status lives in ``agent_runs`` and is moved by :func:`run` and :func:`resume`, the
bodies of the two Celery tasks (:mod:`app.modules.agents.tasks`), around the graph. Each takes the
run's advisory lock on its checkpointer connection (another task holds it: :class:`Busy`), and
each is idempotent.
"""

from __future__ import annotations

import operator
import re
import threading
import time
import uuid
from collections import Counter
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Annotated, Any, Final, Literal, TypedDict

import psycopg
import structlog
from celery.exceptions import SoftTimeLimitExceeded
from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import Command, RetryPolicy, Send, interrupt
from sqlalchemy.exc import OperationalError, SQLAlchemyError
from sqlalchemy.orm import Session

from app.modules.agents import checkpointer, evidence, repository
from app.modules.agents.models import AgentRun, AgentStep
from app.modules.agents.schemas_v2 import (
    AGENT_RUN_EVENT,
    FINISHED_RUN_STATUSES,
    AgentErrorCode,
    AgentRunEvent,
    AgentRunStatus,
    StepStatus,
    SuggestionStatus,
)
from app.modules.ai.schemas import ChunkInput, JobBrief, OutreachCandidate, PlannedQuery
from app.modules.ai.service import (
    AIConfigurationError,
    AIError,
    AIQuotaExceeded,
    Usage,
    get_ai_service,
    metered,
)
from app.modules.hiring import service as hiring
from app.modules.ingestion import service as ingestion
from app.modules.talent import service as talent
from app.modules.talent.schemas import StoredProfileChunk
from app.platform.celery_app import MAX_RETRY_COUNTDOWN
from app.platform.config import settings
from app.platform.events import publish_campaign_event

logger = structlog.get_logger()

S = AgentRunStatus
Outcome = Literal[
    "waiting", "completed", "cancelled", "failed", "busy", "queued", "nothing", "quota", "continue"
]

UNDERSTAND: Final = "understand"
PLAN: Final = "plan_search"
RETRIEVE: Final = "retrieve"
EVALUATE: Final = "evaluate"
CHECK: Final = "check_each"
SELECT: Final = "select"
DRAFT: Final = "draft"
WAIT: Final = "wait"
APPLY: Final = "apply"
FINISHED: Final = frozenset(s.value for s in FINISHED_RUN_STATUSES)

# The search (§7.3).
MAX_ROUNDS: Final = 3
SEARCH_K: Final = 30
SHORTLIST = 15  # candidates checked; the owner's script may lower it
RRF_K: Final = 60
RETRIEVED_CHUNKS: Final = 7  # per candidate, plus their skills chunk: at most 8 given to the model
ENOUGH_CANDIDATES: Final = 5
ENOUGH_COVERAGE: Final = 0.5
MAX_SUGGESTIONS: Final = 10
SKIP_MEMORY: Final = timedelta(days=90)
# Execution (§7.7).
CHECK_CONCURRENCY = 4  # LangGraph's max_concurrency; the tests' single connection sets 1
MODEL_ATTEMPTS: Final = 3
RETRY_INTERVAL = 1.0  # seconds before the second attempt, then doubled (tests set 0)
MAX_MODEL_CALLS = 40
MAX_TOKENS = 150_000
QUOTA_FALLBACK_DELAY: Final = 60

SAFE_FAILURE = "The run stopped because of an internal error. Try again later."
SAFE_MESSAGES: Final = {
    AgentErrorCode.internal: SAFE_FAILURE,
    AgentErrorCode.provider: "The AI provider could not answer. Try again later.",
    AgentErrorCode.budget_exceeded: (
        "The run used more model calls or tokens than a run may, so it was stopped and what it "
        "found was discarded."
    ),
    AgentErrorCode.timeout: "The run took too long and was stopped. Try again later.",
}


class RunCancelled(Exception):  # noqa: N818 (a signal, not an error)
    """The run was cancelled, or deleted with its campaign: stop at the node boundary."""


class Busy(Exception):  # noqa: N818
    """Another task holds the run's lock: try again in a moment."""


class BudgetExceeded(Exception):  # noqa: N818
    """The run used more model calls or tokens than :data:`MAX_MODEL_CALLS` / :data:`MAX_TOKENS`."""


# ── The run's context ─────────────────────────────────────────
SessionFactory = Callable[[], Session]


@dataclass(frozen=True)
class RunContext:
    agency_id: uuid.UUID
    run_id: uuid.UUID
    session: SessionFactory
    """A new session bound to the agency (the task's ``tenant_session``)."""

    @property
    def thread_id(self) -> str:
        return checkpointer.thread_id(self.agency_id, self.run_id)

    def config(self) -> Any:
        return {"configurable": {"thread_id": self.thread_id}, "max_concurrency": CHECK_CONCURRENCY}


class RediscoveryState(TypedDict, total=False):
    """Control flow and ids only (module docstring). The numbers are stored in the clear, the
    lists encrypted (E8-01's finding): neither holds a name, a quote or any profile text."""

    round: int
    enough: bool
    feedback: list[str]  # requirement ids of weakly covered must-haves
    planned: int  # new queries of the latest round
    hits: list[list[list[Any]]]  # per query, best first: [person_id, [chunk_id, ...]]
    shortlist: list[dict[str, Any]]  # {person_id, chunk_ids, rrf, coverage}
    assessments: Annotated[list[dict[str, Any]], operator.add]  # fan-in of check_each
    decided_through: int


class CheckTask(TypedDict):
    """What one ``check_each`` branch gets (its ``Send``)."""

    person_id: str
    label: str
    chunk_ids: list[str]
    rrf: float
    of: int


@dataclass(frozen=True)
class RunView:
    """What a node reads of its run, taken when its step begins."""

    campaign_id: uuid.UUID
    brief: JobBrief | None
    queries: list[dict[str, Any]]
    outreach_template: str | None


def publish(run: AgentRun, of: int = 0) -> None:
    """The run's ``agent_run_update`` on its campaign's stream: counts only."""
    event = AgentRunEvent(
        run_id=run.id,
        status=AgentRunStatus(run.status),
        step=run.step,
        round=run.rounds,
        checked=run.candidates_checked,
        of=of,
        suggestions=run.suggestion_count,
    )
    try:
        publish_campaign_event(
            AGENT_RUN_EVENT,
            event.model_dump(mode="json"),
            agency_id=run.agency_id,
            campaign_id=run.campaign_id,
        )
    except Exception as exc:  # a missed progress event: the page catches up on its next fetch
        logger.warning("agent_event_not_published", run_id=str(run.id), error=type(exc).__name__)


def _now() -> datetime:
    return datetime.now(UTC)


def now() -> datetime:
    """The clock the run's deadlines are read against (UTC)."""
    return _now()


# ── Usage and cost ────────────────────────────────────────────
def _cost(usage: Usage) -> Decimal:
    price = settings.AI_PRICES_USD_PER_MTOKEN.get(usage.model)
    if price is None:
        logger.warning("ai_price_unknown", model=usage.model)
        return Decimal(0)
    tokens_in = usage.input_tokens + usage.embedding_tokens
    dollars = (tokens_in * price[0] + usage.output_tokens * price[1]) / 1_000_000
    return Decimal(str(round(dollars, 6)))


@dataclass
class _Spent:
    """What one step's calls used (from its meter)."""

    records: list[Usage] = field(default_factory=list)

    @property
    def generations(self) -> list[Usage]:
        return [u for u in self.records if not u.embedding_tokens]

    def step_columns(self) -> dict[str, Any]:
        generations = self.generations
        models = sorted({u.model for u in generations}) or sorted({u.model for u in self.records})
        versions = sorted({u.prompt_version for u in generations if u.prompt_version})
        return {
            "model": ", ".join(models) or None,
            "prompt_version": ", ".join(versions) or None,
            "input_tokens": sum(u.input_tokens for u in generations),
            "output_tokens": sum(u.output_tokens for u in generations),
            "cost_usd": sum((_cost(u) for u in self.records), Decimal(0)),
        }

    def add_to(self, run: AgentRun) -> None:
        """Add to the run's totals (§8.2): tokens, calls, cost, models and prompt versions."""
        generations = self.generations
        run.input_tokens += sum(u.input_tokens for u in generations)
        run.output_tokens += sum(u.output_tokens for u in generations)
        run.embedding_tokens += sum(u.embedding_tokens for u in self.records)
        run.model_calls += sum(u.calls for u in generations)
        run.cost_usd = Decimal(run.cost_usd) + sum((_cost(u) for u in self.records), Decimal(0))
        if self.records:
            models = dict(run.models or {})
            for usage in self.records:
                models[usage.model] = models.get(usage.model, 0) + usage.calls
            run.models = models
        versions = {u.prompt_version for u in generations if u.prompt_version}
        if versions:
            known = dict(run.prompt_versions or {})
            known.update({v.split("/")[0]: v for v in versions})
            run.prompt_versions = known


def _over_budget(run: AgentRun) -> bool:
    return run.model_calls > MAX_MODEL_CALLS or run.input_tokens + run.output_tokens > MAX_TOKENS


# ── Steps ─────────────────────────────────────────────────────
Save = Callable[[Session, AgentRun], None]


@dataclass
class Work:
    """A step in progress: what its node read of the run, and what it will write."""

    run: RunView
    attempt: int
    detail: dict[str, Any] = field(default_factory=dict)
    save: Save | None = None
    status: StepStatus = StepStatus.ok


class _Attempts:
    """The attempt of each node (each candidate's, for ``check_each``) in this invocation: the
    step rows' ``attempt``. Back to 1 after a success: a node that runs again in a later round is
    a new execution, not a retry."""

    def __init__(self) -> None:
        self._counts: Counter[str] = Counter()
        self._lock = threading.Lock()

    def next(self, key: str) -> int:
        with self._lock:
            self._counts[key] += 1
            return self._counts[key]

    def done(self, key: str) -> None:
        with self._lock:
            self._counts.pop(key, None)


def _retryable(exc: BaseException) -> bool:
    """Worth another attempt of the node (LangGraph's ``RetryPolicy``): an answer still invalid
    after its repair, a provider or network failure, a dropped database connection. Not: our
    signals, a quota or configuration error, the time limit, or a programming error (a bad
    query or a violated constraint is one too)."""
    if isinstance(exc, (RunCancelled, BudgetExceeded, Busy, SoftTimeLimitExceeded)):
        return False
    if isinstance(exc, AIError):
        return not isinstance(exc, (AIQuotaExceeded, AIConfigurationError))
    if isinstance(exc, SQLAlchemyError):
        return isinstance(exc, OperationalError)
    return not isinstance(exc, (TypeError, KeyError, AttributeError, AssertionError, NameError))


def _begin(ctx: RunContext, node: str, of: int) -> RunView:
    with ctx.session() as db:
        run = repository.get_run_sync(db, ctx.run_id, for_update=True)
        if run is None or run.cancel_requested_at is not None or run.status in FINISHED:
            raise RunCancelled
        if _over_budget(run):
            raise BudgetExceeded  # another branch went over: spend nothing more
        run.step = node
        view = RunView(
            campaign_id=run.campaign_id,
            brief=JobBrief.model_validate(run.brief) if run.brief else None,
            queries=list(run.queries or []),
            outreach_template=run.outreach_template,
        )
        db.commit()
        publish(run, of)
        return view


def _write_step(
    db: Session,
    ctx: RunContext,
    node: str,
    attempt: int,
    status: StepStatus,
    started: datetime,
    clock: float,
    spent: _Spent,
    detail: dict[str, Any],
) -> None:
    db.add(
        AgentStep(
            agency_id=ctx.agency_id,
            run_id=ctx.run_id,
            seq=repository.next_step_seq(db, ctx.run_id),
            node=node,
            attempt=attempt,
            status=status.value,
            started_at=started,
            duration_ms=int((time.monotonic() - clock) * 1000),
            detail={**detail, **_embedding_detail(spent)},
            **spent.step_columns(),
        )
    )


def _embedding_detail(spent: _Spent) -> dict[str, Any]:
    tokens = sum(u.embedding_tokens for u in spent.records)
    return {"embedding_tokens": tokens} if tokens else {}


@contextmanager
def _step(
    ctx: RunContext, node: str, attempts: _Attempts, key: str | None = None, *, of: int = 0
) -> Iterator[Work]:
    """One node attempt (see the module docstring): begin, work outside any lock, then save.
    ``key`` counts the attempts (default: the node)."""
    started, clock = _now(), time.monotonic()
    key = key or node
    attempt = attempts.next(key)
    work = Work(run=_begin(ctx, node, of), attempt=attempt)
    spent = _Spent()
    try:
        with metered() as meter:
            try:
                yield work
            finally:
                spent.records = list(meter.records)
    except RunCancelled:
        raise
    except Exception as exc:
        retry = isinstance(exc, AIQuotaExceeded) or (_retryable(exc) and attempt < MODEL_ATTEMPTS)
        _record_failure(
            ctx,
            node,
            attempt,
            StepStatus.retry if retry else StepStatus.error,
            started,
            clock,
            spent,
            {"error": type(exc).__name__},
        )
        raise
    with ctx.session() as db:
        run = repository.get_run_sync(db, ctx.run_id, for_update=True)
        if run is None or run.cancel_requested_at is not None or run.status in FINISHED:
            db.rollback()
            _record_failure(ctx, node, attempt, StepStatus.cancelled, started, clock, spent, {})
            raise RunCancelled
        run.step = node
        if work.save is not None:
            work.save(db, run)
        _write_step(db, ctx, node, attempt, work.status, started, clock, spent, work.detail)
        spent.add_to(run)
        over = _over_budget(run)
        db.commit()
        publish(run, of)
    attempts.done(key)
    logger.info(
        "agent_step",
        run_id=str(ctx.run_id),
        node=node,
        attempt=attempt,
        status=work.status.value,
        duration_ms=int((time.monotonic() - clock) * 1000),
        calls=len(spent.records),
    )
    if over:
        raise BudgetExceeded


def _record_failure(
    ctx: RunContext,
    node: str,
    attempt: int,
    status: StepStatus,
    started: datetime,
    clock: float,
    spent: _Spent,
    detail: dict[str, Any],
) -> None:
    """A step that did not finish (its node's writes discarded): its row, its usage in the
    run's totals (the calls were made and are paid for), and the run's step names the node."""
    with ctx.session() as db:
        run = repository.get_run_sync(db, ctx.run_id, for_update=True)
        if run is not None:
            run.step = node
            spent.add_to(run)
        _write_step(db, ctx, node, attempt, status, started, clock, spent, detail)
        db.commit()
    logger.warning(
        "agent_step",
        run_id=str(ctx.run_id),
        node=node,
        attempt=attempt,
        status=status.value,
        error=detail.get("error"),
    )


# ── Search helpers (pure) ─────────────────────────────────────
_WORD = re.compile(r"[\w+#]+(?:\.[\w+#]+)*")
_STOPWORDS: Final = frozenset(
    [
        "a",
        "an",
        "and",
        "or",
        "of",
        "in",
        "on",
        "at",
        "for",
        "to",
        "with",
        "the",
        "experience",
        "years",
        "year",
        "knowledge",
        "strong",
        "good",
        "solid",
        "proven",
        "using",
        "use",
        "working",
        "work",
    ]
)


def _words(text: str) -> set[str]:
    return {w for w in _WORD.findall(text.lower()) if w not in _STOPWORDS}


def requirement_words(text: str, kind: str) -> list[frozenset[str]]:
    """A requirement's words in each form the index may hold them (``talent.normalise_terms``):
    as prose writes them and, for a skill, as skill lists do ("Go" is ``Go`` in a sentence,
    ``golang`` in a skills chunk's terms)."""
    forms = [frozenset(_words(talent.normalise_terms(text)))]
    if kind == "skill":
        forms.append(frozenset(_words(talent.normalise_terms(text, skill=True))))
    return [f for f in dict.fromkeys(forms) if f]


def coverage(brief: JobBrief, chunks: Sequence[StoredProfileChunk]) -> tuple[float, set[str]]:
    """The share of ``brief``'s searchable must-haves found in ``chunks`` (at least half of a
    requirement's words, in one of its forms, in one chunk's text or terms), and their ids."""
    must = [r for r in brief.must_haves if r.searchable]
    if not must:
        return 1.0, set()
    texts = [_words(f"{c.search_text} {c.terms}") for c in chunks]
    covered = set()
    for requirement in must:
        forms = requirement_words(requirement.text, requirement.kind)
        if any(len(f & words) * 2 >= len(f) for f in forms for words in texts):
            covered.add(requirement.id)
    return len(covered) / len(must), covered


def fuse(hits: Sequence[Sequence[Sequence[Any]]], limit: int | None = None) -> list[dict[str, Any]]:
    """Reciprocal Rank Fusion across the queries' result lists (§7.3): a Person's score is the
    sum of ``1 / (60 + rank)`` over the lists they appear in; their chunks are their matches,
    best list position first. The ``limit`` best People (default :data:`SHORTLIST`), best first."""
    limit = SHORTLIST if limit is None else limit
    scores: dict[str, float] = {}
    chunks: dict[str, list[tuple[int, int, str]]] = {}
    for q, results in enumerate(hits):
        for rank, (person_id, chunk_ids) in enumerate(results, start=1):
            scores[person_id] = scores.get(person_id, 0.0) + 1.0 / (RRF_K + rank)
            chunks.setdefault(person_id, []).extend((rank, q, chunk_id) for chunk_id in chunk_ids)
    best = sorted(scores, key=lambda p: (-scores[p], p))[:limit]
    shortlist = []
    for person_id in best:
        ordered = list(dict.fromkeys(c for _, _, c in sorted(chunks[person_id])))
        shortlist.append(
            {
                "person_id": person_id,
                "chunk_ids": ordered[:RETRIEVED_CHUNKS],
                "rrf": scores[person_id],
                "coverage": 0.0,
            }
        )
    return shortlist


def _chosen_chunks(
    stored: Sequence[StoredProfileChunk], chunk_ids: Sequence[str]
) -> list[StoredProfileChunk]:
    """The chunks given to the model for one candidate: their retrieved ones, best first, then
    their (first) skills chunk if not among them."""
    by_id = {str(c.id): c for c in stored}
    chosen = [by_id[i] for i in chunk_ids if i in by_id][:RETRIEVED_CHUNKS]
    skills = next((c for c in stored if c.section == "skills"), None)
    if skills is not None and skills not in chosen:
        chosen.append(skills)
    return chosen


def _quota_delay(exc: AIQuotaExceeded) -> float:
    if exc.retry_after is not None and exc.retry_after > 0:
        return min(exc.retry_after, MAX_RETRY_COUNTDOWN)
    return QUOTA_FALLBACK_DELAY


# ── The graph ─────────────────────────────────────────────────
def graph(saver: PostgresSaver, ctx: RunContext) -> CompiledStateGraph[Any, Any, Any, Any]:
    """The run's graph on ``saver``, its nodes bound to ``ctx``."""
    attempts = _Attempts()

    def understand(state: RediscoveryState) -> RediscoveryState:
        with _step(ctx, UNDERSTAND, attempts) as work:
            with ctx.session() as db:
                campaign = hiring.get_campaign_source(db, work.run.campaign_id)
                stored = hiring.current_brief(db, work.run.campaign_id)
            if campaign is None:
                raise RunCancelled  # deleted with its campaign
            # The campaign's current brief (E7-02), the one its candidates are judged on; read
            # here only when it has none yet, or only the fallback built from its skills.
            if stored is not None and not stored.fallback:
                brief, brief_id, version = stored.brief, stored.id, stored.version
            else:
                brief = get_ai_service().brief_job(
                    campaign.role, campaign.description, campaign.required_skills
                )
                brief_id, version = None, None
            work.detail = {
                "must_haves": len(brief.must_haves),
                "nice_to_haves": len(brief.nice_to_haves),
                "ignored": len(brief.ignored),
                "brief_version": version,
            }

            def save(db: Session, run: AgentRun) -> None:
                run.brief = brief.model_dump(mode="json")
                run.brief_id = brief_id

            work.save = save
        return {"round": 0, "enough": False, "feedback": [], "hits": [], "shortlist": []}

    def plan_search(state: RediscoveryState) -> RediscoveryState:
        number = state.get("round", 0) + 1
        with _step(ctx, PLAN, attempts) as work:
            brief = work.run.brief
            assert brief is not None
            tried = [q["text"] for r in work.run.queries for q in r["queries"]]
            planned = get_ai_service().plan_queries(
                brief, feedback=state.get("feedback", []), tried=tried
            )
            must = [r for r in brief.must_haves if r.searchable]
            plain = PlannedQuery(
                text=" ".join(r.text for r in must) or brief.role, covers=[r.id for r in must]
            )
            seen = {t.casefold() for t in tried} | {q.text.casefold() for q in planned}
            queries = [*planned, *([plain] if plain.text.casefold() not in seen else [])]
            work.detail = {"round": number, "queries": len(queries)}

            def save(db: Session, run: AgentRun) -> None:
                if not queries:
                    return  # nothing new to search: the search ends (after_plan)
                entry = {"round": number, "queries": [q.model_dump(mode="json") for q in queries]}
                # Replacing the round's entry: a node run again after a crash adds it once.
                earlier = [e for e in run.queries or [] if e["round"] != number]
                run.queries = [*earlier, entry]
                run.rounds = number

            work.save = save
        return {"round": number, "planned": len(queries)}

    def retrieve(state: RediscoveryState) -> RediscoveryState:
        with _step(ctx, RETRIEVE, attempts) as work:
            texts = [
                q["text"] for q in (work.run.queries[-1]["queries"] if work.run.queries else [])
            ]
            ai = get_ai_service()
            new_hits: list[list[list[Any]]] = []
            with ctx.session() as db:
                exclude = hiring.campaign_person_ids(db, work.run.campaign_id)
                exclude |= repository.recently_skipped(
                    db, work.run.campaign_id, _now() - SKIP_MEMORY
                )
                for text in texts:
                    embedding = ai.embed_query(text)
                    found = talent.search_sync(
                        db,
                        text,
                        embedding.values,
                        model=embedding.model,
                        k=SEARCH_K,
                        exclude=sorted(exclude),
                    )
                    new_hits.append(
                        [[str(h.person_id), [str(m.chunk_id) for m in h.matches]] for h in found]
                    )
            hits = [*state.get("hits", []), *new_hits]
            shortlist = fuse(hits)
            people = {p for results in hits for p, _ in results}
            work.detail = {
                "queries": len(texts),
                "people": len(people),
                "shortlist": len(shortlist),
                "excluded": len(exclude),
            }
        return {"hits": hits, "shortlist": shortlist}

    def evaluate(state: RediscoveryState) -> RediscoveryState:
        shortlist = state.get("shortlist", [])
        with _step(ctx, EVALUATE, attempts) as work:
            brief = work.run.brief
            assert brief is not None
            with ctx.session() as db:
                stored = talent.profile_chunks(db, [uuid.UUID(c["person_id"]) for c in shortlist])
            covered_by: Counter[str] = Counter()
            scored = []
            for candidate in shortlist:
                chunks = [
                    c
                    for c in stored.get(uuid.UUID(candidate["person_id"]), [])
                    if str(c.id) in candidate["chunk_ids"]
                ]
                share, covered = coverage(brief, chunks)
                covered_by.update(covered)
                scored.append({**candidate, "coverage": share})
            enough = sum(c["coverage"] >= ENOUGH_COVERAGE for c in scored) >= ENOUGH_CANDIDATES
            weak = [
                r.id
                for r in brief.must_haves
                if r.searchable and covered_by[r.id] < ENOUGH_CANDIDATES
            ]
            work.detail = {
                "round": state.get("round", 0),
                "candidates": len(scored),
                "enough": enough,
                "weak": len(weak),
            }
        return {"shortlist": scored, "enough": enough, "feedback": [] if enough else weak}

    def after_evaluate(state: RediscoveryState) -> Any:
        shortlist = state.get("shortlist", [])
        more = state.get("planned", 0) > 0  # a round that found no new query ends the search
        if not state.get("enough") and more and state.get("round", 0) < MAX_ROUNDS:
            return PLAN
        if not shortlist:
            return SELECT
        return [
            Send(
                CHECK,
                CheckTask(
                    person_id=c["person_id"],
                    label=f"C{n}",
                    chunk_ids=c["chunk_ids"],
                    rrf=c["rrf"],
                    of=len(shortlist),
                ),
            )
            for n, c in enumerate(shortlist, start=1)
        ]

    def after_plan(state: RediscoveryState) -> Any:
        """A round with a new query searches; one without ends the search on what it has."""
        return RETRIEVE if state.get("planned", 0) else after_evaluate(state)

    def check_each(task: CheckTask) -> RediscoveryState:
        person_id = uuid.UUID(task["person_id"])
        key = f"{CHECK}:{person_id}"
        result: dict[str, Any] = {
            "person_id": task["person_id"],
            "rrf": task["rrf"],
            "failed": True,
            "met": False,
            "must": 0.0,
            "nice": 0.0,
        }
        with _step(ctx, CHECK, attempts, key, of=task["of"]) as work:
            brief = work.run.brief
            assert brief is not None
            with ctx.session() as db:
                stored = talent.profile_chunks(db, [person_id]).get(person_id, [])
            chosen = _chosen_chunks(stored, task["chunk_ids"])
            checked: evidence.Checked | None = None
            try:
                if chosen:
                    assessment = get_ai_service().assess_candidate(
                        brief,
                        task["label"],
                        [ChunkInput(id=str(c.id), section=c.section, text=c.text) for c in chosen],
                    )
                    checked = evidence.verify(brief, assessment, {str(c.id): c for c in chosen})
            except Exception as exc:
                if not _retryable(exc) or work.attempt < MODEL_ATTEMPTS:
                    raise  # the run's signals, quota, configuration; or another attempt
                # The last attempt failed too: the candidate is dropped, not the run.
                work.status = StepStatus.error
                work.detail = {"error": type(exc).__name__}
            if checked is not None:
                verified = checked
                work.detail = {
                    "chunks": len(chosen),
                    "quotes": verified.quotes,
                    "valid": verified.quotes - verified.dropped,
                    "dropped": verified.dropped,
                }
                result.update(
                    failed=False,
                    met=verified.has_verified_met,
                    must=verified.must_have_score,
                    nice=verified.nice_score,
                )

            def save(db: Session, run: AgentRun) -> None:
                run.candidates_checked += 1
                if checked is not None:
                    repository.upsert_suggestion(
                        db,
                        ctx.run_id,
                        person_id,
                        verdicts=checked.stored_verdicts(),
                        met_count=checked.met_count,
                        must_have_count=checked.must_have_count,
                        must_have_score=checked.must_have_score,
                        rrf=task["rrf"],
                        dropped_quotes=checked.dropped,
                    )

            work.save = save
        return {"assessments": [result]}

    def select(state: RediscoveryState) -> RediscoveryState:
        assessments = state.get("assessments", [])
        with _step(ctx, SELECT, attempts) as work:
            usable = [a for a in assessments if not a["failed"] and a["met"]]
            ranked = sorted(
                usable, key=lambda a: (-a["must"], -a["nice"], -a["rrf"], a["person_id"])
            )
            kept = [uuid.UUID(a["person_id"]) for a in ranked[:MAX_SUGGESTIONS]]
            work.detail = {
                "assessed": len(assessments),
                "kept": len(kept),
                "failed": sum(a["failed"] for a in assessments),
            }

            def save(db: Session, run: AgentRun) -> None:
                repository.delete_pending_suggestions(db, ctx.run_id, except_people=kept)
                ranks = {p: n for n, p in enumerate(kept, start=1)}
                for suggestion in repository.pending_suggestions(db, ctx.run_id):
                    suggestion.rank = ranks[suggestion.person_id]
                run.suggestion_count = len(kept)

            work.save = save
        return {}

    def after_select(state: RediscoveryState) -> str:
        with ctx.session() as db:
            return DRAFT if repository.pending_count(db, ctx.run_id) else END

    def draft(state: RediscoveryState) -> RediscoveryState:
        with _step(ctx, DRAFT, attempts) as work:
            brief = work.run.brief
            assert brief is not None
            with ctx.session() as db:
                suggestions = [
                    (s.id, f"C{s.rank}", [e["quote"] for v in s.verdicts for e in v["evidence"]])
                    for s in repository.pending_suggestions(db, ctx.run_id)
                ]
            drafted = get_ai_service().draft_outreach(
                brief,
                [
                    OutreachCandidate(label=label, evidence=list(dict.fromkeys(quotes))[:3])
                    for _, label, quotes in suggestions
                ],
            )
            lines = {line.label: line.line for line in drafted.lines}
            work.detail = {
                "suggestions": len(suggestions),
                "lines": len(lines),
                "template": work.run.outreach_template is None,
            }

            def save(db: Session, run: AgentRun) -> None:
                if run.outreach_template is None:
                    run.outreach_template = drafted.template
                by_id = {s.id: s for s in repository.pending_suggestions(db, ctx.run_id)}
                for suggestion_id, label, _ in suggestions:
                    if suggestion_id in by_id:
                        by_id[suggestion_id].outreach_line = lines.get(label)

            work.save = save
        return {"decided_through": 0}

    def wait(state: RediscoveryState) -> RediscoveryState:
        with _step(ctx, WAIT, attempts) as work:
            with ctx.session() as db:
                pending = repository.pending_count(db, ctx.run_id)
            work.detail = {"pending": pending}
        if pending:
            # Resumed by resume(): the value carries nothing; apply reads the decisions.
            interrupt({"pending": pending})
        return {}

    def apply(state: RediscoveryState) -> RediscoveryState:
        through = state.get("decided_through", 0)
        with _step(ctx, APPLY, attempts) as work:
            with ctx.session() as db:
                decisions = repository.decisions_after(db, ctx.run_id, through)
            # Each suggestion once, in the order of its latest decision; its status says what
            # that decision was (approved, then skipped before this ran: a skip).
            latest = {d.suggestion_id: d for d in decisions}
            outcomes: Counter[str] = Counter()
            for suggestion_id, decision in sorted(latest.items(), key=lambda item: item[1].seq):
                try:
                    outcome = _apply_one(
                        ctx, work.run.campaign_id, suggestion_id, decision.decided_by_user_id
                    )
                except SourceGone:
                    outcome = _settle_suggestion(ctx, suggestion_id, SuggestionStatus.failed)
                except Exception as exc:
                    if not _retryable(exc) or work.attempt < MODEL_ATTEMPTS:
                        raise  # the run's signals or a programming error; or another attempt
                    # The last attempt failed too: this person is not added, the others are.
                    logger.error(
                        "agent_apply_failed",
                        run_id=str(ctx.run_id),
                        suggestion_id=str(suggestion_id),
                        error=type(exc).__name__,
                    )
                    outcome = _settle_suggestion(ctx, suggestion_id, SuggestionStatus.failed)
                outcomes[outcome] += 1
            work.detail = {"decisions": len(decisions), **outcomes}
            if decisions:
                through = decisions[-1].seq
        return {"decided_through": through}

    def after_apply(state: RediscoveryState) -> str:
        with ctx.session() as db:
            return WAIT if repository.pending_count(db, ctx.run_id) else END

    retry = RetryPolicy(
        max_attempts=MODEL_ATTEMPTS,
        initial_interval=RETRY_INTERVAL,
        jitter=False,
        retry_on=_retryable,
    )
    builder = StateGraph(RediscoveryState)
    builder.add_node(UNDERSTAND, understand, retry_policy=retry)
    builder.add_node(PLAN, plan_search, retry_policy=retry)
    builder.add_node(RETRIEVE, retrieve, retry_policy=retry)
    builder.add_node(EVALUATE, evaluate)
    builder.add_node(CHECK, check_each, retry_policy=retry)  # type: ignore[arg-type]
    builder.add_node(SELECT, select)
    builder.add_node(DRAFT, draft, retry_policy=retry)
    builder.add_node(WAIT, wait)
    builder.add_node(APPLY, apply, retry_policy=retry)
    builder.add_edge(START, UNDERSTAND)
    builder.add_edge(UNDERSTAND, PLAN)
    builder.add_conditional_edges(PLAN, after_plan, [RETRIEVE, CHECK, SELECT])
    builder.add_edge(RETRIEVE, EVALUATE)
    builder.add_conditional_edges(EVALUATE, after_evaluate, [PLAN, CHECK, SELECT])
    builder.add_edge(CHECK, SELECT)
    builder.add_conditional_edges(SELECT, after_select, [DRAFT, END])
    builder.add_edge(DRAFT, WAIT)
    builder.add_edge(WAIT, APPLY)
    builder.add_conditional_edges(APPLY, after_apply, [WAIT, END])
    return builder.compile(checkpointer=saver)


# ── Applying an approval (spec §7.6) ──────────────────────────
COPY_NAMESPACE_NAME: Final = "talent-pool-copy"
"""``uuid5(suggestion_id, …)``: the copied resume's id, the same on every attempt."""


class SourceGone(Exception):
    """The approved person has no resume left to copy (every campaign of theirs deleted), or its
    PDF is not stored: the suggestion fails, the rest are applied."""


def copied_resume_id(suggestion_id: uuid.UUID) -> uuid.UUID:
    return uuid.uuid5(suggestion_id, COPY_NAMESPACE_NAME)


def _apply_one(
    ctx: RunContext, campaign_id: uuid.UUID, suggestion_id: uuid.UUID, approver: uuid.UUID
) -> str:
    """Apply one decided suggestion; returns what became of it (a ``SuggestionStatus`` value).
    Plain code, no model, and safe to repeat after a crash between any two steps:

    1. already in the campaign (uploaded meanwhile) → ``already_in_campaign``, nothing written;
    2. the source resume's PDF copied to the copy's key (a repeat overwrites the same object);
    3. one transaction, under the suggestion's row lock: the resume copy, the ``sourced``
       application (both no-ops when they exist) and the suggestion ``applied``;
    4. after the commit, the copy's scoring queued, unless it has already started. A suggestion
       found ``applied`` comes back here: a crash after 3 still queues its scoring."""
    copy_id = copied_resume_id(suggestion_id)
    with ctx.session() as db:
        run = repository.get_run_sync(db, ctx.run_id)
        suggestion = repository.get_suggestion_sync(db, suggestion_id)
        if run is None or suggestion is None or run.cancel_requested_at is not None:
            raise RunCancelled  # cancelled, or deleted with its campaign
        if suggestion.status == SuggestionStatus.applied.value:
            ingestion.queue_copied_resume_scoring(db, copy_id)
            return SuggestionStatus.applied.value
        if suggestion.status != SuggestionStatus.approved.value:
            return suggestion.status  # skipped, or settled by an earlier attempt
        person_id = suggestion.person_id
        already_in = person_id in hiring.campaign_person_ids(db, campaign_id)
        source = None if already_in else ingestion.sourcing_resume(db, person_id)
        object_key = ingestion.copied_resume_key(db, campaign_id, copy_id)
    if already_in:
        return _settle_suggestion(ctx, suggestion_id, SuggestionStatus.already_in_campaign)
    if source is None:
        raise SourceGone

    try:
        ingestion.copy_resume_file(source, object_key)
    except LookupError as exc:
        raise SourceGone from exc

    with ctx.session() as db:
        suggestion = repository.get_suggestion_sync(db, suggestion_id, for_update=True)
        if suggestion is None:
            raise RunCancelled
        if suggestion.status != SuggestionStatus.approved.value:  # decided again meanwhile
            decided = suggestion.status
            db.rollback()
            ingestion.discard_copied_file(object_key)
            return decided
        try:
            ingestion.copy_resume_to_campaign(
                db,
                source=source,
                resume_id=copy_id,
                campaign_id=campaign_id,
                object_key=object_key,
                copied_by_user_id=approver,
            )
        except LookupError as exc:  # the source was deleted since step 1
            raise SourceGone from exc
        application_id = hiring.create_sourced_application(
            db,
            campaign_id=campaign_id,
            person_id=person_id,
            resume_id=copy_id,
            resume_uploaded_at=source.uploaded_at,
            run_id=ctx.run_id,
            actor_user_id=approver,
        )
        if application_id is not None:
            suggestion.status = SuggestionStatus.applied.value
            suggestion.application_id = application_id
            suggestion.applied_at = _now()
            run = repository.get_run_sync(db, ctx.run_id)
            db.commit()
            if run is not None:
                publish(run)
        else:  # uploaded since step 1: UNIQUE(campaign, person) held; the copy is rolled back
            db.rollback()
    if application_id is None:
        ingestion.discard_copied_file(object_key)
        return _settle_suggestion(ctx, suggestion_id, SuggestionStatus.already_in_campaign)

    with ctx.session() as db:
        ingestion.queue_copied_resume_scoring(db, copy_id)
    logger.info(
        "agent_suggestion_applied", run_id=str(ctx.run_id), suggestion_id=str(suggestion_id)
    )
    return SuggestionStatus.applied.value


def _settle_suggestion(ctx: RunContext, suggestion_id: uuid.UUID, status: SuggestionStatus) -> str:
    """Set an approved suggestion's final ``status`` (``already_in_campaign`` or ``failed``);
    one decided again meanwhile keeps its new decision. Returns the status it ends in."""
    with ctx.session() as db:
        suggestion = repository.get_suggestion_sync(db, suggestion_id, for_update=True)
        if suggestion is None:
            raise RunCancelled
        if suggestion.status == SuggestionStatus.approved.value:
            suggestion.status = status.value
            db.commit()
        return suggestion.status


# ── Run and resume ────────────────────────────────────────────
@contextmanager
def _locked(ctx: RunContext) -> Iterator[PostgresSaver]:
    """The run's checkpointer with its advisory lock held for the block (released when the
    connection closes). :class:`Busy` when another task holds it."""
    with checkpointer.open_for(ctx.agency_id) as saver:
        conn = saver.conn
        assert isinstance(conn, psycopg.Connection)  # open_for's own connection, never a pool
        row = conn.execute(
            "SELECT pg_try_advisory_lock(hashtextextended(%s, 0)) AS locked", (ctx.thread_id,)
        ).fetchone()
        if not row or not row["locked"]:
            raise Busy
        yield saver


def _move(ctx: RunContext, **values: Any) -> AgentRun:
    """Move the executing run on (its columns set to ``values``) and publish it, checked and
    changed under its row lock: a run cancelled, deleted or ended meanwhile (the API cancels a
    run waiting for decisions in its own transaction) raises :class:`RunCancelled` instead, so
    a worker never writes over the API's change."""
    with ctx.session() as db:
        run = repository.get_run_sync(db, ctx.run_id, for_update=True)
        if run is None or run.cancel_requested_at is not None or run.status in FINISHED:
            raise RunCancelled
        for name, value in values.items():
            setattr(run, name, value)
        db.commit()
        publish(run)
        return run


def seconds_until_retry(ctx: RunContext) -> int:
    """How long a run waiting for quota waits before its task runs again (at least 1 s)."""
    with ctx.session() as db:
        run = repository.get_run_sync(db, ctx.run_id)
        if run is None or run.retry_at is None:
            return 1
        return max(1, int((run.retry_at - _now()).total_seconds()) + 1)


def run(ctx: RunContext, *, continuation: int = 0) -> Outcome:
    """The run task's body: claim the queued run (at most ``AGENT_MAX_RUNNING_PER_AGENCY`` of
    the agency's runs execute at once; ``"queued"`` when it must wait), then run the graph until
    it waits for decisions or ends. ``"quota"``: it waits for the provider (``retry_at``);
    ``"continue"``: the time limit stopped it, the task continues it once (``continuation``)."""
    with ctx.session() as db:
        repository.lock_agency_runs_sync(db)
        current = repository.get_run_sync(db, ctx.run_id, for_update=True)
        if current is None or current.status in FINISHED:
            return "nothing"
        if current.status not in (S.queued.value, S.running.value, S.waiting_quota.value):
            return "nothing"  # waiting for decisions, or applying them: resume's business
        if current.status == S.queued.value and (
            repository.running_count(db, [S.running.value]) >= settings.AGENT_MAX_RUNNING_PER_AGENCY
        ):
            return "queued"
        current.status = S.running.value
        current.started_at = current.started_at or _now()
        current.retry_at = None
        db.commit()
        publish(current)

    try:
        with _locked(ctx) as saver:
            compiled = graph(saver, ctx)
            config = ctx.config()
            snapshot = compiled.get_state(config)
            if not snapshot.interrupts:
                # A new thread starts from its input; a started one continues from its checkpoint.
                compiled.invoke({} if not snapshot.values else None, config, durability="sync")
            return _settle(ctx, saver, compiled)
    except RunCancelled:
        return _cancelled(ctx)
    except Busy:
        raise
    except AIQuotaExceeded as exc:
        return _waiting_quota(ctx, exc)
    except BudgetExceeded as exc:
        return _failed(ctx, exc, AgentErrorCode.budget_exceeded, discard=True)
    except SoftTimeLimitExceeded as exc:
        if continuation == 0:
            logger.warning("agent_run_continues", run_id=str(ctx.run_id))
            return "continue"
        return _failed(ctx, exc, AgentErrorCode.timeout)
    except Exception as exc:
        return _failed(ctx, exc, _error_code(exc))


def resume(ctx: RunContext) -> Outcome:
    """The resume task's body: apply the decisions made since the last time, then wait again or
    end. A thread a crash stopped in ``apply`` (a worker lost mid-way: no interrupt, a node
    still to run) continues from its last checkpoint, so approvals in flight are applied, never
    dropped. A run that is not waiting for decisions or applying them is left as it is."""
    try:
        with _locked(ctx) as saver:
            with ctx.session() as db:
                current = repository.get_run_sync(db, ctx.run_id)
                if current is None or current.status not in (
                    S.awaiting_approval.value,
                    S.applying.value,
                ):
                    return "nothing"
            compiled = graph(saver, ctx)
            config = ctx.config()
            snapshot = compiled.get_state(config)
            if snapshot.interrupts:
                _move(ctx, status=S.applying.value)
                compiled.invoke(Command(resume=True), config, durability="sync")
            elif snapshot.next:
                logger.warning("agent_run_continues_after_crash", run_id=str(ctx.run_id))
                _move(ctx, status=S.applying.value)
                compiled.invoke(None, config, durability="sync")
            return _settle(ctx, saver, compiled)
    except RunCancelled:
        return _cancelled(ctx)
    except Busy:
        raise
    except Exception as exc:
        return _failed(ctx, exc, _error_code(exc))


def expire(ctx: RunContext) -> bool:
    """End a run that has waited for decisions past its ``expires_at`` (spec §7.7, 14 days by
    default): status ``expired``, undecided suggestions cancelled, its checkpoints deleted, as a
    cancel does. Taken under the run's advisory lock, so never during a resume. Left for the next
    sweep (``False``) while a resume task holds the run or has approvals to apply: those are
    applied first. Applied suggestions stay applied."""
    try:
        with _locked(ctx) as saver:
            with ctx.session() as db:
                run = repository.get_run_sync(db, ctx.run_id, for_update=True)
                if (
                    run is None
                    or run.status != S.awaiting_approval.value
                    or run.expires_at is None
                    or run.expires_at > _now()
                    or repository.approved_count(db, ctx.run_id)
                ):
                    return False
                repository.cancel_undecided_sync(db, ctx.run_id)
                run.status = S.expired.value
                run.step = None
                run.finished_at = _now()
                run.expires_at = None
                db.commit()
                publish(run)
            saver.delete_thread(ctx.thread_id)
    except Busy:
        return False
    logger.info("agent_run_expired", run_id=str(ctx.run_id))
    return True


def _error_code(exc: Exception) -> AgentErrorCode:
    """A model or provider failure is ``provider``; anything else ``internal``."""
    return AgentErrorCode.provider if isinstance(exc, AIError) else AgentErrorCode.internal


def _settle(
    ctx: RunContext, saver: PostgresSaver, compiled: CompiledStateGraph[Any, Any, Any, Any]
) -> Outcome:
    """After the graph stopped: waiting for decisions, or finished (its thread deleted)."""
    if compiled.get_state(ctx.config()).interrupts:
        expires = _now() + timedelta(days=settings.AGENT_APPROVAL_DAYS)
        _move(ctx, status=S.awaiting_approval.value, step=WAIT, expires_at=expires)
        return "waiting"
    _move(ctx, status=S.completed.value, step=None, expires_at=None, finished_at=_now())
    saver.delete_thread(ctx.thread_id)
    logger.info("agent_run_completed", run_id=str(ctx.run_id))
    return "completed"


def _waiting_quota(ctx: RunContext, exc: AIQuotaExceeded) -> Outcome:
    """The provider's quota is used up: the run waits (``waiting_quota``) until ``retry_at``;
    the task is queued again for then and continues from the last checkpoint."""
    delay = _quota_delay(exc)
    try:
        _move(ctx, status=S.waiting_quota.value, retry_at=_now() + timedelta(seconds=delay))
    except RunCancelled:
        return _cancelled(ctx)
    logger.warning("agent_run_waiting_quota", run_id=str(ctx.run_id), delay=delay)
    return "quota"


def _cancelled(ctx: RunContext) -> Outcome:
    """Stop the run as cancelled: undecided suggestions cancelled, its thread deleted."""
    with ctx.session() as db:
        current = repository.get_run_sync(db, ctx.run_id, for_update=True)
        if current is not None and current.status not in FINISHED:
            repository.cancel_undecided_sync(db, ctx.run_id)
            current.status = S.cancelled.value
            current.finished_at = _now()
            current.expires_at = None
            db.commit()
            publish(current)
    with checkpointer.open_for(ctx.agency_id) as saver:
        saver.delete_thread(ctx.thread_id)
    logger.info("agent_run_cancelled", run_id=str(ctx.run_id))
    return "cancelled"


def _failed(
    ctx: RunContext,
    exc: BaseException,
    code: AgentErrorCode = AgentErrorCode.internal,
    *,
    discard: bool = False,
) -> Outcome:
    """Stop the run as failed, with a safe message for ``code`` (the thread is kept). With
    ``discard``, its pending suggestions are deleted (a budget exceeded: what it found is not
    trusted). A run that ended meanwhile (cancelled) stays as it is."""
    logger.error(
        "agent_run_failed", run_id=str(ctx.run_id), error=type(exc).__name__, code=code.value
    )
    with ctx.session() as db:
        current = repository.get_run_sync(db, ctx.run_id, for_update=True)
        if current is None or current.status in FINISHED:
            return "failed"
        if discard:
            repository.delete_pending_suggestions(db, ctx.run_id)
            current.suggestion_count = 0
        current.status = S.failed.value
        current.error_code = code.value
        current.error_detail = SAFE_MESSAGES[code]
        current.finished_at = _now()
        current.expires_at = None
        db.commit()
        publish(current)
    return "failed"
