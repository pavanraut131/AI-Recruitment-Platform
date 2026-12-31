"""``hiring.service.upsert_application`` (E0-16): one application per (campaign, person), the
newer resume's scoring wins, the recruiter's fields are never touched. Since E7-03 every score is
also stored as an assessment, and the application points to its current resume's.

Runs on a synchronous ``Session`` (the pipeline's) inside an outer transaction that is rolled
back after each test.
"""

from __future__ import annotations

import dataclasses
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

from app.modules.ai.schemas import CheckedVerdict, JobBrief, Requirement
from app.modules.hiring import service
from app.modules.hiring.models import Application, ApplicationAssessment, Campaign
from tests.assessments import QUOTE, new_assessment
from tests.default_agency import DEFAULT_AGENCY_ID, DEFAULT_CLIENT_ID

T0 = datetime(2026, 10, 1, 9, 0, tzinfo=UTC)
# (score, category, summary): what a scoring leaves on the application.
LOW = (40.0, "weak_match", "Older resume")
HIGH = (85.0, "strong_match", "Newer resume")
Scoring = tuple[float, str, str]


@pytest.fixture
def db() -> Iterator[Session]:
    from app.platform.config import settings
    from app.platform.tenancy import bind
    from tests.default_agency import DEFAULT_AGENCY_ID

    engine = create_engine(settings.SYNC_DATABASE_URL, poolclass=NullPool)
    with engine.connect() as conn:
        outer = conn.begin()
        session = Session(bind=conn, join_transaction_mode="create_savepoint")
        bind(session, DEFAULT_AGENCY_ID)  # the pipeline's sessions are bound (E2-03)
        try:
            yield session
        finally:
            session.close()
            outer.rollback()
    engine.dispose()


@pytest.fixture
def campaign(db: Session) -> Campaign:
    row = Campaign(
        title="Backend",
        role="Backend Engineer",
        required_skills=["Python", "Go"],
        agency_id=DEFAULT_AGENCY_ID,
        client_id=DEFAULT_CLIENT_ID,
    )
    db.add(row)
    db.commit()  # (releases a savepoint only; the outer transaction is rolled back)
    return row


PERSON = uuid.UUID("aaaaaaaa-0000-0000-0000-000000000001")
# Resume ids in a known order, for the tie-break.
SMALL_ID = uuid.UUID("00000000-0000-0000-0000-000000000001")
BIG_ID = uuid.UUID("ffffffff-0000-0000-0000-000000000001")


def upsert(
    db: Session,
    campaign: Campaign,
    resume_id: uuid.UUID,
    uploaded_at: datetime,
    scoring: Scoring,
    application_id: uuid.UUID | None = None,
    person_id: uuid.UUID = PERSON,
) -> Application:
    score, category, summary = scoring
    return service.upsert_application(
        db,
        campaign_id=campaign.id,
        person_id=person_id,
        resume_id=resume_id,
        resume_uploaded_at=uploaded_at,
        assessment=new_assessment(db, campaign.id, resume_id, score=score, category=category),
        summary=summary,
        application_id=application_id,
    )


def count(db: Session) -> int:
    return db.execute(select(func.count()).select_from(Application)).scalar_one()


def scoring_of(app: Application) -> Scoring:
    return (app.score or 0.0, app.category or "", app.summary or "")


def assessments(db: Session) -> list[ApplicationAssessment]:
    return list(db.scalars(select(ApplicationAssessment).order_by(ApplicationAssessment.score)))


def test_creates_the_application_with_the_scoring(db: Session, campaign: Campaign) -> None:
    resume_id = uuid.uuid4()

    app = upsert(db, campaign, resume_id, T0, HIGH)

    assert count(db) == 1
    assert (app.campaign_id, app.person_id, app.resume_id, app.resume_uploaded_at) == (
        campaign.id,
        PERSON,
        resume_id,
        T0,
    )
    assert scoring_of(app) == HIGH
    assert (app.pipeline_stage, app.notes) == (None, None)


def test_a_newer_resume_replaces_the_scoring_and_keeps_the_id(
    db: Session, campaign: Campaign
) -> None:
    first = upsert(db, campaign, uuid.uuid4(), T0, LOW)
    first_id = first.id
    newer = uuid.uuid4()

    app = upsert(db, campaign, newer, T0 + timedelta(days=1), HIGH)

    assert count(db) == 1
    assert app.id == first_id
    assert (app.resume_id, app.resume_uploaded_at) == (newer, T0 + timedelta(days=1))
    assert scoring_of(app) == HIGH


