"""Arranging and reading rediscovery runs in the agents' tests (E8-02, E8-04).

A run's campaign asks for Go and PostgreSQL (must-haves, the fake brief's required skills) with
Kubernetes as a plus (a nice-to-have from its description). :data:`POOL` is a small talent pool
for it, indexed with the fake provider's embeddings: Ana and Bo have both must-haves in a
sentence (the fake assessor quotes it, so their evidence verifies), Cy has neither. Each has a
processed resume in an earlier campaign, with its PDF stored (:func:`give_resume`): what an
approval copies (E8-05).
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.agents import checkpointer, tasks
from app.modules.agents.models import AgentDecision, AgentRun, AgentStep, AgentSuggestion
from app.modules.hiring.models import Application, Campaign
from app.modules.ingestion.models import Resume, ResumeIntegrity
from app.modules.ingestion.service import resume_storage_key
from app.modules.talent.models import Person, PersonResume
from app.modules.talent.schemas import PersonProfile
from app.platform import storage
from tests.agents.helpers import raw_rows
from tests.default_agency import DEFAULT_AGENCY_ID, DEFAULT_CLIENT_ID
from tests.talent.indexing import index_sync, profile

AGENCY = DEFAULT_AGENCY_ID
Threads = list[tuple[uuid.UUID, uuid.UUID]]

POOL: dict[str, PersonProfile] = {
    "ana": profile(
        "Ana Rediscovery",
        ["Go", "PostgreSQL", "Kubernetes"],
        "Built payment APIs in Go on PostgreSQL for four years.",
    ),
    "bo": profile(
        "Bo Rediscovery",
        ["Go", "PostgreSQL"],
        "Wrote Go services backed by PostgreSQL.",
    ),
    "cy": profile("Cy Rediscovery", ["Java"], "Maintained Java batch jobs."),
}


def make_campaign(db: Session, **values: Any) -> uuid.UUID:
    fields: dict[str, Any] = {
        "title": "Go engineer",
        "role": "Backend Engineer",
        "description": "We build payment APIs. Kubernetes is a plus.",
        "required_skills": ["Go", "PostgreSQL"],
        "status": "active",
        **values,
    }
    campaign = Campaign(id=uuid.uuid4(), agency_id=AGENCY, client_id=DEFAULT_CLIENT_ID, **fields)
    db.add(campaign)
    db.commit()
    return campaign.id


UPLOADED_AT = datetime(2026, 6, 1, 9, 0, tzinfo=UTC)


def index_pool(db: Session) -> dict[str, uuid.UUID]:
    earlier = make_campaign(db, title="Earlier Go engineer", status="closed")
    people = {key: index_sync(db, AGENCY, p).id for key, p in POOL.items()}
    for person_id in people.values():
        give_resume(db, person_id, earlier)
    db.commit()
    return people


def pdf_of(resume_id: uuid.UUID) -> bytes:
    """A stored resume's bytes in the tests: distinct per resume, to tell copies apart."""
    return b"%PDF-1.4 " + str(resume_id).encode()


def give_resume(
    db: Session, person_id: uuid.UUID, campaign_id: uuid.UUID, uploaded_at: datetime = UPLOADED_AT
) -> Resume:
    """A processed resume of the Person in ``campaign_id`` as the pipeline leaves it (snapshot,
    text, ``person_resumes``, the profile's source) with its PDF stored."""
    person = db.get(Person, person_id)
    assert person is not None
    resume_id = uuid.uuid4()
    key = resume_storage_key(AGENCY, campaign_id, resume_id)
    storage.upload_file(pdf_of(resume_id), key)
    resume = Resume(
        id=resume_id,
        agency_id=AGENCY,
        campaign_id=campaign_id,
        original_filename=f"{person.full_name}.pdf",
        file_hash=resume_id.hex * 2,
        storage_path=key,
        file_size_bytes=len(pdf_of(resume_id)),
        status="done",
        uploaded_at=uploaded_at,
        person_id=person_id,
        extracted={"name": person.full_name, "skills": person.skills},
        raw_text=f"{person.full_name}. Skills: {', '.join(person.skills)}.",
    )
    db.add(resume)
    db.add(
        PersonResume(
            agency_id=AGENCY,
            resume_id=resume_id,
            person_id=person_id,
            uploaded_at=uploaded_at,
            matched_existing=False,
        )
    )
    person.latest_resume_id = resume_id
    db.flush()
    db.add(ResumeIntegrity(resume_id=resume_id, agency_id=AGENCY, checked=True))  # E7-04
    db.flush()
    return resume


