"""Contract: people decide (E7-06, spec EPIC-07 §4.4, §9.1-9.4):

- every stage change (one, bulk, the agent's apply) and category change writes an
  ``application_events`` row with who, from, to and the AI's category at that moment;
- ``rejected_manual`` ("not a fit") needs a ``rejection`` with a reason, one and in bulk;
- a person's category is ``reviewer_category``: the AI's ``category`` survives, and what people
  work with (``category``, the filter, Home's and Insights' counts) is the effective one;
- disagreement: decisions against the AI's category, per §9.4.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.hiring import service as hiring_service
from app.modules.hiring.models import Application, ApplicationEvent, Campaign
from app.platform.tenancy import AccessScope
from tests.contract_v2.data import V2
from tests.contract_v2.test_assessments import _brief
from tests.default_agency import DEFAULT_AGENCY_ID
from tests.factories import make_campaign, make_candidate
from tests.principals import STAND_IN_USER_ID

NOT_A_FIT = {"reason": "not_enough_experience"}


async def _events(db: AsyncSession, kind: str | None = None) -> list[ApplicationEvent]:
    query = select(ApplicationEvent).order_by(ApplicationEvent.id)
    if kind is not None:
        query = query.where(ApplicationEvent.kind == kind)
    return list(await db.scalars(query))


def _row(event: ApplicationEvent) -> dict[str, Any]:
    return {
        "application_id": event.application_id,
        "kind": event.kind,
        "actor": event.actor_user_id,
        "from": event.from_value,
        "to": event.to_value,
        "reason": event.reason,
        "detail": event.detail,
        "ai_category": event.ai_category,
    }


async def _patch(client: AsyncClient, application: Application, body: dict[str, Any]) -> Any:
    resp = await client.patch(f"{V2}/applications/{application.id}", json=body)
    assert resp.status_code == 200, resp.text
    return resp.json()


# ── Stage changes are recorded ────────────────────────────────
async def test_a_stage_change_records_who_from_to_and_the_ais_category(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    campaign = await make_campaign(db_session)
    application = await make_candidate(
        db_session, campaign, category="weak_match", pipeline_stage="screened"
    )

    await _patch(client, application, {"pipeline_stage": "phone_call"})
    await _patch(client, application, {"pipeline_stage": "phone_call"})  # the same: nothing
    await _patch(client, application, {"notes": "Called on Monday"})  # not a stage: nothing
    await _patch(client, application, {"pipeline_stage": None})

    assert [_row(e) for e in await _events(db_session)] == [
        {"application_id": application.id, "kind": "stage_changed", "actor": STAND_IN_USER_ID,
         "from": "screened", "to": "phone_call", "reason": None, "detail": {},
         "ai_category": "weak_match"},
        {"application_id": application.id, "kind": "stage_changed", "actor": STAND_IN_USER_ID,
         "from": "phone_call", "to": None, "reason": None, "detail": {},
         "ai_category": "weak_match"},
    ]  # fmt: skip


async def test_not_a_fit_records_the_reason_the_note_and_the_must_haves_named(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    campaign = await make_campaign(db_session)
    await _brief(db_session, campaign)
    application = await make_candidate(db_session, campaign, category="strong_match")

    body = await _patch(
        client,
        application,
        {
            "pipeline_stage": "rejected_manual",
            "rejection": {
                "reason": "missing_must_have",
                "must_haves": ["m2", "m2"],
                "note": "  No production Kubernetes.  ",
            },
        },
    )

    assert body["pipeline_stage"] == "rejected_manual"
    (event,) = await _events(db_session)
    assert (event.from_value, event.to_value, event.reason, event.ai_category) == (
        None,
        "rejected_manual",
        "missing_must_have",
        "strong_match",
    )
    assert event.detail == {
        "must_haves": [{"id": "m2", "text": "Kubernetes"}],
        "brief_version": 1,
        "note": "No production Kubernetes.",
    }


async def test_moving_back_from_not_a_fit_needs_no_reason_and_is_recorded(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    application = await make_candidate(
        db_session, await make_campaign(db_session), pipeline_stage="rejected_manual"
    )

    await _patch(client, application, {"pipeline_stage": "screened"})

    (event,) = await _events(db_session)
    assert (event.from_value, event.to_value, event.reason) == (
        "rejected_manual",
        "screened",
        None,
    )


@pytest.mark.parametrize(
    "body",
    [
        pytest.param({"pipeline_stage": "rejected_manual"}, id="no-rejection"),
        pytest.param({"pipeline_stage": "rejected_manual", "rejection": {}}, id="no-reason"),
        pytest.param({"pipeline_stage": "rejected_manual", "rejection": {"reason": "rude"}},
                     id="unknown-reason"),
        pytest.param({"pipeline_stage": "rejected_manual", "rejection": {"reason": "other"}},
                     id="other-without-note"),
        pytest.param({"pipeline_stage": "rejected_manual",
                      "rejection": {"reason": "other", "note": "   "}}, id="other-blank-note"),
        pytest.param({"pipeline_stage": "rejected_manual",
                      "rejection": {"reason": "overqualified", "must_haves": ["m1"]}},
                     id="must-haves-with-another-reason"),
        pytest.param({"pipeline_stage": "rejected_manual",
                      "rejection": {"reason": "other", "note": "x" * 501}}, id="note-too-long"),
        pytest.param({"pipeline_stage": "rejected_manual", "rejection": None},
                     id="null-rejection"),
        pytest.param({"pipeline_stage": "offer", "rejection": NOT_A_FIT},
                     id="rejection-with-another-stage"),
        pytest.param({"notes": "x", "rejection": NOT_A_FIT}, id="rejection-without-a-stage"),
    ],
)  # fmt: skip
async def test_not_a_fit_without_a_valid_reason_is_refused(
    client: AsyncClient, db_session: AsyncSession, body: dict[str, Any]
) -> None:
    application = await make_candidate(db_session, await make_campaign(db_session))

    resp = await client.patch(f"{V2}/applications/{application.id}", json=body)

    assert resp.status_code == 422, resp.text
    await db_session.refresh(application)
    assert application.pipeline_stage is None
    assert await _events(db_session) == []


async def test_a_must_have_the_brief_does_not_have_is_refused(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    campaign = await make_campaign(db_session)
    await _brief(db_session, campaign)
    application = await make_candidate(db_session, campaign)

    resp = await client.patch(
        f"{V2}/applications/{application.id}",
        json={
            "pipeline_stage": "rejected_manual",
            "rejection": {"reason": "missing_must_have", "must_haves": ["m1", "n1", "m9"]},
        },
    )

    assert resp.status_code == 422, resp.text
    assert "m9, n1" in resp.text
    await db_session.refresh(application)
    assert application.pipeline_stage is None


# ── Bulk ──────────────────────────────────────────────────────
async def test_bulk_reject_needs_one_reason_and_records_each_application(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    campaign = await make_campaign(db_session)
    first = await make_candidate(db_session, campaign, category="strong_match")
    second = await make_candidate(
        db_session, campaign, category="low_match", pipeline_stage="screened"
    )
    already = await make_candidate(db_session, campaign, pipeline_stage="rejected_manual")
    url = f"{V2}/campaigns/{campaign.id}/applications/bulk"
    ids = [str(a.id) for a in (first, second, already)]

    refused = await client.post(url, json={"action": "reject", "ids": ids})
    assert refused.status_code == 422, refused.text

    resp = await client.post(
        url,
        json={
            "action": "reject",
            "ids": ids,
            "rejection": {"reason": "client_declined", "note": "Client wants fintech only"},
        },
    )

    assert resp.status_code == 200, resp.text
    assert set(resp.json()["affected"]) == set(ids)
    rows = sorted(
        ((e.application_id, e.from_value, e.reason, e.ai_category, e.detail["note"])
         for e in await _events(db_session)),
        key=lambda r: str(r[0]),
    )  # fmt: skip
    # Already not a fit: nothing moved, nothing recorded.
    assert rows == sorted(
        [
            (first.id, None, "client_declined", "strong_match", "Client wants fintech only"),
            (second.id, "screened", "client_declined", "low_match", "Client wants fintech only"),
        ],
        key=lambda r: str(r[0]),
    )


async def test_a_bulk_stage_move_records_each_application(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    campaign = await make_campaign(db_session)
    first = await make_candidate(db_session, campaign)
    second = await make_candidate(db_session, campaign, pipeline_stage="screened")

    resp = await client.post(
        f"{V2}/campaigns/{campaign.id}/applications/bulk",
        json={"action": "stage", "ids": [str(first.id), str(second.id)], "stage": "phone_call"},
    )

    assert resp.status_code == 200, resp.text
    moves = {(e.application_id, e.from_value, e.to_value) for e in await _events(db_session)}
    assert moves == {(first.id, None, "phone_call"), (second.id, "screened", "phone_call")}


# ── A person's category ───────────────────────────────────────
async def test_a_persons_category_is_kept_next_to_the_ais(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    campaign = await make_campaign(db_session)
    application = await make_candidate(db_session, campaign, category="weak_match")

    body = await _patch(client, application, {"category": "strong_match"})

    assert (body["category"], body["ai_category"], body["reviewer_category"]) == (
        "strong_match",
        "weak_match",
        "strong_match",
    )
    await db_session.refresh(application)
    assert (application.category, application.reviewer_category) == ("weak_match", "strong_match")

    await _patch(client, application, {"category": "strong_match"})  # the same: nothing
    cleared = await _patch(client, application, {"category": None})

    assert (cleared["category"], cleared["ai_category"], cleared["reviewer_category"]) == (
        "weak_match",
        "weak_match",
        None,
    )
    assert [
        (e.kind, e.from_value, e.to_value, e.ai_category)
        for e in await _events(db_session, "category_changed")
    ] == [
        ("category_changed", None, "strong_match", "weak_match"),
        ("category_changed", "strong_match", None, "weak_match"),
    ]


async def test_the_list_filters_and_shows_the_effective_category(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    campaign = await make_campaign(db_session)
    raised = await make_candidate(db_session, campaign, category="weak_match", score=30.0)
    raised.reviewer_category = "strong_match"
    lowered = await make_candidate(db_session, campaign, category="strong_match", score=90.0)
    lowered.reviewer_category = "weak_match"
    await make_candidate(db_session, campaign, category="moderate_match", score=60.0)
    await db_session.flush()

    resp = await client.get(
        f"{V2}/campaigns/{campaign.id}/applications", params={"category": "strong_match"}
    )

    assert resp.status_code == 200, resp.text
    (item,) = resp.json()["items"]
    assert (item["id"], item["category"], item["ai_category"], item["reviewer_category"]) == (
        str(raised.id),
        "strong_match",
        "weak_match",
        "strong_match",
    )


async def test_insights_count_the_effective_category(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    campaign = await make_campaign(db_session)
    raised = await make_candidate(db_session, campaign, category="weak_match", score=30.0)
    raised.reviewer_category = "strong_match"
    await make_candidate(db_session, campaign, category="weak_match", score=35.0)
    await db_session.flush()

    resp = await client.get(f"{V2}/campaigns/{campaign.id}/stats")

    assert resp.status_code == 200, resp.text
    by_category = resp.json()["applications"]["by_category"]
    assert (by_category["strong_match"], by_category["weak_match"]) == (1, 1)


async def test_a_rescore_keeps_the_persons_category(db_session: AsyncSession) -> None:
    """The AI writes ``category``; ``reviewer_category`` is a person's and stays."""
    campaign = await make_campaign(db_session)
    application = await make_candidate(db_session, campaign, category="weak_match")
    application.reviewer_category = "strong_match"
    await db_session.flush()
    brief = await _brief(db_session, campaign)
    from tests.contract_v2.test_assessments import _assess

    await _assess(db_session, application, brief, category="low_match", score=10.0)

    assert (application.category, application.reviewer_category) == ("low_match", "strong_match")
    assert hiring_service.effective_category(application) == "strong_match"