def test_an_older_resume_never_overwrites_a_newer_one(db: Session, campaign: Campaign) -> None:
    newer = uuid.uuid4()
    upsert(db, campaign, newer, T0 + timedelta(days=1), HIGH)

    app = upsert(db, campaign, uuid.uuid4(), T0, LOW)

    assert count(db) == 1
    assert (app.resume_id, app.resume_uploaded_at) == (newer, T0 + timedelta(days=1))
    assert scoring_of(app) == HIGH


@pytest.mark.parametrize("big_first", [False, True])
def test_a_tie_on_upload_time_goes_to_the_larger_resume_id(
    db: Session, campaign: Campaign, big_first: bool
) -> None:
    calls = [(BIG_ID, HIGH), (SMALL_ID, LOW)] if big_first else [(SMALL_ID, LOW), (BIG_ID, HIGH)]

    for resume_id, scoring in calls:
        app = upsert(db, campaign, resume_id, T0, scoring)

    assert (app.resume_id, scoring_of(app)) == (BIG_ID, HIGH)


def test_the_same_resume_again_replaces_the_scoring(db: Session, campaign: Campaign) -> None:
    # A retried pipeline rescored the same resume: the application follows the legacy candidate.
    resume_id = uuid.uuid4()
    upsert(db, campaign, resume_id, T0, LOW)

    app = upsert(db, campaign, resume_id, T0, HIGH)

    assert count(db) == 1
    assert scoring_of(app) == HIGH


def test_recruiter_fields_are_never_overwritten(db: Session, campaign: Campaign) -> None:
    app = upsert(db, campaign, uuid.uuid4(), T0, LOW)
    app.pipeline_stage = "technical"
    app.notes = "Strong system design answers"
    db.flush()

    app = upsert(db, campaign, uuid.uuid4(), T0 + timedelta(days=1), HIGH)

    assert scoring_of(app) == HIGH
    assert (app.pipeline_stage, app.notes) == ("technical", "Strong system design answers")


def test_application_id_is_used_for_a_new_row_only(db: Session, campaign: Campaign) -> None:
    legacy_candidate_id = uuid.uuid4()

    app = upsert(db, campaign, uuid.uuid4(), T0, LOW, application_id=legacy_candidate_id)
    assert app.id == legacy_candidate_id

    other_candidate_id = uuid.uuid4()
    app = upsert(
        db, campaign, uuid.uuid4(), T0 + timedelta(days=1), HIGH, application_id=other_candidate_id
    )
    assert app.id == legacy_candidate_id  # an existing application keeps its id
    assert scoring_of(app) == HIGH
    assert db.get(Application, other_candidate_id) is None


def test_an_application_without_an_upload_time_counts_as_older(
    db: Session, campaign: Campaign
) -> None:
    # A row written before resume_uploaded_at existed (NULL).
    db.add(
        Application(
            agency_id=campaign.agency_id,
            campaign_id=campaign.id,
            person_id=PERSON,
            resume_id=BIG_ID,
            score=LOW[0],
            category=LOW[1],
        )
    )
    db.flush()

    app = upsert(db, campaign, SMALL_ID, T0, HIGH)

    assert (app.resume_id, app.resume_uploaded_at, app.score) == (SMALL_ID, T0, HIGH[0])


def test_applications_are_per_campaign_and_person(db: Session, campaign: Campaign) -> None:
    other = Campaign(
        title="Platform",
        role="SRE",
        required_skills=[],
        agency_id=DEFAULT_AGENCY_ID,
        client_id=DEFAULT_CLIENT_ID,
    )
    db.add(other)
    db.flush()

    upsert(db, campaign, uuid.uuid4(), T0, LOW)
    upsert(db, other, uuid.uuid4(), T0, HIGH)
    upsert(db, campaign, uuid.uuid4(), T0, HIGH, person_id=uuid.uuid4())

    assert count(db) == 3


def test_upload_time_must_be_timezone_aware(db: Session, campaign: Campaign) -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        upsert(db, campaign, uuid.uuid4(), datetime(2026, 10, 1, 9, 0), LOW)


def test_does_not_commit(db: Session, campaign: Campaign) -> None:
    upsert(db, campaign, uuid.uuid4(), T0, LOW)

    db.rollback()

    assert count(db) == 0