def apply_to(db: Session, campaign_id: uuid.UUID, person_id: uuid.UUID) -> None:
    db.add(
        Application(agency_id=AGENCY, campaign_id=campaign_id, person_id=person_id,
                    resume_id=uuid.uuid4())
    )  # fmt: skip
    db.commit()


def make_run(
    db: Session, threads: Threads, campaign_id: uuid.UUID, status: str = "queued", **values: Any
) -> AgentRun:
    run_id = uuid.uuid4()
    run = AgentRun(
        id=run_id,
        agency_id=AGENCY,
        campaign_id=campaign_id,
        kind="rediscovery",
        status=status,
        thread_id=checkpointer.thread_id(AGENCY, run_id),
        started_by_user_id=uuid.uuid4(),
        **values,
    )
    db.add(run)
    db.commit()
    threads.append((AGENCY, run_id))
    return run


def start(run: AgentRun, **kwargs: Any) -> str:
    result: str = tasks.run_rediscovery.apply(
        args=(str(run.id),), kwargs={"agency_id": str(AGENCY), **kwargs}
    ).get()
    return result


def resume(run: AgentRun) -> str:
    result: str = tasks.resume_rediscovery.apply(
        args=(str(run.id),), kwargs={"agency_id": str(AGENCY)}
    ).get()
    return result


def reload(db: Session, run: AgentRun) -> AgentRun:
    db.expire_all()
    fresh = db.get(AgentRun, run.id)
    assert fresh is not None
    return fresh


def suggestions(db: Session, run: AgentRun) -> list[AgentSuggestion]:
    db.expire_all()
    query = select(AgentSuggestion).where(AgentSuggestion.run_id == run.id)
    return list(db.scalars(query.order_by(AgentSuggestion.rank, AgentSuggestion.person_id)))


def statuses(db: Session, run: AgentRun) -> dict[uuid.UUID, str]:
    return {s.person_id: s.status for s in suggestions(db, run)}


def step_rows(db: Session, run: AgentRun) -> list[AgentStep]:
    db.expire_all()
    return list(
        db.scalars(select(AgentStep).where(AgentStep.run_id == run.id).order_by(AgentStep.seq))
    )


def steps(db: Session, run: AgentRun) -> list[tuple[str, str]]:
    return [(s.node, s.status) for s in step_rows(db, run)]


def checkpoints(run: AgentRun) -> int:
    rows = raw_rows(
        AGENCY, "SELECT count(*) AS n FROM checkpoints WHERE thread_id = %s", run.thread_id
    )
    return int(rows[0]["n"])


def decide(db: Session, run: AgentRun, person: uuid.UUID, decision: str) -> None:
    """What the decisions endpoint writes: a decision row and the suggestion's status."""
    suggestion = db.scalar(
        select(AgentSuggestion).where(
            AgentSuggestion.run_id == run.id, AgentSuggestion.person_id == person
        )
    )
    assert suggestion is not None
    db.add(
        AgentDecision(
            agency_id=AGENCY,
            run_id=run.id,
            suggestion_id=suggestion.id,
            decision=decision,
            decided_by_user_id=uuid.uuid4(),
        )
    )
    suggestion.status = "approved" if decision == "approve" else "skipped"
    db.commit()