# ── Disagreement (§9.4) ───────────────────────────────────────
NOW = datetime(2026, 12, 30, 12, tzinfo=UTC)


async def _moved(
    db: AsyncSession,
    application: Application,
    from_value: str | None,
    to_value: str | None,
    ai_category: str | None,
    *,
    days_ago: float = 1,
) -> None:
    db.add(
        ApplicationEvent(
            agency_id=application.agency_id,
            application_id=application.id,
            kind="stage_changed",
            actor_user_id=STAND_IN_USER_ID,
            from_value=from_value,
            to_value=to_value,
            ai_category=ai_category,
            occurred_at=NOW - timedelta(days=days_ago),
        )
    )
    await db.flush()


async def _summary(
    db: AsyncSession, campaign: Campaign | None = None
) -> hiring_service.DisagreementSummary:
    return await hiring_service.disagreement_summary(
        db,
        AccessScope(agency_id=DEFAULT_AGENCY_ID, client_ids=None),
        NOW,
        campaign.id if campaign else None,
    )


async def test_disagreement_counts_decisions_against_the_ais_category(
    db_session: AsyncSession,
) -> None:
    campaign = await make_campaign(db_session)
    a = await make_candidate(db_session, campaign)
    # Decisions that disagree: a weak match moved on, a low match moved on, a strong match
    # marked not a fit, the same strong match rejected again after a restore (each counts).
    await _moved(db_session, a, "screened", "phone_call", "weak_match")
    await _moved(db_session, a, None, "technical", "low_match")
    await _moved(db_session, a, None, "rejected_manual", "strong_match")
    await _moved(db_session, a, "screened", "rejected_manual", "strong_match")
    # Decisions that agree: a strong match moved on, a weak match rejected, a forward move of a
    # moderate match, an unscored candidate.
    await _moved(db_session, a, "phone_call", "offer", "strong_match")
    await _moved(db_session, a, "screened", "rejected_manual", "weak_match")
    await _moved(db_session, a, "phone_call", "technical", "moderate_match")
    await _moved(db_session, a, None, "phone_call", None)
    # Not decisions: moving back, restoring from not a fit, sourced, screened, cleared.
    await _moved(db_session, a, "technical", "phone_call", "weak_match")
    await _moved(db_session, a, "rejected_manual", "phone_call", "weak_match")
    await _moved(db_session, a, None, "sourced", None)
    await _moved(db_session, a, "sourced", "screened", "weak_match")
    await _moved(db_session, a, "screened", None, "weak_match")
    # Not stage changes.
    db_session.add(
        ApplicationEvent(
            agency_id=a.agency_id,
            application_id=a.id,
            kind="category_changed",
            actor_user_id=STAND_IN_USER_ID,
            from_value=None,
            to_value="rejected_manual",
            ai_category="strong_match",
            occurred_at=NOW - timedelta(days=1),
        )
    )
    await db_session.flush()

    summary = await _summary(db_session)

    assert summary.current == hiring_service.Disagreement(decisions=8, disagreements=4)
    assert summary.current.share == 0.5
    assert summary.previous == hiring_service.Disagreement(decisions=0, disagreements=0)
    assert summary.previous.share is None


