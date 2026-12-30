"""Row-level security (EPIC-02 spec §6.2, §11.2; ADR 0009): the database itself refuses another
agency's rows, whatever the code forgets.

- ``test_catalogue_*``: every table not on the global allowlist has RLS enabled and forced, the
  ``tenant_isolation`` and ``maintenance`` policies, and the grants of spec §6.2; the app role is
  neither a superuser nor ``BYPASSRLS`` and owns nothing.
- ``test_unbound_session_sees_nothing``: a session with no agency reads no row of any tenant
  table and can insert none.
- ``test_forgotten_filter_is_contained``: the backstop. Queries with **no** agency filter on a
  session bound to agency A return, change and delete only A's rows, and a row of B is refused.
- ``test_tenant_does_not_leak_across_pool_checkouts``: a pooled connection carries no agency into
  its next checkout, and the development guard catches one that does.

Every test runs as ``hireflow_app`` (``tests/postgres.py``), like the whole suite. Two agencies'
rows sit in every tenant table: the default agency's through ``db_session``, the other's through
a session bound to it (``other_agency.db``), on the same rolled-back connection.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime

import pytest
from sqlalchemy import Engine, TextClause, create_engine, delete, func, select, text, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from app.modules.agents.models import AgentDecision, AgentRun, AgentStep, AgentSuggestion
from app.modules.agents.tables import CHECKPOINT_DATA_TABLES
from app.modules.hiring.models import (
    Application,
    ApplicationAssessment,
    ApplicationEvent,
    Campaign,
    CampaignBrief,
    Client,
)
from app.modules.ingestion.models import AiUsageDaily, Resume, ResumeIntegrity
from app.modules.talent.models import (
    IdentityConflict,
    Person,
    PersonIdentifier,
    PersonResume,
    ProfileChunk,
)
from app.platform import rls
from app.platform.config import settings
from app.platform.tenancy import (
    TenantLeak,
    bind,
    guard_pool_checkouts,
)
from tests import postgres
from tests.default_agency import DEFAULT_AGENCY_ID, DEFAULT_CLIENT_ID
from tests.factories import make_campaign, make_candidate, make_resume
from tests.tenancy.conftest import OtherAgency, SessionFor

TENANT_MODELS = (
    Client,
    Campaign,
    CampaignBrief,
    Application,
    ApplicationAssessment,
    ApplicationEvent,
    Person,
    PersonIdentifier,
    IdentityConflict,
    PersonResume,
    ProfileChunk,
    Resume,
    ResumeIntegrity,
    AiUsageDaily,
    AgentRun,
    AgentSuggestion,
    AgentDecision,
    AgentStep,
)
T0 = datetime(2026, 11, 24, 9, 0, tzinfo=UTC)
INSUFFICIENT_PRIVILEGE = "42501"  # "new row violates row-level security policy"


@dataclass(frozen=True)
class Rows:
    """One agency's rows: at least one in every tenant table."""

    agency_id: uuid.UUID
    campaign_id: uuid.UUID
    application_id: uuid.UUID
    person_id: uuid.UUID


