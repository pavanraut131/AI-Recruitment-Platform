"""The rediscovery graph's nodes and the failures of a run (spec EPIC-06-08 §7.2–7.7; E8-04).

The whole graph runs through the run task on ``tests.agents.runs``'s pool, with the fake AI
(its rules, or a script for a call: invalid answers, quota errors, a cancel or the time limit
arriving during a model call). What is checked: what each node writes (the brief, the queries
per round, the verified suggestions, their ranks and outreach lines), who is never suggested,
the steps and the run's totals and cost, the progress events, and the retries, quota waits,
budgets, the time-limit continuation and the cancellation of §7.7.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from celery.exceptions import SoftTimeLimitExceeded
from sqlalchemy.orm import Session

from app.modules.agents import rediscovery, tasks
from app.modules.agents.models import AgentDecision, AgentSuggestion
from app.modules.ai.agent_calls import ModelCall
from app.modules.ai.service import AIError, AIQuotaExceeded
from app.platform.celery_app import MAX_RETRY_COUNTDOWN
from app.platform.config import settings
from tests.agents.runs import (
    AGENCY,
    Threads,
    apply_to,
    checkpoints,
    make_run,
    reload,
    start,
    statuses,
    step_rows,
    steps,
    suggestions,
)
from tests.fakes import CeleryRecorder

AI = Callable[..., Any]


# ── What the nodes write ──────────────────────────────────────
def test_a_run_writes_its_brief_queries_and_verified_suggestions(
    agent_db: Session, run_threads: Threads, ai: AI, campaign: uuid.UUID, pool: dict[str, uuid.UUID]
) -> None:
    run = make_run(agent_db, run_threads, campaign)
    assert start(run) == "waiting"

    done = reload(agent_db, run)
    assert done.brief is not None
    assert [r["text"] for r in done.brief["must_haves"]] == ["Go", "PostgreSQL"]
    assert [r["text"] for r in done.brief["nice_to_haves"]] == ["Kubernetes"]
    # Round 1: the planner's pair; round 2: one query per weak must-have; round 3: nothing new.
    assert [[q["text"] for q in r["queries"]] for r in done.queries] == [
        ["Go PostgreSQL"],
        ["Go Backend Engineer", "PostgreSQL Backend Engineer"],
    ]
    assert (done.rounds, done.candidates_checked, done.suggestion_count) == (2, 3, 2)

    ana, bo = suggestions(agent_db, run)
    assert (ana.person_id, ana.rank, bo.person_id, bo.rank) == (pool["ana"], 1, pool["bo"], 2)
    # Both meet the must-haves; Ana's Kubernetes (a nice-to-have) ranks her first.
    assert (ana.met_count, ana.must_have_count, ana.must_have_score) == (2, 2, 1.0)
    assert ana.rrf is not None and ana.rrf > 0 and ana.dropped_quotes == 0
    for suggestion in (ana, bo):
        for verdict in suggestion.verdicts:
            for quote in verdict["evidence"]:
                assert quote["quote"] in _chunk_text(agent_db, quote["chunk_id"])
    assert [v["verdict"] for v in bo.verdicts] == ["met", "met", "missing"]
    assert done.outreach_template is not None
    assert "{first_name}" in done.outreach_template and "{recruiter_name}" in done.outreach_template
    assert ana.outreach_line and bo.outreach_line


def _chunk_text(db: Session, chunk_id: str) -> str:
    from app.modules.talent.models import ProfileChunk

    chunk = db.get(ProfileChunk, uuid.UUID(chunk_id))
    assert chunk is not None
    return chunk.text


def _store_brief(db: Session, campaign: uuid.UUID, *, model: str = "fake") -> uuid.UUID:
    """The campaign's brief (E7-02) as the fake reads it, without its nice-to-haves: a run
    that used it has none."""
    from app.modules.ai.fake import FakeAIService
    from app.modules.hiring import service as hiring

    source = hiring.get_campaign_source(db, campaign)
    assert source is not None
    brief = FakeAIService().brief_job(source.role, source.description, source.required_skills)
    stored = hiring.add_brief(
        db,
        campaign,
        brief.model_copy(update={"nice_to_haves": []}),
        source_hash=source.source_hash,
        model=model,
    )
    db.commit()
    return stored.id


def test_a_run_uses_the_campaigns_current_brief_and_records_it(
    agent_db: Session, run_threads: Threads, ai: AI, campaign: uuid.UUID, pool: dict[str, uuid.UUID]
) -> None:
    brief_id = _store_brief(agent_db, campaign)
    service = ai()
    run = make_run(agent_db, run_threads, campaign)

    assert start(run) == "waiting"

    done = reload(agent_db, run)
    assert done.brief_id == brief_id and done.brief is not None
    assert done.brief["nice_to_haves"] == []
    assert not [c for c in service.calls if c.name == "brief_job"]


def test_a_run_reads_its_own_brief_when_the_campaign_has_only_the_fallback(
    agent_db: Session, run_threads: Threads, ai: AI, campaign: uuid.UUID, pool: dict[str, uuid.UUID]
) -> None:
    _store_brief(agent_db, campaign, model="fallback")
    service = ai()
    run = make_run(agent_db, run_threads, campaign)

    assert start(run) == "waiting"

    done = reload(agent_db, run)
    assert done.brief_id is None and done.brief is not None
    assert [r["text"] for r in done.brief["nice_to_haves"]] == ["Kubernetes"]
    assert [c.name for c in service.calls].count("brief_job") == 1


def test_an_outreach_template_the_recruiter_gave_is_kept(
    agent_db: Session, run_threads: Threads, ai: AI, campaign: uuid.UUID, pool: dict[str, uuid.UUID]
) -> None:
    mine = "Hello {first_name}, a role for you. {recruiter_name}"
    run = make_run(agent_db, run_threads, campaign, outreach_template=mine)
    assert start(run) == "waiting"
    assert reload(agent_db, run).outreach_template == mine
    assert all(s.outreach_line for s in suggestions(agent_db, run))


def test_people_in_the_campaign_or_skipped_for_it_lately_are_not_suggested(
    agent_db: Session, run_threads: Threads, ai: AI, campaign: uuid.UUID, pool: dict[str, uuid.UUID]
) -> None:
    apply_to(agent_db, campaign, pool["ana"])
    earlier = make_run(agent_db, run_threads, campaign, status="completed")
    _skipped(agent_db, earlier.id, pool["bo"], days_ago=10)

    run = make_run(agent_db, run_threads, campaign)
    assert start(run) == "completed"  # Cy is left, and has neither must-have
    assert statuses(agent_db, run) == {}
    retrieve = next(s for s in step_rows(agent_db, run) if s.node == "retrieve")
    assert retrieve.detail["excluded"] == 2


def test_a_skip_older_than_90_days_is_forgotten(
    agent_db: Session, run_threads: Threads, ai: AI, campaign: uuid.UUID, pool: dict[str, uuid.UUID]
) -> None:
    earlier = make_run(agent_db, run_threads, campaign, status="completed")
    _skipped(agent_db, earlier.id, pool["bo"], days_ago=91)

    run = make_run(agent_db, run_threads, campaign)
    assert start(run) == "waiting"
    assert pool["bo"] in statuses(agent_db, run)


def _skipped(db: Session, run_id: uuid.UUID, person_id: uuid.UUID, days_ago: int) -> None:
    suggestion = AgentSuggestion(
        id=uuid.uuid4(), agency_id=AGENCY, run_id=run_id, person_id=person_id, rank=1,
        status="skipped", verdicts=[],
    )  # fmt: skip
    db.add(suggestion)
    db.flush()
    db.add(
        AgentDecision(
            agency_id=AGENCY, run_id=run_id, suggestion_id=suggestion.id, decision="skip",
            decided_by_user_id=uuid.uuid4(),
            decided_at=datetime.now(UTC) - timedelta(days=days_ago),
        )
    )  # fmt: skip
    db.commit()


def test_invented_evidence_is_dropped_and_its_candidate_not_suggested(
    agent_db: Session, run_threads: Threads, ai: AI, campaign: uuid.UUID, pool: dict[str, uuid.UUID]
) -> None:
    """The model claims every candidate meets every must-have, quoting text no chunk has: every
    quote is dropped, every verdict unverified, nobody suggested."""

    def invented(call: ModelCall) -> dict[str, Any]:
        return {
            "verdicts": [
                {"requirement_id": r["id"], "verdict": "met",
                 "evidence": [{"chunk": "k1", "quote": f"Ten years of {r['text']} at Google"}]}
                for r in call.inputs["requirements"]
            ]
        }  # fmt: skip

    ai(assess_candidate=invented)
    run = make_run(agent_db, run_threads, campaign)
    assert start(run) == "completed"
    assert statuses(agent_db, run) == {}
    checks = [s for s in step_rows(agent_db, run) if s.node == "check_each"]
    assert [s.detail["dropped"] for s in checks] == [3, 3, 3]
    assert [s.detail["valid"] for s in checks] == [0, 0, 0]


# ── Steps, totals, cost, events ───────────────────────────────
def test_each_node_attempt_is_a_step_with_its_usage_and_the_run_adds_them_up(
    agent_db: Session,
    run_threads: Threads,
    ai: AI,
    campaign: uuid.UUID,
    pool: dict[str, uuid.UUID],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setitem(settings.AI_PRICES_USD_PER_MTOKEN, "fake", (1.0, 2.0))
    monkeypatch.setitem(settings.AI_PRICES_USD_PER_MTOKEN, "fake-hash", (0.5, 0.0))
    run = make_run(agent_db, run_threads, campaign)
    assert start(run) == "waiting"

    done = reload(agent_db, run)
    rows = step_rows(agent_db, run)
    models = [s for s in rows if s.prompt_version]
    assert {s.node: s.prompt_version for s in models} == {
        "understand": "brief_job/1", "plan_search": "plan_queries/1",
        "check_each": "assess_candidate/1", "draft": "draft_outreach/1",
    }  # fmt: skip
    assert all(s.model == "fake" and s.input_tokens > 0 and s.output_tokens > 0 for s in models)
    assert all(s.duration_ms is not None and s.attempt == 1 for s in rows)
    # 1 brief, 3 plans, 3 assessments, 1 draft; embeddings are not model calls.
    assert done.model_calls == 8
    assert done.models == {"fake": 8, "fake-hash": 3}
    assert done.prompt_versions == {
        "brief_job": "brief_job/1", "plan_queries": "plan_queries/1",
        "assess_candidate": "assess_candidate/1", "draft_outreach": "draft_outreach/1",
    }  # fmt: skip
    assert done.input_tokens == sum(s.input_tokens for s in rows)
    assert done.output_tokens == sum(s.output_tokens for s in rows)
    embedded = sum(s.detail.get("embedding_tokens", 0) for s in rows)
    assert done.embedding_tokens == embedded > 0
    expected = (done.input_tokens * 1.0 + done.output_tokens * 2.0 + embedded * 0.5) / 1e6
    assert float(done.cost_usd) == pytest.approx(expected, abs=1e-5)
    assert sum((s.cost_usd for s in rows), Decimal(0)) == pytest.approx(done.cost_usd, abs=1e-5)


def test_each_node_publishes_progress_with_counts_only(
    agent_db: Session,
    run_threads: Threads,
    ai: AI,
    campaign: uuid.UUID,
    pool: dict[str, uuid.UUID],
    run_events: Callable[[], list[dict[str, Any]]],
) -> None:
    run = make_run(agent_db, run_threads, campaign)
    assert start(run) == "waiting"

    events = run_events()
    assert {e["step"] for e in events} >= {
        "understand", "plan_search", "retrieve", "evaluate", "check_each", "select", "draft",
        "wait",
    }  # fmt: skip
    checking = [e for e in events if e["step"] == "check_each"]
    assert {e["of"] for e in checking} == {3}
    assert max(e["checked"] for e in checking) == 3
    assert events[-1]["status"] == "awaiting_approval" and events[-1]["suggestions"] == 2
    assert max(e["round"] for e in events) == 2


# ── Retries ───────────────────────────────────────────────────
def test_a_node_whose_answer_stays_invalid_is_tried_again(
    agent_db: Session, run_threads: Threads, ai: AI, campaign: uuid.UUID, pool: dict[str, uuid.UUID]
) -> None:
    ai(brief_job=["not json", "still not json"])  # the first attempt and its repair
    run = make_run(agent_db, run_threads, campaign)
    assert start(run) == "waiting"
    understand = [(s.attempt, s.status) for s in step_rows(agent_db, run) if s.node == "understand"]
    assert understand == [(1, "retry"), (2, "ok")]
    # The failed attempt's calls are counted: 2 more than a clean run's 8.
    assert reload(agent_db, run).model_calls == 10


def test_a_node_that_fails_three_times_fails_the_run(
    agent_db: Session, run_threads: Threads, ai: AI, campaign: uuid.UUID
) -> None:
    ai(plan_queries=[AIError("the provider timed out")] * 3)
    run = make_run(agent_db, run_threads, campaign)
    assert start(run) == "failed"

    failed = reload(agent_db, run)
    assert (failed.error_code, failed.step) == ("provider", "plan_search")
    assert failed.error_detail == rediscovery.SAFE_MESSAGES[rediscovery.AgentErrorCode.provider]
    assert steps(agent_db, run) == [
        ("understand", "ok"), ("plan_search", "retry"), ("plan_search", "retry"),
        ("plan_search", "error"),
    ]  # fmt: skip


def test_a_candidate_whose_answer_stays_invalid_is_dropped_not_the_run(
    agent_db: Session, run_threads: Threads, ai: AI, campaign: uuid.UUID, pool: dict[str, uuid.UUID]
) -> None:
    def broken_for_c1(call: ModelCall) -> str | None:
        return "not json" if "C1" in call.prompt else None

    ai(assess_candidate=broken_for_c1)
    run = make_run(agent_db, run_threads, campaign)
    assert start(run) == "waiting"

    checks = [(s.attempt, s.status) for s in step_rows(agent_db, run) if s.node == "check_each"]
    assert sorted(checks) == [(1, "ok"), (1, "ok"), (1, "retry"), (2, "retry"), (3, "error")]
    done = reload(agent_db, run)
    assert done.candidates_checked == 3 and done.suggestion_count == 1  # C1 was Ana or Bo


# ── Quota ─────────────────────────────────────────────────────
def test_a_used_up_quota_waits_and_the_run_continues_where_it_stopped(
    agent_db: Session,
    run_threads: Threads,
    ai: AI,
    campaign: uuid.UUID,
    pool: dict[str, uuid.UUID],
    celery_calls: CeleryRecorder,
) -> None:
    ai(plan_queries=[AIQuotaExceeded("quota", retry_after=30)])
    run = make_run(agent_db, run_threads, campaign)
    assert start(run) == "quota"

    waiting = reload(agent_db, run)
    assert (waiting.status, waiting.step) == ("waiting_quota", "plan_search")
    assert waiting.retry_at is not None
    assert 25 <= (waiting.retry_at - datetime.now(UTC)).total_seconds() <= 31
    (again,) = celery_calls.for_task(tasks.RUN_TASK)
    assert 25 <= again.options["countdown"] <= 31
    assert again.kwargs == {"agency_id": str(AGENCY)}
    assert steps(agent_db, run) == [("understand", "ok"), ("plan_search", "retry")]

    assert start(run) == "waiting"  # the task again, at retry_at
    resumed = reload(agent_db, run)
    assert resumed.status == "awaiting_approval" and resumed.retry_at is None
    nodes = [node for node, _ in steps(agent_db, run)]
    assert nodes.count("understand") == 1  # continued from the checkpoint, not from the start


def test_a_long_quota_wait_is_capped(
    agent_db: Session,
    run_threads: Threads,
    ai: AI,
    campaign: uuid.UUID,
    celery_calls: CeleryRecorder,
) -> None:
    ai(brief_job=[AIQuotaExceeded("daily quota", retry_after=86_400)])
    run = make_run(agent_db, run_threads, campaign)
    assert start(run) == "quota"
    (again,) = celery_calls.for_task(tasks.RUN_TASK)
    assert again.options["countdown"] <= MAX_RETRY_COUNTDOWN + 1


# ── Budgets ───────────────────────────────────────────────────
def test_a_run_over_its_model_call_budget_fails_and_discards_its_suggestions(
    agent_db: Session,
    run_threads: Threads,
    ai: AI,
    campaign: uuid.UUID,
    pool: dict[str, uuid.UUID],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(rediscovery, "MAX_MODEL_CALLS", 5)  # brief + 3 plans + 1 assessment
    run = make_run(agent_db, run_threads, campaign)
    assert start(run) == "failed"

    failed = reload(agent_db, run)
    assert (failed.error_code, failed.step) == ("budget_exceeded", "check_each")
    assert failed.model_calls == 6 and failed.suggestion_count == 0
    assert statuses(agent_db, run) == {}  # what it found is not kept
    assert checkpoints(run) > 0  # a failed run's thread is kept


def test_a_run_over_its_token_budget_fails(
    agent_db: Session,
    run_threads: Threads,
    ai: AI,
    campaign: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(rediscovery, "MAX_TOKENS", 100)
    run = make_run(agent_db, run_threads, campaign)
    assert start(run) == "failed"
    failed = reload(agent_db, run)
    assert (failed.error_code, failed.step) == ("budget_exceeded", "understand")
    assert (
        failed.error_detail == rediscovery.SAFE_MESSAGES[rediscovery.AgentErrorCode.budget_exceeded]
    )


# ── The time limit ────────────────────────────────────────────
def test_the_time_limit_continues_the_run_once_in_a_new_task(
    agent_db: Session,
    run_threads: Threads,
    ai: AI,
    campaign: uuid.UUID,
    pool: dict[str, uuid.UUID],
    celery_calls: CeleryRecorder,
) -> None:
    ai(draft_outreach=[SoftTimeLimitExceeded()])
    run = make_run(agent_db, run_threads, campaign)
    assert start(run) == "continue"

    assert reload(agent_db, run).status == "running"
    (again,) = celery_calls.for_task(tasks.RUN_TASK)
    assert again.kwargs == {"agency_id": str(AGENCY), "continuation": 1}
    assert again.options["countdown"] == 0

    assert start(run, continuation=1) == "waiting"
    nodes = [node for node, _ in steps(agent_db, run)]
    assert nodes.count("understand") == 1 and nodes.count("draft") == 2


def test_the_time_limit_a_second_time_fails_the_run(
    agent_db: Session,
    run_threads: Threads,
    ai: AI,
    campaign: uuid.UUID,
    pool: dict[str, uuid.UUID],
    celery_calls: CeleryRecorder,
) -> None:
    ai(draft_outreach=[SoftTimeLimitExceeded()])
    run = make_run(agent_db, run_threads, campaign)
    assert start(run, continuation=1) == "failed"
    failed = reload(agent_db, run)
    assert (failed.status, failed.error_code) == ("failed", "timeout")
    assert celery_calls.for_task(tasks.RUN_TASK) == []


# ── Cancellation during a model call ──────────────────────────
def test_a_cancel_during_a_model_call_discards_its_work_and_stops_the_run(
    agent_db: Session, run_threads: Threads, ai: AI, campaign: uuid.UUID, pool: dict[str, uuid.UUID]
) -> None:
    """The API cancels while the first assessment is with the model (no lock is held then): the
    step's work is discarded when it ends, and the run stops there."""
    run = make_run(agent_db, run_threads, campaign)

    def cancel_meanwhile(call: ModelCall) -> None:
        row = reload(agent_db, run)
        row.cancel_requested_at = row.cancel_requested_at or datetime.now(UTC)
        agent_db.commit()
        return None  # then the rules answer

    ai(assess_candidate=cancel_meanwhile)
    assert start(run) == "cancelled"

    cancelled = reload(agent_db, run)
    assert cancelled.status == "cancelled" and cancelled.candidates_checked == 0
    assert statuses(agent_db, run) == {}
    assert steps(agent_db, run)[-1] == ("check_each", "cancelled")
    assert cancelled.model_calls == 5  # the cancelled call is still counted: it was paid for
    assert checkpoints(run) == 0
