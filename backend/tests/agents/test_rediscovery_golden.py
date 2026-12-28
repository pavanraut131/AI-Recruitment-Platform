"""A whole rediscovery run on the golden set, with the fake provider (E8-04; spec §11.2–11.3).

The 144 golden People (:mod:`app.devtools.golden_data`) are loaded into a throwaway database
the way the pipeline would (``golden_talent.load_in_process``: fake extraction, matching,
chunking, embeddings). A Backend Engineer campaign asking for Go and Kafka then gets a run
through its two tasks, as the worker runs them: its own sessions and checkpointer connection on
that database, as the application role, and **four assessments at once** (``max_concurrency``,
which the other agents tests set to 1 for their single connection).

What must hold whatever the fake's numbers: the run stays within its budgets; every suggestion
has a verified ``met`` and every quote is in its stored chunk; the People suggested have a
must-have among their skills; ranks follow the scores; and the run completes once every
suggestion is decided.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from sqlalchemy import Engine, create_engine, select, update
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import NullPool

from app.devtools import eval_search, golden_data, golden_talent
from app.devtools.golden_data import GoldenSet
from app.modules.agents import checkpointer, rediscovery, tasks
from app.modules.agents.models import AgentDecision, AgentRun, AgentStep, AgentSuggestion
from app.modules.hiring.models import Campaign
from app.modules.identity.models import Agency
from app.modules.talent.models import ProfileChunk
from app.platform.config import settings
from app.platform.tenancy import bind
from tests import postgres
from tests.default_agency import DEFAULT_AGENCY_ID, DEFAULT_CLIENT_ID

AGENCY = DEFAULT_AGENCY_ID
MUST = ("Go", "Kafka")


@pytest.fixture(scope="module")
def golden_db() -> Iterator[tuple[Engine, GoldenSet]]:
    """The golden set in a throwaway database's default agency; the app role's engine."""
    with (
        pytest.MonkeyPatch.context() as patch,
        postgres.throwaway_database("e8_04") as owner,
    ):
        patch.setattr(settings, "AI_PROVIDER", "fake")
        with owner.begin() as connection:
            connection.execute(
                update(Agency).where(Agency.id == AGENCY).values(features=["semantic_search"])
            )
        url = postgres.as_role(owner, postgres.APP_ROLE)
        app = create_engine(url, poolclass=NullPool)

        def open_session() -> Session:
            session = Session(app)
            bind(session, AGENCY)
            return session

        golden = golden_data.build()
        golden_talent.load_in_process(open_session, golden)
        try:
            yield app, golden
        finally:
            app.dispose()


@pytest.fixture
def worker(
    golden_db: tuple[Engine, GoldenSet], monkeypatch: pytest.MonkeyPatch, fake_redis: Any
) -> Iterator[Engine]:
    """The agent tasks on the golden database: their sessions and their checkpointer
    connection (``SYNC_DATABASE_URL``) as the application role; the fake provider."""
    app, _ = golden_db
    monkeypatch.setattr(settings, "AI_PROVIDER", "fake")
    monkeypatch.setattr(
        settings, "SYNC_DATABASE_URL", app.url.render_as_string(hide_password=False)
    )
    # A pool, like the worker's engine: the parallel assessments reuse their connections.
    pooled = create_engine(app.url, pool_size=6, max_overflow=0, pool_pre_ping=True)
    monkeypatch.setattr(tasks, "SyncSession", sessionmaker(bind=pooled, expire_on_commit=False))
    monkeypatch.setattr(rediscovery, "RETRY_INTERVAL", 0.0)
    assert rediscovery.CHECK_CONCURRENCY == 4
    yield app
    pooled.dispose()


def _session(app: Engine) -> Session:
    session = Session(app, expire_on_commit=False)
    bind(session, AGENCY)
    return session


def _task(task: Any, run_id: uuid.UUID) -> str:
    result: str = task.apply(args=(str(run_id),), kwargs={"agency_id": str(AGENCY)}).get()
    return result


def test_a_run_on_the_golden_set_suggests_people_with_verified_evidence(
    worker: Engine, golden_db: tuple[Engine, GoldenSet]
) -> None:
    _, golden = golden_db
    with _session(worker) as db:
        campaign = Campaign(
            id=uuid.uuid4(), agency_id=AGENCY, client_id=DEFAULT_CLIENT_ID,
            title="Go and Kafka", role="Backend Engineer", required_skills=list(MUST),
            description="We run a payments platform on event streams. Redis is a plus.",
            status="active",
        )  # fmt: skip
        run_id = uuid.uuid4()
        db.add(campaign)
        db.add(
            AgentRun(
                id=run_id, agency_id=AGENCY, campaign_id=campaign.id, kind="rediscovery",
                status="queued", thread_id=checkpointer.thread_id(AGENCY, run_id),
                started_by_user_id=uuid.uuid4(),
            )
        )  # fmt: skip
        db.commit()

    try:
        assert _task(tasks.run_rediscovery, run_id) == "waiting"
        _check_the_run(worker, golden, run_id)
        _decide_all(worker, run_id)
        assert _task(tasks.resume_rediscovery, run_id) == "completed"
        with _session(worker) as db:
            done = db.get(AgentRun, run_id)
            assert done is not None and done.status == "completed"
    finally:
        with checkpointer.open_for(AGENCY) as saver:
            saver.delete_thread(checkpointer.thread_id(AGENCY, run_id))


def _check_the_run(app: Engine, golden: GoldenSet, run_id: uuid.UUID) -> None:
    with _session(app) as db:
        run = db.get(AgentRun, run_id)
        assert run is not None
        assert run.status == "awaiting_approval", (run.status, run.error_code)
        # Within the budgets (§7.7).
        assert 1 <= run.rounds <= rediscovery.MAX_ROUNDS
        assert 1 <= run.candidates_checked <= rediscovery.SHORTLIST
        assert 1 <= run.suggestion_count <= rediscovery.MAX_SUGGESTIONS
        assert run.model_calls <= rediscovery.MAX_MODEL_CALLS
        assert run.input_tokens + run.output_tokens <= rediscovery.MAX_TOKENS
        assert run.outreach_template is not None

        found = list(
            db.scalars(
                select(AgentSuggestion)
                .where(AgentSuggestion.run_id == run_id)
                .order_by(AgentSuggestion.rank)
            )
        )
        assert [s.rank for s in found] == list(range(1, len(found) + 1))
        assert len(found) == run.suggestion_count
        scores = [s.must_have_score for s in found]
        assert scores == sorted(scores, reverse=True)

        emails = eval_search.golden_emails(db)
        texts = {str(c.id): c.text for c in db.scalars(select(ProfileChunk))}
        for suggestion in found:
            person = golden.by_email[emails[suggestion.person_id]]
            assert set(MUST) & set(person.skills), person.key
            assert any(v["verdict"] == "met" for v in suggestion.verdicts)
            assert suggestion.outreach_line
            for verdict in suggestion.verdicts:
                for quote in verdict["evidence"]:
                    assert quote["quote"] in texts[quote["chunk_id"]]

        checks = [
            (s.status, s.attempt, s.detail)
            for s in db.scalars(select(AgentStep).where(AgentStep.run_id == run_id))
            if s.node == "check_each"
        ]
        # One step per candidate, each a first attempt that succeeded: the parallel branches
        # do not get in each other's way.
        assert len(checks) == run.candidates_checked, checks
        bad = [c for c in checks if c[0] != "ok" or c[1] != 1]
        assert not bad, bad


def _decide_all(app: Engine, run_id: uuid.UUID) -> None:
    with _session(app) as db:
        for n, suggestion in enumerate(
            db.scalars(select(AgentSuggestion).where(AgentSuggestion.run_id == run_id))
        ):
            decision = "approve" if n == 0 else "skip"
            db.add(
                AgentDecision(
                    agency_id=AGENCY, run_id=run_id, suggestion_id=suggestion.id,
                    decision=decision, decided_by_user_id=uuid.uuid4(),
                )
            )  # fmt: skip
            suggestion.status = "approved" if decision == "approve" else "skipped"
        db.commit()