async def _populate(db: AsyncSession, client_id: uuid.UUID, name: str) -> Rows:
    """A campaign, two processed resumes with their People and Applications, an identifier, a
    conflict and the resolutions, all in ``db``'s agency (through ``db``)."""
    campaign = await make_campaign(db, title=f"{name}'s campaign", client_id=client_id)
    first = await make_candidate(db, campaign, name=f"{name} One", email=f"one@{name}.example")
    second = await make_candidate(
        db,
        campaign,
        resume=await make_resume(db, campaign, original_filename=f"{name}_two.pdf"),
        name=f"{name} Two",
    )
    agency_id = campaign.agency_id
    db.add_all(
        [
            PersonIdentifier(
                agency_id=agency_id,
                person_id=first.person_id,
                kind="email",
                value_normalized=f"one@{name}.example",
                raw_value=f"one@{name}.example",
            ),
            IdentityConflict(
                agency_id=agency_id,
                resume_id=second.resume_id,
                chosen_person_id=second.person_id,
                conflicting_person_id=first.person_id,
                reason="test",
            ),
            *(
                PersonResume(
                    agency_id=agency_id,
                    resume_id=application.resume_id,
                    person_id=application.person_id,
                    uploaded_at=T0,
                    matched_existing=False,
                )
                for application in (first, second)
            ),
            # A search chunk whose words name the agency (E6-02).
            ProfileChunk(
                agency_id=agency_id,
                person_id=first.person_id,
                source_resume_id=first.resume_id,
                section="skills",
                ordinal=0,
                label="Skills",
                text=f"Skills: {name}lang.",
                search_text=f"Skills: {name}lang.",
                terms=f"{name}lang",
                embedding=[1.0] + [0.0] * 767,
                embedding_model="fake-hash@768",
                content_hash=b"\x00" * 32,
                verbatim=False,
            ),
            # What indexing used that day (E6-03).
            AiUsageDaily(
                agency_id=agency_id,
                day=T0.date(),
                model="fake-hash",
                embedding_tokens=10,
                requests=1,
            ),
        ]
    )
    await db.flush()
    # The campaign's brief (E7-02).
    brief_id = uuid.uuid4()
    db.add(
        CampaignBrief(
            id=brief_id,
            agency_id=agency_id,
            campaign_id=campaign.id,
            version=1,
            brief={"role": campaign.role},
            source_hash="hash",
            model="fake",
        )
    )
    await db.flush()
    # An assessment of the first application against it, and an event on it (E7-03).
    db.add_all(
        [
            ApplicationAssessment(
                agency_id=agency_id,
                application_id=first.id,
                resume_id=first.resume_id,
                brief_id=brief_id,
                score=70.0,
                category="moderate_match",
                verdicts=[],
                model="fake",
            ),
            ApplicationEvent(
                agency_id=agency_id,
                application_id=first.id,
                kind="rescore_requested",
                actor_user_id=uuid.uuid4(),
            ),
        ]
    )
    await db.flush()
    # The first resume's integrity check, flagged with text that names the agency (E7-04).
    db.add(
        ResumeIntegrity(
            agency_id=agency_id,
            resume_id=first.resume_id,
            checked=True,
            flags=[
                {"kind": "hidden_text", "excerpts": [{"text": name, "page": 1, "hidden": True}]}
            ],
            hidden_text=name,
        )
    )
    await db.flush()
    # An agent run with a suggestion, a decision on it and a step (E8-02).
    run_id, suggestion_id = uuid.uuid4(), uuid.uuid4()
    db.add(
        AgentRun(
            id=run_id,
            agency_id=agency_id,
            campaign_id=campaign.id,
            kind="rediscovery",
            status="awaiting_approval",
            thread_id=f"{agency_id}:{run_id}",
            started_by_user_id=uuid.uuid4(),
        )
    )
    await db.flush()
    db.add(
        AgentSuggestion(
            id=suggestion_id,
            agency_id=agency_id,
            run_id=run_id,
            person_id=first.person_id,
            rank=1,
            status="approved",
        )
    )
    await db.flush()
    db.add_all(
        [
            AgentDecision(
                agency_id=agency_id,
                run_id=run_id,
                suggestion_id=suggestion_id,
                decision="approve",
                decided_by_user_id=uuid.uuid4(),
            ),
            AgentStep(
                agency_id=agency_id, run_id=run_id, seq=1, node="find", status="ok", started_at=T0
            ),
        ]
    )
    await db.flush()
    return Rows(agency_id, campaign.id, first.id, first.person_id)


@pytest.fixture
async def two_agencies(db_session: AsyncSession, other_agency: OtherAgency) -> tuple[Rows, Rows]:
    mine = await _populate(db_session, client_id=DEFAULT_CLIENT_ID, name="mine")
    theirs = await _populate(other_agency.db, client_id=other_agency.client_id, name="theirs")
    return mine, theirs


async def _agencies_in(db: AsyncSession, model: type) -> list[uuid.UUID]:
    return list(await db.scalars(select(model.agency_id)))  # type: ignore[attr-defined]