# ── Assessments (E7-03) ───────────────────────────────────────
def test_the_score_is_stored_as_an_assessment_the_application_points_to(
    db: Session, campaign: Campaign
) -> None:
    resume_id = uuid.uuid4()

    app = upsert(db, campaign, resume_id, T0, HIGH)

    [row] = assessments(db)
    assert app.assessment_id == row.id
    assert (row.application_id, row.resume_id, row.score, row.category) == (
        app.id,
        resume_id,
        85.0,
        "strong_match",
    )
    assert row.verdicts == [
        {
            "id": "m1",
            "text": "Python",
            "kind": "skill",
            "must_have": True,
            "verdict": "met",
            "evidence": [{"quote": "Python, FastAPI", "label": "Skills", "section": "skills"}],
        }
    ]
    assert (row.quotes, row.quotes_dropped, row.model, row.prompt_version) == (
        1,
        0,
        "fake",
        "assess_candidate/1",
    )
    assert app.score_breakdown == {"must": 1.0, "nice": None, "years": None}


def test_every_judged_requirement_is_stored_and_one_unanswered_is_missing(
    db: Session, campaign: Campaign
) -> None:
    """The model may skip a requirement or answer one twice: the stored verdicts are one per
    judged requirement, in the brief's order, the first answer kept and a skipped one missing,
    as the score counts it (E7-05: the panel lists every must-have)."""
    brief = JobBrief(
        role="Engineer",
        must_haves=[
            Requirement(id="m1", text="Python", kind="skill"),
            Requirement(id="m2", text="Kubernetes", kind="skill"),
            Requirement(id="m3", text="Right to work", kind="credential", searchable=False),
        ],
        nice_to_haves=[Requirement(id="n1", text="Kafka", kind="skill")],
    )
    stored = service.add_brief(db, campaign.id, brief, source_hash="three", model="fake")
    given = [
        CheckedVerdict(
            requirement_id="m2", requirement="Kubernetes", must_have=True, verdict="partial",
            evidence=[QUOTE],
        ),
        CheckedVerdict(
            requirement_id="m2", requirement="Kubernetes", must_have=True, verdict="missing",
        ),
    ]  # fmt: skip
    resume_id = uuid.uuid4()
    assessment = new_assessment(db, campaign.id, resume_id)
    assessment = dataclasses.replace(
        assessment,
        brief=stored,
        checked=assessment.checked.model_copy(update={"verdicts": given}),
    )

    service.upsert_application(
        db,
        campaign_id=campaign.id,
        person_id=PERSON,
        resume_id=resume_id,
        resume_uploaded_at=T0,
        assessment=assessment,
        summary=None,
    )

    [row] = assessments(db)
    assert [(v["id"], v["must_have"], v["verdict"], len(v["evidence"])) for v in row.verdicts] == [
        ("m1", True, "missing", 0),
        ("m2", True, "partial", 1),
        ("n1", False, "missing", 0),
    ]
    assert row.verdicts[0]["text"] == "Python"


def test_an_older_resume_is_kept_as_an_assessment_but_not_pointed_to(
    db: Session, campaign: Campaign
) -> None:
    app = upsert(db, campaign, uuid.uuid4(), T0 + timedelta(days=1), HIGH)
    current = app.assessment_id

    app = upsert(db, campaign, uuid.uuid4(), T0, LOW)

    assert len(assessments(db)) == 2
    assert app.assessment_id == current


def test_a_new_score_clears_an_older_scores_free_text(db: Session, campaign: Campaign) -> None:
    app = upsert(db, campaign, uuid.uuid4(), T0, LOW)
    app.strengths, app.weaknesses, app.recommendation = ["Python"], ["No Go"], "Phone screen"
    db.flush()

    app = upsert(db, campaign, uuid.uuid4(), T0 + timedelta(days=1), HIGH)

    assert (app.strengths, app.weaknesses, app.recommendation) == ([], [], None)


def test_an_assessment_of_another_resume_is_refused(db: Session, campaign: Campaign) -> None:
    with pytest.raises(ValueError, match="another resume"):
        service.upsert_application(
            db,
            campaign_id=campaign.id,
            person_id=PERSON,
            resume_id=uuid.uuid4(),
            resume_uploaded_at=T0,
            assessment=new_assessment(db, campaign.id, uuid.uuid4()),
            summary=None,
        )
