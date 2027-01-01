"""Home v2 (H1, ``docs/specs/HOME-v2.md`` §3): what ``GET /home`` adds, field by field.

The ready-for-review queue (order, filter, total), ``stage_changed_at`` as the stage changes
(single and bulk), the attention items at their thresholds' edges, the week around midnight, the
last processed resume and the campaigns' counts by stage. "Now" is frozen at :data:`NOW` (the
dashboard's ``utcnow``); the factories' rows are dated around ``BASE_TIME``, two weeks before.
Tenancy (a client-limited recruiter and viewer, another agency) and the getting-started steps of
a new agency are in ``tests/identity/test_home_v2_access.py``; the statement count in
``test_query_counts.py``.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v2 import dashboard
from app.modules.hiring.models import Application, Campaign
from app.modules.ingestion.models import Resume
from tests.contract_v2.data import V2, applicant
from tests.factories import make_campaign, make_resume

NOW = datetime(2025, 1, 20, 0, 30, tzinfo=UTC)  # half an hour after midnight (UTC)
DAY = timedelta(days=1)
SECOND = timedelta(seconds=1)


@pytest.fixture(autouse=True)
def frozen_now(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(dashboard, "utcnow", lambda: NOW)


async def _home(client: AsyncClient) -> dict[str, Any]:
    resp = await client.get(f"{V2}/home")
    assert resp.status_code == 200, resp.text
    return resp.json()


def _names(items: list[dict[str, Any]]) -> list[str]:
    return [item["person"]["name"] for item in items]


# ── Ready for review ──────────────────────────────────────────
async def test_ready_for_review_lists_strong_then_possible_matches_by_score(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    hiring = await make_campaign(db_session, title="Hiring")
    closed = await make_campaign(db_session, title="Filled", status="closed")
    archived = await make_campaign(db_session, title="Shelved", status="archived")
    waiting = [
        ("Possible, 95", 95.0, "moderate_match"),
        ("Strong, 70", 70.0, "strong_match"),
        ("Strong, 90", 90.0, "strong_match"),
        ("Strong, 90, newer", 90.0, "strong_match"),  # created later: before the other 90
        ("Possible, 60", 60.0, "moderate_match"),
    ]
    for i, (name, score, category) in enumerate(waiting):
        await applicant(db_session, hiring, i, name=name, score=score, category=category)
    # Not waiting: reviewed (any stage), not a strong or possible match, or a closed campaign.
    await applicant(db_session, hiring, 10, name="Screened", score=99.0,
                    category="strong_match", pipeline_stage="screened")  # fmt: skip
    await applicant(db_session, hiring, 11, name="Not a fit", score=98.0,
                    category="moderate_match", pipeline_stage="rejected_manual")  # fmt: skip
    await applicant(db_session, hiring, 12, name="Unlikely", score=40.0, category="weak_match")
    await applicant(db_session, hiring, 13, name="Rejected", score=10.0, category="low_match")
    await applicant(db_session, hiring, 14, name="Unscored", score=None, category=None)
    await applicant(db_session, closed, 15, name="Closed", score=97.0, category="strong_match")
    await applicant(db_session, archived, 16, name="Archived", score=96.0, category="strong_match")

    queue = (await _home(client))["ready_for_review"]
    assert _names(queue["items"]) == [
        "Strong, 90, newer",
        "Strong, 90",
        "Strong, 70",
        "Possible, 95",
        "Possible, 60",
    ]
    assert queue["total"] == 5


async def test_a_review_item_has_the_role_the_reason_and_the_client(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    hiring = await make_campaign(db_session, title="Hiring")
    application = await applicant(
        db_session,
        hiring,
        1,
        name="Amara Ashdown",
        score=91.0,
        category="strong_match",
        work_experience=[{"role": "Senior backend engineer", "company": "Quarrystone Bank"}],
        strengths=["All 5 must-haves; 7 years of Go on payment systems"],
    )
    await applicant(db_session, hiring, 2, name="No strengths", score=80.0,
                    category="strong_match", strengths=[],
                    summary="Solid Java engineer. Little Kafka.")  # fmt: skip
    (first, second) = (await _home(client))["ready_for_review"]["items"]
    assert first == {
        "id": str(application.id),
        "campaign": {"id": str(hiring.id), "title": "Hiring", "status": "active"},
        "client": {"id": str(hiring.client_id), "name": "General"},
        "person": {
            "id": str(application.person_id),
            "name": "Amara Ashdown",
            "email": "applicant1@example.com",
            "current_role": "Senior backend engineer at Quarrystone Bank",
            "identity_hidden": False,
        },
        "score": 91.0,
        "category": "strong_match",
        "pipeline_stage": None,
        "created_at": "2025-01-06T09:01:00Z",
        "summary": "All 5 must-haves; 7 years of Go on payment systems",
    }
    assert second["summary"] == "Solid Java engineer."


async def test_ready_for_review_lists_ten_and_counts_them_all(
    client: AsyncClient, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    hiring = await make_campaign(db_session, title="Hiring")
    for i in range(12):
        await applicant(db_session, hiring, i, score=float(50 + i), category="strong_match")
    queue = (await _home(client))["ready_for_review"]
    assert (queue["total"], len(queue["items"])) == (12, 10)
    assert [item["score"] for item in queue["items"]] == [float(s) for s in range(61, 51, -1)]
    monkeypatch.setattr(dashboard, "HOME_QUEUE", 3)
    queue = (await _home(client))["ready_for_review"]
    assert (queue["total"], len(queue["items"])) == (12, 3)


# ── stage_changed_at ──────────────────────────────────────────
async def _stage_of(db: AsyncSession, application: Application) -> tuple[str | None, Any]:
    await db.refresh(application)
    return application.pipeline_stage, application.stage_changed_at


async def test_a_stage_change_records_when_and_only_a_change_does(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    campaign = await make_campaign(db_session)
    new = await applicant(db_session, campaign, 1)
    offer = await applicant(db_session, campaign, 2, pipeline_stage="offer",
                            stage_changed_at=NOW - 9 * DAY)  # fmt: skip
    # The transaction's time, as updated_at (now() is frozen in a test's transaction).
    now = await db_session.scalar(select(func.now()))

    def patch(application: Application, body: dict[str, Any]) -> Any:
        return client.patch(f"{V2}/applications/{application.id}", json=body)

    assert (await patch(new, {"pipeline_stage": "screened"})).status_code == 200
    assert await _stage_of(db_session, new) == ("screened", now)
    # The same stage again, notes or a category override: the time in the stage keeps counting.
    for body in (
        {"pipeline_stage": "offer"},
        {"notes": "Waiting for the client"},
        {"category": "moderate_match"},
    ):
        assert (await patch(offer, body)).status_code == 200
        assert await _stage_of(db_session, offer) == ("offer", NOW - 9 * DAY)
    assert (await patch(offer, {"pipeline_stage": "hired"})).status_code == 200
    assert await _stage_of(db_session, offer) == ("hired", now)
    # Cleared (an undo back to unreviewed): no stage, no time.
    assert (await patch(new, {"pipeline_stage": None})).status_code == 200
    assert await _stage_of(db_session, new) == (None, None)


async def test_bulk_stage_changes_record_when_for_the_applications_that_change(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    campaign = await make_campaign(db_session)
    fresh = await applicant(db_session, campaign, 1)
    screened = await applicant(db_session, campaign, 2, pipeline_stage="screened",
                               stage_changed_at=NOW - 3 * DAY)  # fmt: skip
    technical = await applicant(db_session, campaign, 3, pipeline_stage="technical",
                                stage_changed_at=NOW - 8 * DAY)  # fmt: skip
    rejected = await applicant(db_session, campaign, 4, pipeline_stage="phone_call",
                               stage_changed_at=NOW - 2 * DAY)  # fmt: skip
    now = await db_session.scalar(select(func.now()))
    url = f"{V2}/campaigns/{campaign.id}/applications/bulk"

    ids = [str(a.id) for a in (fresh, screened, technical)]
    resp = await client.post(url, json={"action": "stage", "ids": ids, "stage": "technical"})
    assert resp.status_code == 200, resp.text
    assert await _stage_of(db_session, fresh) == ("technical", now)
    assert await _stage_of(db_session, screened) == ("technical", now)
    assert await _stage_of(db_session, technical) == ("technical", NOW - 8 * DAY)  # unchanged

    resp = await client.post(
        url,
        json={
            "action": "reject",
            "ids": [str(rejected.id)],
            "rejection": {"reason": "pay_expectations"},
        },
    )
    assert resp.status_code == 200, resp.text
    assert await _stage_of(db_session, rejected) == ("rejected_manual", now)


# ── Needs attention ───────────────────────────────────────────
async def _in_stage(db: AsyncSession, campaign: Campaign, i: int, stage: str, ago: timedelta,
                    **overrides: Any) -> Application:  # fmt: skip
    return await applicant(db, campaign, i, pipeline_stage=stage, stage_changed_at=NOW - ago,
                           **overrides)  # fmt: skip


async def test_stuck_counts_seven_days_or_more_in_screened_phone_call_or_technical(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    platform = await make_campaign(db_session, title="Platform")
    data = await make_campaign(db_session, title="Data")
    closed = await make_campaign(db_session, title="Filled", status="closed")
    await _in_stage(db_session, platform, 1, "screened", 7 * DAY)  # exactly 7 days: stuck
    await _in_stage(db_session, platform, 2, "phone_call", 7 * DAY - SECOND)  # not yet
    await _in_stage(db_session, platform, 3, "technical", 30 * DAY)
    await _in_stage(db_session, data, 4, "screened", 8 * DAY)
    await _in_stage(db_session, data, 5, "screened", 9 * DAY)
    await _in_stage(db_session, closed, 6, "screened", 30 * DAY)  # a closed campaign's
    await _in_stage(db_session, platform, 7, "hired", 30 * DAY)  # not a stage to get stuck in
    await _in_stage(db_session, platform, 8, "rejected_manual", 30 * DAY)

    def ref(campaign: Campaign) -> dict[str, Any]:
        return {"id": str(campaign.id), "title": campaign.title, "status": "active"}

    attention = (await _home(client))["attention"]
    assert attention["stuck"] == [
        {
            "stage": "screened",
            "count": 3,
            "campaigns": [  # most first
                {"campaign": ref(data), "count": 2},
                {"campaign": ref(platform), "count": 1},
            ],
        },
        {"stage": "technical", "count": 1, "campaigns": [{"campaign": ref(platform), "count": 1}]},
    ]


async def test_offers_waiting_counts_five_days_or_more_and_names_the_oldest(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    platform = await make_campaign(db_session, title="Platform")
    closed = await make_campaign(db_session, title="Filled", status="closed")
    await _in_stage(db_session, platform, 1, "offer", 5 * DAY)  # exactly 5 days: waiting
    await _in_stage(db_session, platform, 2, "offer", 5 * DAY - SECOND)  # not yet
    oldest = await _in_stage(
        db_session,
        platform,
        3,
        "offer",
        12 * DAY,
        name="Asha Rao",
        work_experience=[{"role": "Staff engineer", "company": "Finch Pay"}],
    )
    await _in_stage(db_session, closed, 4, "offer", 40 * DAY)  # a closed campaign's

    waiting = (await _home(client))["attention"]["offers_waiting"]
    assert waiting == {
        "count": 2,
        "oldest": {
            "id": str(oldest.id),
            "campaign": {"id": str(platform.id), "title": "Platform", "status": "active"},
            "person": {
                "id": str(oldest.person_id),
                "name": "Asha Rao",
                "email": "applicant3@example.com",
                "current_role": "Staff engineer at Finch Pay",
                "identity_hidden": False,
            },
            "pipeline_stage": "offer",
            "stage_changed_at": "2025-01-08T00:30:00Z",
        },
    }


async def test_no_offers_waiting(client: AsyncClient, db_session: AsyncSession) -> None:
    platform = await make_campaign(db_session, title="Platform")
    await _in_stage(db_session, platform, 1, "offer", DAY)
    assert (await _home(client))["attention"]["offers_waiting"] == {"count": 0, "oldest": None}


async def test_quiet_campaigns_have_had_no_change_for_seven_days(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    long_ago = NOW - 30 * DAY
    quiet = await make_campaign(db_session, title="Quiet", updated_at=NOW - 7 * DAY)
    await make_campaign(db_session, title="Just edited", updated_at=NOW - 7 * DAY + SECOND)
    busy = await make_campaign(db_session, title="New application", updated_at=long_ago)
    await applicant(db_session, busy, 1, updated_at=NOW - DAY)
    uploads = await make_campaign(db_session, title="New resume", updated_at=long_ago)
    await make_resume(db_session, uploads, uploaded_at=long_ago, updated_at=NOW - 6 * DAY)
    quietest = await make_campaign(db_session, title="Quietest", updated_at=long_ago)
    old = await applicant(db_session, quietest, 2, updated_at=NOW - 9 * DAY)
    # The factory's edit of the resume (its extraction) moved its updated_at to now().
    resume = await db_session.get(Resume, old.resume_id)
    assert resume is not None
    resume.updated_at = NOW - 10 * DAY
    await make_resume(db_session, quietest, original_filename="old.pdf",
                      uploaded_at=long_ago, updated_at=NOW - 8 * DAY)  # fmt: skip
    await make_campaign(db_session, title="Closed", status="closed", updated_at=long_ago)

    quiet_campaigns = (await _home(client))["attention"]["quiet_campaigns"]
    assert quiet_campaigns == [  # quietest first: its last change was 8 days ago
        {"id": str(quietest.id), "title": "Quietest", "status": "active"},
        {"id": str(quiet.id), "title": "Quiet", "status": "active"},
    ]


async def test_failed_resumes_per_open_campaign(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    one = await make_campaign(db_session, title="One failure")
    three = await make_campaign(db_session, title="Three failures")
    closed = await make_campaign(db_session, title="Closed", status="closed")
    for campaign, statuses in (
        (one, ["failed", "done", "pending"]),
        (three, ["failed", "quota_exceeded", "failed"]),
        (closed, ["failed", "failed"]),
    ):
        for i, status in enumerate(statuses):
            await make_resume(db_session, campaign, original_filename=f"{i}.pdf", status=status)
    failed = (await _home(client))["attention"]["failed_resumes"]
    assert [(f["campaign"]["title"], f["count"]) for f in failed] == [
        ("Three failures", 3),
        ("One failure", 1),
    ]


async def test_nothing_needs_attention_in_an_empty_workspace(client: AsyncClient) -> None:
    assert (await _home(client))["attention"] == {
        "failed_resumes": [],
        "stuck": [],
        "offers_waiting": {"count": 0, "oldest": None},
        "quiet_campaigns": [],
        "pool_suggestions": [],
        "flagged": [],
    }


# ── The week, the processing line, the campaigns' stages ─────
async def test_the_week_buckets_by_utc_day_around_midnight(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """Today is 2025-01-20 (UTC); the week is the 14th to the 20th, the one before the 7th to
    the 13th."""
    campaign = await make_campaign(db_session, title="Hiring")
    moments = {
        datetime(2025, 1, 20, 0, 0, tzinfo=UTC): "today, at midnight",
        datetime(2025, 1, 19, 23, 59, 59, tzinfo=UTC): "yesterday, a second before midnight",
        datetime(2025, 1, 14, 0, 0, tzinfo=UTC): "the week's first day",
        datetime(2025, 1, 13, 23, 59, 59, tzinfo=UTC): "the previous week's last second",
        datetime(2025, 1, 7, 0, 0, tzinfo=UTC): "the previous week's first second",
        datetime(2025, 1, 6, 23, 59, 59, tzinfo=UTC): "before both weeks",
    }
    for i, moment in enumerate(moments):
        await make_resume(db_session, campaign, original_filename=f"{i}.pdf", uploaded_at=moment)
        # A strong match and a possible one scored at the same moment; their resumes are
        # uploaded long before (BASE_TIME + minutes), outside both weeks.
        await applicant(db_session, campaign, 10 + i, category="strong_match", created_at=moment)
        await applicant(db_session, campaign, 20 + i, category="moderate_match",
                        created_at=moment)  # fmt: skip

    week = (await _home(client))["week"]
    assert week["days"] == [
        {"date": "2025-01-14", "resumes": 1, "strong_matches": 1},
        {"date": "2025-01-15", "resumes": 0, "strong_matches": 0},
        {"date": "2025-01-16", "resumes": 0, "strong_matches": 0},
        {"date": "2025-01-17", "resumes": 0, "strong_matches": 0},
        {"date": "2025-01-18", "resumes": 0, "strong_matches": 0},
        {"date": "2025-01-19", "resumes": 1, "strong_matches": 1},
        {"date": "2025-01-20", "resumes": 1, "strong_matches": 1},
    ]
    assert week["previous"] == {"resumes": 2, "strong_matches": 2}


async def test_the_processing_line_says_when_the_last_resume_finished(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    campaign = await make_campaign(db_session)
    await make_resume(db_session, campaign, original_filename="a.pdf", status="done",
                      updated_at=NOW - DAY)  # fmt: skip
    await make_resume(db_session, campaign, original_filename="b.pdf", status="done",
                      updated_at=NOW - 2 * 3600 * SECOND)  # fmt: skip
    await make_resume(db_session, campaign, original_filename="c.pdf", status="failed",
                      updated_at=NOW - 3600 * SECOND)  # fmt: skip
    await make_resume(db_session, campaign, original_filename="d.pdf", status="processing",
                      updated_at=NOW)  # fmt: skip
    processing = (await _home(client))["processing"]
    assert processing["last_processed_at"] == "2025-01-19T22:30:00Z"
    assert processing["total"] == 1


async def test_nothing_processed_yet(client: AsyncClient, db_session: AsyncSession) -> None:
    campaign = await make_campaign(db_session)
    await make_resume(db_session, campaign, status="pending")
    assert (await _home(client))["processing"]["last_processed_at"] is None


async def test_campaigns_count_their_applications_by_stage(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    campaign = await make_campaign(db_session, title="Hiring")
    stages = [None, None, "sourced", "screened", "phone_call", "technical", "offer", "offer",
              "hired", "rejected_manual"]  # fmt: skip
    for i, stage in enumerate(stages):
        await applicant(db_session, campaign, i, pipeline_stage=stage,
                        category="strong_match" if i % 2 else "weak_match")  # fmt: skip
    expected = {"unreviewed": 2, "sourced": 1, "screened": 1, "phone_call": 1, "technical": 1,
                "offer": 2, "hired": 1, "rejected_manual": 1}  # fmt: skip
    (home_campaign,) = (await _home(client))["active_campaigns"]
    listed = (await client.get(f"{V2}/campaigns")).json()["items"][0]
    detail = (await client.get(f"{V2}/campaigns/{campaign.id}")).json()
    for resource in (home_campaign, listed, detail):
        assert resource["counts"]["by_stage"] == expected
        assert (resource["counts"]["applications"], resource["counts"]["strong_matches"]) == (10, 5)


async def test_a_new_campaign_has_no_applications_in_any_stage(client: AsyncClient) -> None:
    resp = await client.post(f"{V2}/campaigns", json={"title": "New", "role": "Engineer"})
    assert resp.status_code == 201, resp.text
    assert set(resp.json()["counts"]["by_stage"].values()) == {0}