# ── The catalogue ─────────────────────────────────────────────
@pytest.fixture
def owner_connection() -> Iterator[Engine]:
    engine = create_engine(settings.migration_database_url)
    try:
        yield engine
    finally:
        engine.dispose()


def test_catalogue_matches_the_spec(owner_connection: Engine) -> None:
    """The whole check (also ``python -m app.devtools.check_rls`` and the CI migrations job)."""
    with owner_connection.connect() as conn:
        assert rls.catalogue_problems(conn) == []


def test_catalogue_every_tenant_table_is_forced_with_both_policies(
    owner_connection: Engine,
) -> None:
    """The same, spelled out, so a regression in ``catalogue_problems`` cannot hide one."""
    with owner_connection.connect() as conn:
        tables = rls.tenant_tables(conn)
        # The models' tables (agents' since E8-02), and LangGraph's checkpoint tables, which have
        # none (E8-01).
        expected = [model.__tablename__ for model in TENANT_MODELS] + list(CHECKPOINT_DATA_TABLES)
        assert tables == sorted(expected)
        flags = dict(
            conn.execute(
                text(
                    "SELECT relname, relrowsecurity AND relforcerowsecurity FROM pg_class "
                    "WHERE relnamespace = 'public'::regnamespace AND relkind = 'r'"
                )
            )
            .tuples()
            .all()
        )
        policies = {
            (table, name): roles
            for table, name, roles in conn.execute(
                text("SELECT tablename, policyname, roles::text[] FROM pg_policies")
            ).tuples()
        }
    for table in tables:
        assert flags[table], table
        assert policies[(table, "tenant_isolation")] == ["hireflow_app"], table
        assert policies[(table, "maintenance")] == ["hireflow_owner"], table
    for table in rls.GLOBAL_TABLES:
        assert not flags.get(table, False), table  # (E2-05's may not exist yet)


async def test_catalogue_the_app_role_is_restricted(db_session: AsyncSession) -> None:
    """The suite's own connection: the app role, not a superuser, no BYPASSRLS, owns nothing."""
    role, superuser, bypassrls = (
        await db_session.execute(
            text(
                "SELECT rolname, rolsuper, rolbypassrls FROM pg_roles WHERE rolname = current_user"
            )
        )
    ).one()
    assert (role, superuser, bypassrls) == ("hireflow_app", False, False)
    owned = await db_session.scalar(
        text("SELECT count(*) FROM pg_class WHERE relowner = 'hireflow_app'::regrole")
    )
    assert owned == 0
    grants = (
        await db_session.execute(
            text(
                "SELECT has_table_privilege('campaigns', 'TRUNCATE'), "
                "has_table_privilege('alembic_version', 'SELECT'), "
                "has_table_privilege('agencies', 'SELECT')"
            )
        )
    ).one()
    assert tuple(grants) == (False, False, True)


def test_catalogue_problems_are_reported(owner_connection: Engine) -> None:
    """``catalogue_problems`` notices a table that left RLS, in a transaction rolled back."""
    with owner_connection.connect() as conn, conn.begin() as tx:
        conn.execute(text("ALTER TABLE campaigns NO FORCE ROW LEVEL SECURITY"))
        conn.execute(text("DROP POLICY tenant_isolation ON people"))
        conn.execute(text("GRANT TRUNCATE ON resumes TO hireflow_app"))
        conn.execute(text("CREATE TABLE stray (id int)"))
        problems = rls.catalogue_problems(conn)
        tx.rollback()
    assert problems == [
        "campaigns: row-level security is not enabled and forced",
        "people: no tenant_isolation policy",
        "stray: row-level security is not enabled and forced",
        "stray: no tenant_isolation policy",
        "stray: no maintenance policy",
        "resumes: hireflow_app has ['DELETE', 'INSERT', 'SELECT', 'TRUNCATE', 'UPDATE'], "
        "expected ['DELETE', 'INSERT', 'SELECT', 'UPDATE']",
    ]