async def test_disagreement_compares_the_last_30_days_with_the_30_before(
    db_session: AsyncSession,
) -> None:
    campaign = await make_campaign(db_session)
    other = await make_campaign(db_session, title="Other")
    a = await make_candidate(db_session, campaign)
    b = await make_candidate(db_session, other)
    await _moved(db_session, a, None, "phone_call", "weak_match", days_ago=29)
    await _moved(db_session, a, None, "phone_call", "strong_match", days_ago=31)
    await _moved(db_session, a, None, "phone_call", "low_match", days_ago=59)
    await _moved(db_session, a, None, "phone_call", "low_match", days_ago=61)  # too old
    await _moved(db_session, b, None, "phone_call", "weak_match", days_ago=1)

    agency = await _summary(db_session)
    one = await _summary(db_session, campaign)

    assert (agency.current, agency.previous) == (
        hiring_service.Disagreement(decisions=2, disagreements=2),
        hiring_service.Disagreement(decisions=2, disagreements=1),
    )
    assert (one.current, one.previous) == (
        hiring_service.Disagreement(decisions=1, disagreements=1),
        hiring_service.Disagreement(decisions=2, disagreements=1),
    )


async def test_disagreement_counts_only_the_scopes_clients(db_session: AsyncSession) -> None:
    campaign = await make_campaign(db_session)
    a = await make_candidate(db_session, campaign)
    await _moved(db_session, a, None, "phone_call", "weak_match")

    scoped = await hiring_service.disagreement(
        db_session,
        AccessScope(agency_id=DEFAULT_AGENCY_ID, client_ids=frozenset({uuid.uuid4()})),
        since=NOW - timedelta(days=30),
        until=NOW,
    )

    assert scoped == hiring_service.Disagreement(decisions=0, disagreements=0)
