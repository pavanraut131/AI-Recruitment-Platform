"""agents HTTP layer of ``/api/v2``: agent runs (spec EPIC-06-08 §9; E8-02).

Thin: each endpoint calls one ``service`` function. A run follows its campaign's scope (404
outside it, like an unknown run). Starting a run, deciding and cancelling need ``talent:source``;
reading needs ``workspace:read``. Starting one also needs the agency's ``talent_rediscovery``
flag (404 without it, as for an unknown route); reading, deciding and stopping the runs an agency
already has do not, so turning the flag off never strands a run.

``POST`` answers ``202 Accepted``: the run is queued, and its progress arrives as
``agent_run_update`` events on the campaign's stream (``GET /campaigns/{id}/events``) and in
``GET /agent-runs/{id}``.
"""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Body, Depends, Header, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.agents import service
from app.modules.agents.schemas_v2 import AgentRun, AgentRunCreate, AgentRunDetail, DecisionsIn
from app.modules.identity.dependencies import (
    Permission,
    access_scope,
    require_feature,
    require_permission,
    tenant_db,
)
from app.modules.identity.schemas import Feature, Principal
from app.platform.problems import errors_as_http, problem_responses
from app.platform.tenancy import AccessScope

campaign_router = APIRouter(prefix="/campaigns/{campaign_id}/agent-runs", tags=["agents"])
runs_router = APIRouter(prefix="/agent-runs", tags=["agents"])
routers = (campaign_router, runs_router)

STATUS_CODES: dict[type[Exception], int] = {
    service.NotFoundError: status.HTTP_404_NOT_FOUND,
    service.InvalidInputError: status.HTTP_422_UNPROCESSABLE_CONTENT,
    service.ConflictError: status.HTTP_409_CONFLICT,
    service.DailyCapReached: status.HTTP_429_TOO_MANY_REQUESTS,
    service.AgentsDisabled: status.HTTP_503_SERVICE_UNAVAILABLE,
}

READ = Depends(require_permission(Permission.workspace_read))
SOURCE = Depends(require_permission(Permission.talent_source))
REDISCOVERY_ON = Depends(require_feature(Feature.talent_rediscovery))

IdempotencyKey = Annotated[
    str | None,
    Header(
        alias="Idempotency-Key",
        min_length=1,
        max_length=200,
        description="Repeating a start with the same key returns the run it started.",
    ),
]


@campaign_router.post(
    "",
    operation_id="startAgentRun",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=AgentRun,
    responses=problem_responses(404, 409, 422, 429, 503),
    # The permission first, so a role without it gets its 403 before the flag's 404 (the same
    # dependency as the principal's below: FastAPI solves it once).
    dependencies=[SOURCE, REDISCOVERY_ON],
)
async def start_agent_run(
    campaign_id: uuid.UUID,
    payload: Annotated[AgentRunCreate | None, Body()] = None,
    idempotency_key: IdempotencyKey = None,
    db: AsyncSession = Depends(tenant_db),
    scope: AccessScope = Depends(access_scope),
    principal: Principal = SOURCE,
) -> AgentRun:
    """Start the rediscovery agent on the campaign: it searches the talent pool for people who
    fit and suggests them, with evidence, for you to approve or skip. 409 while another run of
    the campaign is in progress; 429 when the agency has started as many runs today as it may;
    503 while agent runs are switched off."""
    with errors_as_http(STATUS_CODES):
        return await service.start_run(
            db,
            scope,
            campaign_id,
            principal.user_id,
            payload or AgentRunCreate(),
            idempotency_key,
        )


@campaign_router.get(
    "",
    operation_id="listAgentRuns",
    response_model=list[AgentRun],
    responses=problem_responses(404, 422),
    dependencies=[READ],
)
async def list_agent_runs(
    campaign_id: uuid.UUID,
    limit: Annotated[int, Query(ge=1, le=50)] = 20,
    db: AsyncSession = Depends(tenant_db),
    scope: AccessScope = Depends(access_scope),
) -> list[AgentRun]:
    """The campaign's agent runs, newest first."""
    with errors_as_http(STATUS_CODES):
        return await service.list_runs(db, scope, campaign_id, limit)


@runs_router.get(
    "/{run_id}",
    operation_id="getAgentRun",
    response_model=AgentRunDetail,
    responses=problem_responses(404, 422),
    dependencies=[READ],
)
async def get_agent_run(
    run_id: uuid.UUID,
    db: AsyncSession = Depends(tenant_db),
    scope: AccessScope = Depends(access_scope),
) -> AgentRunDetail:
    """An agent run with its suggestions and their evidence, the decisions made on them (who,
    when) and its steps."""
    with errors_as_http(STATUS_CODES):
        return await service.get_run(db, scope, run_id)


@runs_router.post(
    "/{run_id}/decisions",
    operation_id="decideAgentSuggestions",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=AgentRun,
    responses=problem_responses(404, 409, 422),
)
async def decide_agent_suggestions(
    run_id: uuid.UUID,
    payload: DecisionsIn,
    db: AsyncSession = Depends(tenant_db),
    scope: AccessScope = Depends(access_scope),
    principal: Principal = SOURCE,
) -> AgentRun:
    """Approve or skip suggestions of the run (one to ten). An approval adds the person to the
    campaign's Sourced stage once applied. Deciding a suggestion again replaces your decision
    until it is applied. 409 when the run is not waiting for decisions, or a suggestion was
    already applied."""
    with errors_as_http(STATUS_CODES):
        return await service.decide(db, scope, run_id, principal.user_id, payload.decisions)


@runs_router.post(
    "/{run_id}/cancel",
    operation_id="cancelAgentRun",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=AgentRun,
    responses=problem_responses(404, 409, 422),
    dependencies=[SOURCE],
)
async def cancel_agent_run(
    run_id: uuid.UUID,
    db: AsyncSession = Depends(tenant_db),
    scope: AccessScope = Depends(access_scope),
) -> AgentRun:
    """Stop the run. Suggestions not yet decided are cancelled; people already added stay. 409
    when it has already finished."""
    with errors_as_http(STATUS_CODES):
        return await service.cancel(db, scope, run_id)