# ── No tenant: nothing ────────────────────────────────────────
async def test_unbound_session_sees_nothing(
    two_agencies: tuple[Rows, Rows], session_for: SessionFor
) -> None:
    mine, _ = two_agencies
    unbound = session_for(None)
    for model in TENANT_MODELS:
        count = await unbound.scalar(select(func.count()).select_from(model))
        assert count == 0, model.__tablename__

    # ...and writes nothing: no insert passes WITH CHECK, whatever agency it names.
    for model in TENANT_MODELS:
        with pytest.raises(DBAPIError) as raised:
            async with unbound.begin_nested():
                await unbound.execute(
                    text(f"INSERT INTO {model.__tablename__} (agency_id) VALUES (:agency)"),
                    {"agency": mine.agency_id},
                )
        assert raised.value.orig is not None
        assert getattr(raised.value.orig, "sqlstate", None) == INSUFFICIENT_PRIVILEGE
    result = await unbound.execute(update(Campaign).values(title="changed"))
    assert result.rowcount == 0  # type: ignore[attr-defined]


# ── The backstop ──────────────────────────────────────────────
async def test_forgotten_filter_is_contained(
    db_session: AsyncSession, two_agencies: tuple[Rows, Rows], other_agency: OtherAgency
) -> None:
    mine, theirs = two_agencies

    # select(Model) with no WHERE: only the bound agency's rows, in every tenant table.
    for model in TENANT_MODELS:
        agencies = await _agencies_in(db_session, model)
        assert agencies, model.__tablename__
        assert set(agencies) == {DEFAULT_AGENCY_ID}, model.__tablename__

    # A real repository query (talent.repository.search_people) with its tenant_filter left
    # out: the search matches both agencies' names, the identifier EXISTS too.
    from app.modules.talent.repository import _search_clause

    clause = _search_clause("One")
    total = await db_session.scalar(select(func.count(Person.id)).where(clause))
    people = (
        await db_session.scalars(
            select(Person).where(clause).order_by(Person.updated_at.desc(), Person.id)
        )
    ).all()
    assert total == 1
    assert [p.id for p in people] == [mine.person_id]

    # UPDATE and DELETE with no WHERE: only the bound agency's rows.
    their_campaigns = await other_agency.db.scalar(select(func.count()).select_from(Campaign))
    changed = await db_session.execute(update(Campaign).values(title="renamed"))
    assert changed.rowcount == 1  # type: ignore[attr-defined]
    deleted = await db_session.execute(delete(Application))
    assert deleted.rowcount == 2  # type: ignore[attr-defined]
    other_agency.db.expire_all()
    titles = set(await other_agency.db.scalars(select(Campaign.title)))
    assert titles == {"theirs's campaign"}
    assert await other_agency.db.scalar(select(func.count()).select_from(Campaign)) == (
        their_campaigns
    )
    assert await other_agency.db.get(Application, theirs.application_id) is not None

    # A row naming another agency is refused (WITH CHECK), by insert and by update.
    for statement in (
        insert_campaign_of(theirs.agency_id, other_agency.client_id),
        text("UPDATE people SET agency_id = :theirs"),
    ):
        with pytest.raises(DBAPIError) as raised:
            async with db_session.begin_nested():
                await db_session.execute(statement, {"theirs": theirs.agency_id})
        assert getattr(raised.value.orig, "sqlstate", None) == INSUFFICIENT_PRIVILEGE

    # By id, another agency's row does not exist.
    assert await db_session.get(Campaign, theirs.campaign_id) is None
    assert await db_session.get(Person, theirs.person_id) is None

    # Search (E6-02): their chunk's own term, by words or by its vector, finds none of their
    # People; the same queries in their agency do.
    words = text(
        "SELECT person_id FROM profile_chunks "
        "WHERE tsv @@ websearch_to_tsquery('simple', 'theirslang')"
    )
    nearest = text(
        "SELECT person_id FROM profile_chunks "
        "ORDER BY embedding <=> CAST(:v AS halfvec(768)) LIMIT 5"
    )
    vector = {"v": "[" + ",".join(["1"] + ["0"] * 767) + "]"}
    assert (await db_session.scalars(words)).all() == []
    assert set((await db_session.scalars(nearest, vector)).all()) <= {mine.person_id}
    assert (await other_agency.db.scalars(words)).all() == [theirs.person_id]
    assert (await other_agency.db.scalars(nearest, vector)).all() == [theirs.person_id]


