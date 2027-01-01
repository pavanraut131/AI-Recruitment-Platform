"""Contract: the decision log (E7-07, spec EPIC-07 §4.5, §9.4, §9.6).

``GET /decision-log`` lists every score (model, prompt and requirements versions, verdicts with
evidence, tokens) and every person's action (stage changes with reasons, category changes, flags
dismissed, rescores asked for), newest first, filtered and paged, with who acted and how often
people decided against the AI in the last 30 days and the 30 before. Its permission
(``audit:read``, owners and admins) and the fact that it is the only operation of the log are
``tests/identity/test_permissions.py``'s.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.hiring.models import Application, ApplicationEvent, Campaign
from app.modules.identity import service as identity
from app.modules.identity.schemas import Role
from tests.contract_v2.data import V2, counting_statements
from tests.contract_v2.test_assessments import _assess, _brief
from tests.default_agency import DEFAULT_AGENCY_ID
from tests.factories import make_campaign, make_candidate
from tests.principals import STAND_IN_USER_ID

LOG = f"{V2}/decision-log"
NOW = datetime.now(UTC).replace(microsecond=0)


def _ago(hours: float) -> datetime:
    return NOW - timedelta(hours=hours)


async def _member(db: AsyncSession, name: str) -> uuid.UUID:
    user = await identity.ensure_user(
        db, f"{name.lower()}@log.example", display_name=name, password="a-long-test-password-1"
    )
    await identity.ensure_membership(db, DEFAULT_AGENCY_ID, user.id, Role.recruiter)
    return user.id


async def _event(
    db: AsyncSession,
    application: Application,
    kind: str,
    actor: uuid.UUID,
    at: datetime,
    **fields: Any,
) -> ApplicationEvent:
    event = ApplicationEvent(
        agency_id=application.agency_id,
        application_id=application.id,
        kind=kind,
        actor_user_id=actor,
        occurred_at=at,
        **fields,
    )
    db.add(event)
    await db.flush()
    return event


async def _log(client: AsyncClient, **params: Any) -> dict[str, Any]:
    resp = await client.get(LOG, params=params)
    assert resp.status_code == 200, resp.text
    return dict(resp.json())


def _line(entry: dict[str, Any]) -> tuple[Any, ...]:
    actor = entry["actor"]
    return (entry["kind"], actor and actor["name"], entry["from_value"], entry["to_value"])


async def _story(db: AsyncSession) -> tuple[Campaign, Application, dict[str, uuid.UUID]]:
    """One strong match's life: scored on upload, its flags dismissed, marked not a fit (against
    the AI), restored, given a person's category, a rescore asked for and made."""
    campaign = await make_campaign(db, title="Backend Engineer")
    brief = await _brief(db, campaign)
    application = await make_candidate(db, campaign, name="Ada Lovelace", category="strong_match")
    ana, ben = await _member(db, "Ana"), await _member(db, "Ben")
    await _assess(
        db,
        application,
        brief,
        score=81.0,
        category="strong_match",
        input_tokens=1200,
        output_tokens=300,
        created_at=_ago(10),
    )
    await _event(
        db,
        application,
        "flag_dismissed",
        ana,
        _ago(9),
        detail={"kinds": ["hidden_text"], "note": "White text was the template's."},
    )
    await _event(
        db,
        application,
        "stage_changed",
        ana,
        _ago(8),
        from_value="screened",
        to_value="rejected_manual",
        reason="missing_must_have",
        ai_category="strong_match",
        detail={
            "must_haves": [{"id": "m2", "text": "Kubernetes"}],
            "brief_version": 1,
            "note": "No production Kubernetes.",
        },
    )
    await _event(
        db,
        application,
        "stage_changed",
        ben,
        _ago(7),
        from_value="rejected_manual",
        to_value="screened",
        ai_category="strong_match",
    )
    await _event(
        db,
        application,
        "category_changed",
        ben,
        _ago(6),
        from_value=None,
        to_value="moderate_match",
        ai_category="strong_match",
    )
    await _event(db, application, "rescore_requested", ben, _ago(5), ai_category="strong_match")
    await _assess(
        db,
        application,
        brief,
        score=84.0,
        category="strong_match",
        requested_by_user_id=ben,
        created_at=_ago(4),
    )
    return campaign, application, {"ana": ana, "ben": ben}


