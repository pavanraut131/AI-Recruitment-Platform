"""Per-agency feature flags and the paid-tier guard (E6-07, spec EPIC-06-08 §10.6, §13).

- ``service.set_features`` (the operator command's use case): turning a flag on is refused for
  an agency that is not a demo one unless ``AI_PAID_TIER`` is true; turning one off always works;
  ``talent_rediscovery`` needs ``semantic_search``; every change is audited, no change writes
  nothing.
- ``service.mark_demo_agency`` (``seed_demo``): marks the agency and turns every flag on,
  idempotently.
- The command end to end on a throwaway database: output and exit codes, and turning search on
  queues the agency's backfill (E6-03).
- ``Me.features``: the active agency's flags, read live with the session, per agency.
- The database's own checks refuse an unknown flag and the agent without search.
"""

from __future__ import annotations

import uuid

import pytest
from httpx import AsyncClient
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.devtools import seed_demo
from app.modules.identity import cli, service
from app.modules.identity.models import Agency, AuditEvent
from app.modules.identity.schemas import Feature, Role
from app.platform.celery_app import INDEX_BACKFILL_TASK
from app.platform.config import settings
from tests import postgres
from tests.default_agency import DEFAULT_AGENCY_ID
from tests.fakes import CeleryRecorder
from tests.identity.conftest import V2, Users, csrf

SEARCH = Feature.semantic_search
AGENT = Feature.talent_rediscovery


async def _agency(db: AsyncSession, slug: str, *, demo: bool = False) -> Agency:
    created = await service.create_agency(db, slug.capitalize(), slug=slug)
    agency = await db.get(Agency, created.id)
    assert agency is not None
    agency.demo = demo
    await db.flush()
    return agency


async def _events(db: AsyncSession, agency_id: uuid.UUID) -> list[dict[str, object]]:
    rows = await db.scalars(
        select(AuditEvent)
        .where(AuditEvent.action == "agency.features_changed", AuditEvent.agency_id == agency_id)
        .order_by(AuditEvent.id)
    )
    return [event.details for event in rows]