async def test_the_talent_search_finds_only_its_agencys_people(
    db_session: AsyncSession, other_agency: OtherAgency
) -> None:
    """E6-04: two agencies hold the same profile; each one's hybrid search, with the profile's
    exact words and vector, finds its own Person and never the other's."""
    from app.modules.ai.fake import FakeAIService
    from app.modules.talent import service as talent
    from tests.talent.indexing import MODEL, index, profile

    same = profile("Sam Same", ["Zanzibar"], "Zanzibar ledger reconciliation at scale.")
    mine = await index(db_session, DEFAULT_AGENCY_ID, same)
    theirs = await index(other_agency.db, other_agency.agency_id, same)
    query = "Zanzibar ledger reconciliation"
    vector = FakeAIService().embed_query(query).values

    for db, expected in ((db_session, mine.id), (other_agency.db, theirs.id)):
        hits = await talent.search(db, query, vector, model=MODEL, k=50)
        assert [hit.person.id for hit in hits] == [expected]


def insert_campaign_of(agency_id: uuid.UUID, client_id: uuid.UUID) -> TextClause:
    return text(
        "INSERT INTO campaigns (id, title, role, required_skills, status, agency_id, client_id) "
        f"VALUES ('{uuid.uuid4()}', 'x', 'x', '[]', 'active', :theirs, '{client_id}')"
    )


# ── Pooled connections ────────────────────────────────────────
@pytest.fixture
def one_connection_pool() -> Iterator[Engine]:
    """The workers' kind of engine with a one-connection pool and the development guard."""
    engine = create_engine(settings.SYNC_DATABASE_URL, pool_size=1, max_overflow=0)
    guard_pool_checkouts(engine)
    try:
        yield engine
    finally:
        engine.dispose()


SETTING = text("SELECT pg_backend_pid(), current_setting('app.agency_id', true)")


def test_tenant_does_not_leak_across_pool_checkouts(one_connection_pool: Engine) -> None:
    clients = select(func.count()).select_from(Client)
    with Session(one_connection_pool) as bound:
        bind(bound, DEFAULT_AGENCY_ID)
        pid, setting = bound.execute(SETTING).one()
        assert setting == str(DEFAULT_AGENCY_ID)
        assert bound.scalar(clients) >= 1  # the default client (E2-01)
        bound.commit()
        # A session that commits and goes on: its next transaction has the agency again.
        assert bound.execute(SETTING).one() == (pid, str(DEFAULT_AGENCY_ID))
        assert bound.scalar(clients) >= 1

    with Session(one_connection_pool) as unbound:  # the same connection, checked out again
        assert unbound.execute(SETTING).one() == (pid, "")
        assert unbound.scalar(clients) == 0


def test_the_development_guard_catches_a_session_level_setting(
    one_connection_pool: Engine,
) -> None:
    with one_connection_pool.connect() as conn:
        # What the code must never do (a CI check rejects it in app code): survives the commit.
        conn.exec_driver_sql(f"SELECT set_config('app.agency_id', '{DEFAULT_AGENCY_ID}', false)")
        conn.commit()
    with pytest.raises(TenantLeak, match="app.agency_id"):
        one_connection_pool.connect()
    one_connection_pool.dispose()  # drop the poisoned connection


def test_the_app_engines_have_the_guard_in_tests() -> None:
    from app.modules.ingestion import tasks
    from app.platform import database, maintenance

    for engine in (database.engine.sync_engine, tasks.sync_engine, maintenance.owner_engine()):
        names = [listener.__name__ for listener in engine.pool.dispatch.checkout]
        assert "_assert_no_agency" in names, engine


def test_postgres_harness_runs_as_the_app_role() -> None:
    assert settings.DATABASE_URL.startswith("postgresql+asyncpg://hireflow_app:")
    assert settings.SYNC_DATABASE_URL.split("://")[1].startswith("hireflow_app:")
    assert settings.migration_database_url.split("://")[1].startswith("hireflow_owner:")
    assert postgres.APP_ROLE == rls.APP_ROLE and postgres.OWNER_ROLE == rls.OWNER_ROLE
