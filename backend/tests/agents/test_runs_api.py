"""The agent-run endpoints (spec EPIC-06-08 §7.7, §9; E8-02).

Starting a run (the flag, one active run per campaign, the daily cap, ``Idempotency-Key``), a
campaign's runs, a run's detail, decisions (who decided what, re-deciding, the 409 and 422
cases), cancelling (at once when not executing, at the next node when executing), the campaign's
scope, ``agent_decisions`` append-only, and deleting a campaign with its runs and checkpoints.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import func, select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.agents import checkpointer
from app.modules.agents.models import AgentDecision, AgentRun, AgentStep, AgentSuggestion
from app.modules.identity.schemas import Feature, Role
from app.platform.config import settings
from tests.default_agency import DEFAULT_AGENCY_ID
from tests.factories import make_campaign, make_candidate
from tests.fakes import CeleryRecorder
from tests.principals import STAND_IN_USER_ID, acting_as, signed_in_principal

V2 = "/api/v2"
ON = frozenset({Feature.semantic_search, Feature.talent_rediscovery})


@pytest.fixture
def rediscovery_on(app: FastAPI, client: AsyncClient) -> Iterator[None]:
    """Requests act as an owner of an agency with ``talent_rediscovery`` on."""
    with acting_as(app, signed_in_principal(features=ON)):
        yield


async def _run(db: AsyncSession, campaign_id: uuid.UUID, status: str, **values: Any) -> AgentRun:
    run_id = uuid.uuid4()
    run = AgentRun(
        id=run_id,
        agency_id=DEFAULT_AGENCY_ID,
        campaign_id=campaign_id,
        kind="rediscovery",
        status=status,
        thread_id=checkpointer.thread_id(DEFAULT_AGENCY_ID, run_id),
        started_by_user_id=STAND_IN_USER_ID,
        **values,
    )
    db.add(run)
    await db.flush()
    return run


async def _suggestion(
    db: AsyncSession, run: AgentRun, person_id: uuid.UUID, rank: int, status: str = "pending"
) -> AgentSuggestion:
    suggestion = AgentSuggestion(
        agency_id=DEFAULT_AGENCY_ID,
        run_id=run.id,
        person_id=person_id,
        rank=rank,
        status=status,
        verdicts=[
            {
                "requirement_id": "m1",
                "requirement": "Go",
                "must_have": True,
                "verdict": "met",
                "evidence": [
                    {
                        "chunk_id": str(uuid.uuid4()),
                        "quote": "Built payment services in Go",
                        "label": "Experience · Finch Pay",
                        "verbatim": True,
                    }
                ],
            }
        ],
        met_count=1,
        must_have_count=1,
        outreach_line="Your Go work at Finch Pay fits.",
    )
    db.add(suggestion)
    await db.flush()
    return suggestion


async def _checkpoint(db: AsyncSession, run: AgentRun) -> None:
    """A checkpoint row of the run's thread (as the saver would write, under RLS)."""
    await db.execute(
        text(
            "INSERT INTO checkpoints (thread_id, checkpoint_id, checkpoint) "
            "VALUES (:thread, '1', '{}')"
        ),
        {"thread": run.thread_id},
    )


async def _count(db: AsyncSession, sql: str, **params: Any) -> int:
    return int(await db.scalar(text(sql), params) or 0)


