"""Arranging and reading rediscovery runs in the agents' tests (E8-02, E8-04).

A run's campaign asks for Go and PostgreSQL (must-haves, the fake brief's required skills) with
Kubernetes as a plus (a nice-to-have from its description). :data:`POOL` is a small talent pool
for it, indexed with the fake provider's embeddings: Ana and Bo have both must-haves in a
sentence (the fake assessor quotes it, so their evidence verifies), Cy has neither.
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.agents import checkpointer, tasks
from app.modules.agents.models import AgentDecision, AgentRun, AgentStep, AgentSuggestion
from app.modules.hiring.models import Application, Campaign
from app.modules.talent.schemas import PersonProfile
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


def index_pool(db: Session) -> dict[str, uuid.UUID]:
    people = {key: index_sync(db, AGENCY, p).id for key, p in POOL.items()}
    db.commit()
    return people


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