# ── What it lists ─────────────────────────────────────────────
async def test_the_log_lists_every_score_and_action_newest_first(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    campaign, application, _ = await _story(db_session)

    log = await _log(client)

    assert (log["total"], log["page"], log["page_size"]) == (7, 1, 20)
    assert [_line(e) for e in log["items"]] == [
        ("score", "Ben", None, None),
        ("rescore_requested", "Ben", None, None),
        ("category_changed", "Ben", None, "moderate_match"),
        ("stage_changed", "Ben", "rejected_manual", "screened"),
        ("stage_changed", "Ana", "screened", "rejected_manual"),
        ("flag_dismissed", "Ana", None, None),
        ("score", None, None, None),  # the upload's: the AI's, nobody asked
    ]
    for entry in log["items"]:
        assert entry["application"] == {
            "id": str(application.id),
            "campaign": {"id": str(campaign.id), "title": "Backend Engineer", "status": "active"},
            "person": {
                "id": str(application.person_id),
                "name": "Ada Lovelace",
                "email": entry["application"]["person"]["email"],
                "current_role": entry["application"]["person"]["current_role"],
                "identity_hidden": False,
            },
        }


async def test_a_not_a_fit_shows_its_reason_note_and_must_haves_and_that_it_went_against_the_ai(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    await _story(db_session)

    entries = (await _log(client, kind="stage_changed"))["items"]
    restored, rejected = entries

    assert {k: rejected[k] for k in rejected if k not in ("id", "occurred_at", "application")} == {
        "kind": "stage_changed",
        "actor": rejected["actor"] | {"name": "Ana"},
        "from_value": "screened",
        "to_value": "rejected_manual",
        "ai_category": "strong_match",
        "decision": True,
        "against_ai": True,
        "reason": "missing_must_have",
        "note": "No production Kubernetes.",
        "must_haves": [{"id": "m2", "text": "Kubernetes"}],
        "brief_version": 1,
        "flags": [],
        "agent_run_id": None,
        "assessment": None,
    }
    assert rejected["id"].startswith("event:")
    # Restoring from not a fit is recorded, and is not a decision.
    assert (restored["decision"], restored["against_ai"], restored["reason"]) == (
        False,
        False,
        None,
    )


async def test_a_score_shows_its_verdicts_evidence_versions_and_tokens(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    await _story(db_session)

    rescored, uploaded = (await _log(client, kind="score"))["items"]
    assessment = uploaded["assessment"]

    assert uploaded["actor"] is None and rescored["actor"]["name"] == "Ben"
    assert uploaded["id"] == f"score:{assessment['id']}"
    assert {
        k: assessment[k]
        for k in (
            "score",
            "category",
            "brief_version",
            "stale",
            "model",
            "prompt_version",
            "quotes",
            "quotes_dropped",
            "input_tokens",
            "output_tokens",
        )
    } == {
        "score": 81.0,
        "category": "strong_match",
        "brief_version": 1,
        "stale": False,
        "model": "fake",
        "prompt_version": "assess_candidate/1",
        "quotes": 2,
        "quotes_dropped": 1,
        "input_tokens": 1200,
        "output_tokens": 300,
    }
    met = next(r for r in assessment["requirements"] if r["id"] == "m1")
    assert met["evidence"][0]["quote"] == "Built payment APIs in Python."
    # Fields of actions are empty on a score.
    assert (uploaded["decision"], uploaded["reason"], uploaded["must_haves"]) == (False, None, [])


async def test_dismissed_flags_and_the_agents_apply_show_their_details(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    _, application, people = await _story(db_session)
    run_id = uuid.uuid4()
    await _event(
        db_session,
        application,
        "stage_changed",
        people["ana"],
        _ago(1),
        from_value=None,
        to_value="sourced",
        detail={"run_id": str(run_id)},
    )

    sourced = (await _log(client, kind="stage_changed"))["items"][0]
    (dismissed,) = (await _log(client, kind="flag_dismissed"))["items"]

    assert (sourced["to_value"], sourced["agent_run_id"], sourced["decision"]) == (
        "sourced",
        str(run_id),
        False,
    )
    assert (dismissed["flags"], dismissed["note"]) == (
        ["hidden_text"],
        "White text was the template's.",
    )


async def test_who_acted_is_named_only_for_members_of_the_agency(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """The ``client`` fixture's stand-in owner has no user row (``tests/principals.py``), like
    someone who is no longer a member: their actions keep their id, with no name."""
    campaign = await make_campaign(db_session)
    await _brief(db_session, campaign)
    application = await make_candidate(db_session, campaign, category="weak_match")
    resp = await client.patch(
        f"{V2}/applications/{application.id}",
        json={"pipeline_stage": "phone_call"},
    )
    assert resp.status_code == 200, resp.text

    (entry,) = (await _log(client))["items"]

    assert entry["actor"] == {"id": str(STAND_IN_USER_ID), "name": None}
    assert (entry["decision"], entry["against_ai"]) == (True, True)  # a weak match moved on


async def test_someone_of_another_agency_is_not_named(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    northbank = await identity.create_agency(db_session, "Northbank Talent")
    outsider = await identity.ensure_user(
        db_session, "out@log.example", display_name="Outsider", password="a-long-test-password-1"
    )
    await identity.ensure_membership(db_session, northbank.id, outsider.id, Role.owner)
    application = await make_candidate(db_session, await make_campaign(db_session))
    await _event(db_session, application, "rescore_requested", outsider.id, _ago(1))

    (entry,) = (await _log(client))["items"]

    assert entry["actor"] == {"id": str(outsider.id), "name": None}


async def test_moving_a_weak_match_back_is_not_a_decision(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """Back from technical to a phone call: the stage is a committed one and the AI said weak,
    but moving back decides nothing (§9.4), so it isn't against the AI either."""
    application = await make_candidate(db_session, await make_campaign(db_session))
    ana = await _member(db_session, "Ana")
    await _event(
        db_session,
        application,
        "stage_changed",
        ana,
        _ago(1),
        from_value="technical",
        to_value="phone_call",
        ai_category="weak_match",
    )

    (entry,) = (await _log(client))["items"]

    assert (entry["decision"], entry["against_ai"]) == (False, False)
    assert (await _log(client))["disagreement"]["current"]["decisions"] == 0


# ── Filters and pages ─────────────────────────────────────────
async def test_the_log_filters_by_campaign_application_kind_and_days(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    campaign, application, people = await _story(db_session)
    other = await make_candidate(db_session, campaign, name="Grace Hopper")
    elsewhere = await make_candidate(db_session, await make_campaign(db_session, title="Other"))
    await _event(db_session, other, "rescore_requested", people["ana"], _ago(3))
    await _event(db_session, elsewhere, "rescore_requested", people["ana"], _ago(2))
    await _event(db_session, elsewhere, "rescore_requested", people["ana"], NOW - timedelta(days=3))

    assert (await _log(client))["total"] == 10
    assert (await _log(client, campaign_id=str(campaign.id)))["total"] == 8
    assert (await _log(client, application_id=str(application.id)))["total"] == 7
    assert (await _log(client, application_id=str(uuid.uuid4())))["total"] == 0
    kinds = await _log(client, kind=["category_changed", "flag_dismissed"])
    assert [e["kind"] for e in kinds["items"]] == ["category_changed", "flag_dismissed"]
    rescores = await _log(client, kind="rescore_requested", campaign_id=str(campaign.id))
    assert rescores["total"] == 2
    # Days are whole UTC days, both included.
    day = (NOW - timedelta(days=3)).date()
    assert (await _log(client, since=str(day), until=str(day)))["total"] == 1
    assert (await _log(client, until=str(day - timedelta(days=1))))["total"] == 0
    assert (await _log(client, since=str(day + timedelta(days=1))))["total"] == 9


async def test_a_timeline_reads_oldest_first_and_pages_keep_their_order(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    _, application, _ = await _story(db_session)
    timeline = await _log(client, application_id=str(application.id), oldest_first="true")
    newest = (await _log(client))["items"]

    assert [e["id"] for e in timeline["items"]] == [e["id"] for e in reversed(newest)]
    first = await _log(client, page_size=3)
    second = await _log(client, page_size=3, page=2)
    third = await _log(client, page_size=3, page=3)
    assert [e["id"] for e in first["items"] + second["items"] + third["items"]] == [
        e["id"] for e in newest
    ]
    assert (first["total"], len(third["items"])) == (7, 1)


async def test_a_start_after_the_end_is_refused(client: AsyncClient) -> None:
    resp = await client.get(LOG, params={"since": "2026-12-02", "until": "2026-12-01"})

    assert resp.status_code == 422, resp.text
    (error,) = resp.json()["errors"]
    assert "since" in str(error["loc"]) and error["msg"] == "The start date is after the end date"


async def test_an_unknown_kind_is_refused(client: AsyncClient) -> None:
    resp = await client.get(LOG, params={"kind": "deleted"})

    assert resp.status_code == 422


# ── The disagreement summary ──────────────────────────────────
async def test_the_log_says_how_often_people_went_against_the_ai(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    campaign, application, people = await _story(db_session)  # one decision, against the AI
    other = await make_candidate(
        db_session, await make_campaign(db_session, title="Other"), category="strong_match"
    )
    await _event(
        db_session,
        other,
        "stage_changed",
        people["ana"],
        _ago(2),
        from_value="screened",
        to_value="phone_call",
        ai_category="strong_match",
    )
    await _event(
        db_session,
        application,
        "stage_changed",
        people["ana"],
        NOW - timedelta(days=40),
        from_value="screened",
        to_value="offer",
        ai_category="weak_match",
    )

    agency = (await _log(client))["disagreement"]
    one = (await _log(client, campaign_id=str(campaign.id), kind="score"))["disagreement"]

    current, previous = agency["current"], agency["previous"]
    assert (current["decisions"], current["disagreements"], current["share"]) == (2, 1, 0.5)
    assert (previous["decisions"], previous["disagreements"], previous["share"]) == (1, 1, 1.0)
    assert current["since"] == previous["until"]
    since, until = (datetime.fromisoformat(current[k]) for k in ("since", "until"))
    assert until - since == timedelta(days=30) and abs(until - NOW) < timedelta(minutes=5)
    # A campaign's own; the other filters (here, kind) don't apply to it.
    assert (one["current"]["decisions"], one["current"]["disagreements"]) == (1, 1)
    assert (one["previous"]["decisions"], one["previous"]["share"]) == (1, 1.0)


async def test_with_no_decision_the_share_is_null(client: AsyncClient) -> None:
    log = await _log(client)

    assert (log["total"], log["items"]) == (0, [])
    assert log["disagreement"]["current"] | {"since": None, "until": None} == {
        "since": None,
        "until": None,
        "decisions": 0,
        "disagreements": 0,
        "share": None,
    }


# ── No N+1 ────────────────────────────────────────────────────
async def test_a_page_is_a_fixed_number_of_queries(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    async def statements() -> int:
        db_session.expire_all()
        with counting_statements(db_session) as seen:
            await _log(client, page_size=100)
        return len(seen)

    await _story(db_session)
    few = await statements()
    for _ in range(5):
        await _story(db_session)
    assert await statements() == few