# ── Starting a run ────────────────────────────────────────────
async def test_starting_needs_the_agencys_flag(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    campaign = await make_campaign(db_session)
    resp = await client.post(f"{V2}/campaigns/{campaign.id}/agent-runs")
    assert resp.status_code == 404


@pytest.mark.usefixtures("rediscovery_on")
async def test_start_queues_a_run(
    client: AsyncClient, db_session: AsyncSession, celery_calls: CeleryRecorder
) -> None:
    campaign = await make_campaign(db_session)
    resp = await client.post(
        f"{V2}/campaigns/{campaign.id}/agent-runs", json={"outreach_template": " Hello {name} "}
    )
    assert resp.status_code == 202, resp.text
    body = resp.json()
    assert (body["status"], body["kind"], body["campaign_id"]) == (
        "queued",
        "rediscovery",
        str(campaign.id),
    )
    assert body["started_by_user_id"] == str(STAND_IN_USER_ID)
    run = await db_session.get(AgentRun, uuid.UUID(body["id"]))
    assert run is not None
    assert run.thread_id == f"{DEFAULT_AGENCY_ID}:{run.id}"
    assert run.outreach_template == "Hello {name}"
    (call,) = celery_calls.for_task("agents.run_rediscovery")
    assert call.args == (body["id"],) and call.kwargs == {"agency_id": str(DEFAULT_AGENCY_ID)}


@pytest.mark.usefixtures("rediscovery_on")
async def test_one_active_run_per_campaign(client: AsyncClient, db_session: AsyncSession) -> None:
    campaign = await make_campaign(db_session)
    await _run(db_session, campaign.id, "completed")
    active = await _run(db_session, campaign.id, "awaiting_approval")
    resp = await client.post(f"{V2}/campaigns/{campaign.id}/agent-runs")
    assert resp.status_code == 409
    assert str(active.id) in resp.json()["detail"]

    # Another campaign is free.
    other = await make_campaign(db_session, title="Other")
    assert (await client.post(f"{V2}/campaigns/{other.id}/agent-runs")).status_code == 202


@pytest.mark.usefixtures("rediscovery_on")
async def test_an_idempotency_key_returns_the_run_it_started(
    client: AsyncClient, db_session: AsyncSession, celery_calls: CeleryRecorder
) -> None:
    campaign = await make_campaign(db_session)
    url = f"{V2}/campaigns/{campaign.id}/agent-runs"
    headers = {"Idempotency-Key": "double-click-1"}
    first = await client.post(url, headers=headers)
    second = await client.post(url, headers=headers)
    assert first.status_code == second.status_code == 202
    assert first.json()["id"] == second.json()["id"]
    assert len(celery_calls.for_task("agents.run_rediscovery")) == 1

    other = await make_campaign(db_session, title="Other")
    reused = await client.post(f"{V2}/campaigns/{other.id}/agent-runs", headers=headers)
    assert reused.status_code == 409


@pytest.mark.usefixtures("rediscovery_on")
async def test_the_daily_cap(
    client: AsyncClient, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "AGENT_RUNS_PER_AGENCY_PER_DAY", 2)
    campaign = await make_campaign(db_session)
    await _run(db_session, campaign.id, "completed")
    await _run(db_session, campaign.id, "cancelled")
    resp = await client.post(f"{V2}/campaigns/{campaign.id}/agent-runs")
    assert resp.status_code == 429
    assert "2 agent runs today" in resp.json()["detail"]


@pytest.mark.usefixtures("rediscovery_on")
async def test_the_kill_switch_refuses_new_runs_only(
    client: AsyncClient, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "AGENTS_ENABLED", False)
    campaign = await make_campaign(db_session)
    waiting = await _run(db_session, (await make_campaign(db_session, title="B")).id, "running")
    resp = await client.post(f"{V2}/campaigns/{campaign.id}/agent-runs")
    assert resp.status_code == 503
    assert resp.json()["detail"].startswith("Agent runs are switched off")
    # What exists carries on: it can be read and stopped.
    assert (await client.get(f"{V2}/agent-runs/{waiting.id}")).status_code == 200
    assert (await client.post(f"{V2}/agent-runs/{waiting.id}/cancel")).status_code == 202


@pytest.mark.usefixtures("rediscovery_on")
async def test_an_unknown_campaign_is_not_found(client: AsyncClient) -> None:
    resp = await client.post(f"{V2}/campaigns/{uuid.uuid4()}/agent-runs")
    assert resp.status_code == 404


async def test_a_campaign_outside_the_scope_is_not_found(
    app: FastAPI, client: AsyncClient, db_session: AsyncSession
) -> None:
    campaign = await make_campaign(db_session)
    run = await _run(db_session, campaign.id, "awaiting_approval")
    elsewhere = signed_in_principal(
        role=Role.recruiter, features=ON, client_ids=frozenset({uuid.uuid4()})
    )
    with acting_as(app, elsewhere):
        assert (await client.post(f"{V2}/campaigns/{campaign.id}/agent-runs")).status_code == 404
        assert (await client.get(f"{V2}/campaigns/{campaign.id}/agent-runs")).status_code == 404
        assert (await client.get(f"{V2}/agent-runs/{run.id}")).status_code == 404
        assert (await client.post(f"{V2}/agent-runs/{run.id}/cancel")).status_code == 404


async def test_a_viewer_may_read_but_not_start(
    app: FastAPI, client: AsyncClient, db_session: AsyncSession
) -> None:
    campaign = await make_campaign(db_session)
    with acting_as(app, signed_in_principal(role=Role.viewer, features=ON)):
        resp = await client.post(f"{V2}/campaigns/{campaign.id}/agent-runs")
        assert resp.status_code == 403
        assert resp.json()["detail"] == (
            "You don't have permission to find candidates in the talent pool"
        )
        assert (await client.get(f"{V2}/campaigns/{campaign.id}/agent-runs")).status_code == 200


# ── Reading ───────────────────────────────────────────────────
async def test_a_campaigns_runs_newest_first(client: AsyncClient, db_session: AsyncSession) -> None:
    campaign = await make_campaign(db_session)
    old = await _run(
        db_session, campaign.id, "completed", created_at=datetime(2026, 12, 1, tzinfo=UTC)
    )
    new = await _run(
        db_session, campaign.id, "queued", created_at=datetime(2026, 12, 2, tzinfo=UTC)
    )
    await _run(db_session, (await make_campaign(db_session, title="Other")).id, "queued")

    resp = await client.get(f"{V2}/campaigns/{campaign.id}/agent-runs")
    assert resp.status_code == 200
    assert [r["id"] for r in resp.json()] == [str(new.id), str(old.id)]
    limited = await client.get(f"{V2}/campaigns/{campaign.id}/agent-runs", params={"limit": 1})
    assert [r["id"] for r in limited.json()] == [str(new.id)]


async def test_a_runs_detail(client: AsyncClient, db_session: AsyncSession) -> None:
    application = await make_candidate(db_session, name="Ana Example")
    run = await _run(db_session, application.campaign_id, "awaiting_approval", brief={"role": "Go"})
    assert application.person_id is not None
    ana = await _suggestion(db_session, run, application.person_id, 1, "approved")
    gone = await _suggestion(db_session, run, uuid.uuid4(), 2)  # a Person erased since
    db_session.add(
        AgentDecision(
            agency_id=DEFAULT_AGENCY_ID,
            run_id=run.id,
            suggestion_id=ana.id,
            decision="approve",
            evidence_opened=True,
            decided_by_user_id=STAND_IN_USER_ID,
        )
    )
    db_session.add(
        AgentStep(
            agency_id=DEFAULT_AGENCY_ID,
            run_id=run.id,
            seq=1,
            node="find",
            status="ok",
            started_at=datetime.now(UTC),
            duration_ms=12,
        )
    )
    await db_session.flush()

    resp = await client.get(f"{V2}/agent-runs/{run.id}")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["brief"] == {"role": "Go"}
    first, second = body["suggestions"]
    assert first["person"] == {
        "id": str(application.person_id),
        "name": "Ana Example",
        "latest_role": first["person"]["latest_role"],
        "identity_hidden": False,
    }
    assert first["verdicts"][0]["evidence"][0]["quote"] == "Built payment services in Go"
    assert (second["id"], second["person"]) == (str(gone.id), None)
    (decision,) = body["decisions"]
    assert (decision["suggestion_id"], decision["decision"], decision["evidence_opened"]) == (
        str(ana.id),
        "approve",
        True,
    )
    assert decision["decided_by_user_id"] == str(STAND_IN_USER_ID)
    assert [(s["node"], s["status"], s["duration_ms"]) for s in body["steps"]] == [
        ("find", "ok", 12)
    ]


async def test_an_unknown_run_is_not_found(client: AsyncClient) -> None:
    assert (await client.get(f"{V2}/agent-runs/{uuid.uuid4()}")).status_code == 404


# ── Decisions ─────────────────────────────────────────────────
async def test_decisions_are_recorded_and_queued(
    client: AsyncClient, db_session: AsyncSession, celery_calls: CeleryRecorder
) -> None:
    campaign = await make_campaign(db_session)
    run = await _run(db_session, campaign.id, "awaiting_approval")
    ana = await _suggestion(db_session, run, uuid.uuid4(), 1)
    bo = await _suggestion(db_session, run, uuid.uuid4(), 2)

    resp = await client.post(
        f"{V2}/agent-runs/{run.id}/decisions",
        json={
            "decisions": [
                {"suggestion_id": str(ana.id), "decision": "approve", "message": " Hi Ana ",
                 "evidence_opened": True},
                {"suggestion_id": str(bo.id), "decision": "skip", "evidence_opened": False},
            ]
        },
    )  # fmt: skip
    assert resp.status_code == 202, resp.text
    await db_session.refresh(ana)
    await db_session.refresh(bo)
    assert (ana.status, bo.status) == ("approved", "skipped")
    rows = (
        await db_session.scalars(
            select(AgentDecision).where(AgentDecision.run_id == run.id).order_by(AgentDecision.seq)
        )
    ).all()
    assert [(r.suggestion_id, r.decision, r.message, r.evidence_opened) for r in rows] == [
        (ana.id, "approve", "Hi Ana", True),
        (bo.id, "skip", None, False),
    ]
    assert all(r.decided_by_user_id == STAND_IN_USER_ID for r in rows)
    (call,) = celery_calls.for_task("agents.resume_rediscovery")
    assert call.args == (str(run.id),)

    # Deciding again before the approval is applied replaces it; the record keeps both.
    again = await client.post(
        f"{V2}/agent-runs/{run.id}/decisions",
        json={"decisions": [{"suggestion_id": str(ana.id), "decision": "skip",
                             "evidence_opened": True}]},
    )  # fmt: skip
    assert again.status_code == 202
    await db_session.refresh(ana)
    assert ana.status == "skipped"
    assert await _count(db_session, "SELECT count(*) FROM agent_decisions") == 3


async def test_decisions_need_a_run_waiting_for_them(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    campaign = await make_campaign(db_session)
    run = await _run(db_session, campaign.id, "running")
    suggestion = await _suggestion(db_session, run, uuid.uuid4(), 1)
    body = {"decisions": [{"suggestion_id": str(suggestion.id), "decision": "approve",
                           "evidence_opened": False}]}  # fmt: skip
    assert (await client.post(f"{V2}/agent-runs/{run.id}/decisions", json=body)).status_code == 409
    run.status = "applying"  # applying earlier ones: a second batch is accepted (spec §7.7)
    await db_session.flush()
    assert (await client.post(f"{V2}/agent-runs/{run.id}/decisions", json=body)).status_code == 202


async def test_an_applied_suggestion_cannot_be_decided_again(
    client: AsyncClient, db_session: AsyncSession, celery_calls: CeleryRecorder
) -> None:
    campaign = await make_campaign(db_session)
    run = await _run(db_session, campaign.id, "awaiting_approval")
    applied = await _suggestion(db_session, run, uuid.uuid4(), 1, "applied")
    pending = await _suggestion(db_session, run, uuid.uuid4(), 2)
    resp = await client.post(
        f"{V2}/agent-runs/{run.id}/decisions",
        json={"decisions": [
            {"suggestion_id": str(pending.id), "decision": "approve", "evidence_opened": False},
            {"suggestion_id": str(applied.id), "decision": "skip", "evidence_opened": False},
        ]},
    )  # fmt: skip
    assert resp.status_code == 409
    assert "already applied" in resp.json()["detail"]
    await db_session.refresh(pending)
    assert pending.status == "pending"  # all or nothing
    assert celery_calls.for_task("agents.resume_rediscovery") == []


@pytest.mark.parametrize(
    "decisions",
    [
        pytest.param("another run's", id="a suggestion of another run"),
        pytest.param("twice", id="the same suggestion twice"),
        pytest.param("none", id="no decision"),
        pytest.param("eleven", id="more than ten"),
    ],
)
async def test_invalid_decisions(
    client: AsyncClient, db_session: AsyncSession, decisions: str
) -> None:
    campaign = await make_campaign(db_session)
    run = await _run(db_session, campaign.id, "awaiting_approval")
    mine = await _suggestion(db_session, run, uuid.uuid4(), 1)
    other_run = await _run(
        db_session, (await make_campaign(db_session, title="B")).id, "awaiting_approval"
    )
    theirs = await _suggestion(db_session, other_run, uuid.uuid4(), 1)

    def one(suggestion: AgentSuggestion) -> dict[str, Any]:
        return {"suggestion_id": str(suggestion.id), "decision": "skip", "evidence_opened": False}

    body = {
        "another run's": [one(theirs)],
        "twice": [one(mine), one(mine)],
        "none": [],
        "eleven": [one(mine)] * 11,
    }[decisions]
    resp = await client.post(f"{V2}/agent-runs/{run.id}/decisions", json={"decisions": body})
    assert resp.status_code == 422, resp.text


# ── Cancelling ────────────────────────────────────────────────
async def test_cancelling_a_waiting_run_ends_it_at_once(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    campaign = await make_campaign(db_session)
    run = await _run(db_session, campaign.id, "awaiting_approval")
    pending = await _suggestion(db_session, run, uuid.uuid4(), 1)
    approved = await _suggestion(db_session, run, uuid.uuid4(), 2, "approved")
    skipped = await _suggestion(db_session, run, uuid.uuid4(), 3, "skipped")
    applied = await _suggestion(db_session, run, uuid.uuid4(), 4, "applied")
    await _checkpoint(db_session, run)

    resp = await client.post(f"{V2}/agent-runs/{run.id}/cancel")
    assert resp.status_code == 202
    assert resp.json()["status"] == "cancelled"
    for s in (pending, approved, skipped, applied):
        await db_session.refresh(s)
    assert [s.status for s in (pending, approved, skipped, applied)] == [
        "cancelled",
        "cancelled",
        "skipped",
        "applied",
    ]
    assert await _count(db_session, "SELECT count(*) FROM checkpoints WHERE thread_id = :t",
                        t=run.thread_id) == 0  # fmt: skip
    # Finished now: cancelling again is a conflict.
    assert (await client.post(f"{V2}/agent-runs/{run.id}/cancel")).status_code == 409


async def test_cancelling_an_executing_run_asks_it_to_stop(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    campaign = await make_campaign(db_session)
    run = await _run(db_session, campaign.id, "running")
    first = await client.post(f"{V2}/agent-runs/{run.id}/cancel")
    assert first.status_code == 202
    assert first.json()["status"] == "running"
    requested = first.json()["cancel_requested_at"]
    assert requested is not None
    again = await client.post(f"{V2}/agent-runs/{run.id}/cancel")
    assert again.status_code == 202 and again.json()["cancel_requested_at"] == requested


# ── Records ───────────────────────────────────────────────────
async def test_decisions_are_append_only(db_session: AsyncSession) -> None:
    campaign = await make_campaign(db_session)
    run = await _run(db_session, campaign.id, "awaiting_approval")
    suggestion = await _suggestion(db_session, run, uuid.uuid4(), 1)
    decision = AgentDecision(
        agency_id=DEFAULT_AGENCY_ID,
        run_id=run.id,
        suggestion_id=suggestion.id,
        decision="approve",
        decided_by_user_id=STAND_IN_USER_ID,
    )
    db_session.add(decision)
    await db_session.flush()
    for statement in (
        "UPDATE agent_decisions SET decision = 'skip'",
        "DELETE FROM agent_decisions",
    ):
        with pytest.raises(DBAPIError, match="permission denied"):
            async with db_session.begin_nested():
                await db_session.execute(text(statement))


async def test_deleting_a_campaign_deletes_its_runs_and_checkpoints(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    campaign = await make_campaign(db_session)
    kept = await _run(db_session, (await make_campaign(db_session, title="Kept")).id, "queued")
    run = await _run(db_session, campaign.id, "awaiting_approval")
    suggestion = await _suggestion(db_session, run, uuid.uuid4(), 1)
    db_session.add(
        AgentDecision(
            agency_id=DEFAULT_AGENCY_ID,
            run_id=run.id,
            suggestion_id=suggestion.id,
            decision="approve",
            decided_by_user_id=STAND_IN_USER_ID,
        )
    )
    await _checkpoint(db_session, run)
    await _checkpoint(db_session, kept)
    await db_session.flush()

    assert (await client.delete(f"{V2}/campaigns/{campaign.id}")).status_code == 204
    for table in ("agent_runs", "agent_suggestions", "agent_decisions"):
        assert await _count(db_session, f"SELECT count(*) FROM {table} WHERE run_id = :r"
                            if table != "agent_runs" else
                            "SELECT count(*) FROM agent_runs WHERE id = :r", r=run.id) == 0  # fmt: skip
    assert await _count(db_session, "SELECT count(*) FROM checkpoints WHERE thread_id = :t",
                        t=run.thread_id) == 0  # fmt: skip
    # Another campaign's run and thread are untouched.
    assert await db_session.scalar(select(func.count()).select_from(AgentRun)) == 1
    assert await _count(db_session, "SELECT count(*) FROM checkpoints WHERE thread_id = :t",
                        t=kept.thread_id) == 1  # fmt: skip