@pytest.fixture(autouse=True)
def free_tier(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every test starts on the free tier, whatever the environment says."""
    monkeypatch.setattr(settings, "AI_PAID_TIER", False)


# ── The guard ─────────────────────────────────────────────────
async def test_a_real_agency_is_refused_on_the_free_tier(db_session: AsyncSession) -> None:
    agency = await _agency(db_session, "acme")
    with pytest.raises(service.OperatorError) as refused:
        await service.set_features(db_session, "acme", enable=[SEARCH])
    message = str(refused.value)
    assert message.startswith(
        "refusing to turn on semantic_search for 'acme': it is not a demo agency, and "
        "AI_PAID_TIER is not true."
    )
    assert "set AI_PAID_TIER=true" in message
    await db_session.refresh(agency)
    assert agency.features == []
    assert await _events(db_session, agency.id) == []


async def test_a_real_agency_with_a_paid_key(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    agency = await _agency(db_session, "acme")
    monkeypatch.setattr(settings, "AI_PAID_TIER", True)
    change = await service.set_features(db_session, "acme", enable=[AGENT, SEARCH])
    assert change.enabled == [SEARCH, AGENT] and change.disabled == []
    await db_session.refresh(agency)
    assert agency.features == ["semantic_search", "talent_rediscovery"]  # in Feature's order
    assert await _events(db_session, agency.id) == [
        {"enabled": ["semantic_search", "talent_rediscovery"], "disabled": [], "by": "operator"}
    ]


async def test_a_demo_agency_needs_no_paid_key(db_session: AsyncSession) -> None:
    agency = await _agency(db_session, "demo", demo=True)
    change = await service.set_features(db_session, "demo", enable=[SEARCH])
    assert change.enabled == [SEARCH]
    await db_session.refresh(agency)
    assert agency.features == ["semantic_search"]


async def test_turning_off_is_always_allowed(db_session: AsyncSession) -> None:
    agency = await _agency(db_session, "acme")
    agency.features = ["semantic_search", "talent_rediscovery"]  # on while the key was paid
    await db_session.flush()
    change = await service.set_features(db_session, "acme", disable=[AGENT, SEARCH])
    assert change.disabled == [SEARCH, AGENT] and change.enabled == []
    await db_session.refresh(agency)
    assert agency.features == []
    # Re-enabling is a new "on": refused again on the free tier.
    with pytest.raises(service.OperatorError, match="not a demo agency"):
        await service.set_features(db_session, "acme", enable=[SEARCH])


async def test_an_unchanged_flag_is_no_change(db_session: AsyncSession) -> None:
    agency = await _agency(db_session, "acme")
    agency.features = ["semantic_search"]
    await db_session.flush()
    # Already on: not "turning it on", so the free tier does not matter; nothing is written.
    change = await service.set_features(db_session, "acme", enable=[SEARCH])
    assert change.enabled == [] and change.after == {SEARCH}
    shown = await service.set_features(db_session, "acme")
    assert shown.before == shown.after == {SEARCH}
    assert await _events(db_session, agency.id) == []


async def test_the_agent_needs_search(db_session: AsyncSession) -> None:
    agency = await _agency(db_session, "demo", demo=True)
    with pytest.raises(service.OperatorError) as refused:
        await service.set_features(db_session, "demo", enable=[AGENT])
    assert str(refused.value) == (
        "talent_rediscovery needs semantic_search: enable both, or disable talent_rediscovery too"
    )
    await service.set_features(db_session, "demo", enable=[SEARCH, AGENT])
    with pytest.raises(service.OperatorError, match="talent_rediscovery needs semantic_search"):
        await service.set_features(db_session, "demo", disable=[SEARCH])
    change = await service.set_features(db_session, "demo", disable=[SEARCH, AGENT])
    assert change.after == frozenset()
    await db_session.refresh(agency)
    assert agency.features == []


async def test_refusals_for_the_arguments(db_session: AsyncSession) -> None:
    await _agency(db_session, "demo", demo=True)
    with pytest.raises(service.OperatorError, match="no agency with the slug 'nope'"):
        await service.set_features(db_session, "nope", enable=[SEARCH])
    with pytest.raises(service.OperatorError, match="semantic_search: both enabled and disabled"):
        await service.set_features(db_session, "demo", enable=[SEARCH], disable=[SEARCH])


async def test_mark_demo_agency_turns_everything_on_once(db_session: AsyncSession) -> None:
    agency = await _agency(db_session, "northbank-demo")
    first = await service.mark_demo_agency(db_session, agency.id)
    assert first.agency.demo and first.enabled == [SEARCH, AGENT]
    again = await service.mark_demo_agency(db_session, agency.id)
    assert again.enabled == [] and again.after == {SEARCH, AGENT}
    marked = await db_session.scalars(
        select(AuditEvent).where(
            AuditEvent.action == "agency.marked_demo", AuditEvent.agency_id == agency.id
        )
    )
    assert len(marked.all()) == 1
    assert await _events(db_session, agency.id) == [
        {"enabled": ["semantic_search", "talent_rediscovery"], "disabled": [], "by": "seed"}
    ]
    assert seed_demo.describe_features([first]) == (
        "demo agencies northbank-demo: features semantic_search, talent_rediscovery (turned on now)"
    )
    assert seed_demo.describe_features([again]).endswith("talent_rediscovery")


async def test_the_database_refuses_unknown_flags_and_the_agent_alone(
    db_session: AsyncSession,
) -> None:
    for features in (["semantic_search", "typo"], ["talent_rediscovery"]):
        with pytest.raises(IntegrityError, match="ck_agencies_features"):
            async with db_session.begin_nested():
                await db_session.execute(
                    text("UPDATE agencies SET features = :f WHERE id = :id"),
                    {"f": features, "id": DEFAULT_AGENCY_ID},
                )


# ── The command ───────────────────────────────────────────────
def test_the_features_command_end_to_end(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    celery_calls: CeleryRecorder,
) -> None:
    with postgres.throwaway_database("e607_cli") as engine:
        url = engine.url.render_as_string(hide_password=False)
        monkeypatch.setattr(settings, "MIGRATION_DATABASE_URL", url)

        assert cli.main(["features", "--agency", "default"]) == 0
        assert cli.main(["features", "--agency", "default", "--enable", "semantic_search"]) == 1
        out = capsys.readouterr()
        assert out.out == "identity: agency default ('Default agency'): features none\n"
        assert "identity: refusing to turn on semantic_search for 'default'" in out.err

        monkeypatch.setattr(settings, "AI_PAID_TIER", True)
        argv = ["features", "--agency", "default", "--enable"]
        assert cli.main([*argv, "semantic_search", "talent_rediscovery"]) == 0
        assert cli.main(["features", "--agency", "default", "--disable", "semantic_search"]) == 1
        assert cli.main(["features", "--agency", "default", "--disable", "talent_rediscovery"]) == 0
        out = capsys.readouterr()
        assert out.out.splitlines() == [
            "identity: turned on semantic_search, talent_rediscovery for default",
            "identity: agency default ('Default agency'): features semantic_search, "
            "talent_rediscovery",
            "identity: queued the talent-search backfill of default "
            "(ingestion.backfill_agency: its People are indexed in the background)",
            "identity: turned off talent_rediscovery for default",
            "identity: agency default ('Default agency'): features semantic_search",
        ]
        assert "identity: talent_rediscovery needs semantic_search" in out.err
        # Turning search on queued the agency's backfill (E6-03), once: turning the agent off
        # did not.
        assert [(c.task, c.kwargs, c.options) for c in celery_calls.calls] == [
            (INDEX_BACKFILL_TASK, {"agency_id": str(DEFAULT_AGENCY_ID)}, {"queue": "default"})
        ]
        with engine.connect() as conn:
            assert conn.scalar(text("SELECT features FROM agencies")) == ["semantic_search"]

        with pytest.raises(SystemExit):  # argparse: not a known flag
            cli.main(["features", "--agency", "default", "--enable", "typo"])


# ── Me.features ───────────────────────────────────────────────
async def test_me_lists_the_active_agencys_features(
    users: Users, auth_client: AsyncClient, db_session: AsyncSession
) -> None:
    northbank = await users.agency("Northbank Talent")
    await users.user("ada@example.com", {DEFAULT_AGENCY_ID: Role.owner, northbank: Role.viewer})
    me = (await users.login("ada@example.com")).json()
    assert me["active_agency"] is None and me["features"] == []

    await service.mark_demo_agency(db_session, northbank, enable=[SEARCH])
    resp = await auth_client.put(
        f"{V2}/me/active-agency",
        json={"agency_id": str(northbank)},
        headers=csrf(auth_client),
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["features"] == ["semantic_search"]  # a viewer sees them too

    # Read live: a change shows on the next request.
    await service.mark_demo_agency(db_session, northbank)
    assert (await auth_client.get(f"{V2}/me")).json()["features"] == [
        "semantic_search",
        "talent_rediscovery",
    ]
    resp = await auth_client.put(
        f"{V2}/me/active-agency",
        json={"agency_id": str(DEFAULT_AGENCY_ID)},
        headers=csrf(auth_client),
    )
    assert resp.json()["features"] == []
