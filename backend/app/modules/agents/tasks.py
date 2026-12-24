"""The agents' Celery tasks (spec EPIC-06-08 §7.8).

E8-01 has the toy graph's two (:mod:`app.modules.agents.toy`): ``agents.toy_start`` runs a thread
until it waits for approval, and ``agents.toy_resume`` answers it from another task, as the real
run and resume tasks will (E8-04, E8-05), which replace them.

Tenant tasks: the agency is the ``agency_id`` keyword (``TenantTask``), and each task opens its
own checkpointer connection inside the task, never at import, so none crosses the worker's fork.
They run on the default queue until E8-02 adds ``agent_queue`` and its worker.
"""

from __future__ import annotations

import uuid

from app.modules.agents import toy
from app.platform.celery_app import TenantTask, celery_app


class AgentTask(TenantTask):
    """An agent task: a :class:`TenantTask` whose database access is its checkpointer
    connection (no SQLAlchemy session yet: E8-02 adds the ``agent_*`` tables)."""

    abstract = True


@celery_app.task(name="agents.toy_start", base=AgentTask, bind=True)
def toy_start(self: AgentTask, run_id: str, agency_id: str) -> str:
    return toy.start(self.agency_from(agency_id), uuid.UUID(run_id))


@celery_app.task(name="agents.toy_resume", base=AgentTask, bind=True)
def toy_resume(self: AgentTask, run_id: str, agency_id: str, approval: str) -> str:
    return toy.resume(self.agency_from(agency_id), uuid.UUID(run_id), approval)
