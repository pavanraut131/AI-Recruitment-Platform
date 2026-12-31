"""``/api/v2/decision-log`` (E7-07, spec EPIC-07 §4.5, §9.6): every score and every person's
action on the agency's applications, read-only, for owners and admins (``audit:read``).

Hiring owns the assessments and events; ingestion gives the candidates' names (their current
resume's extraction), identity the names of the people who acted. The log has no write path:
this is its only operation, a ``GET``, and the tables are append-only for the application role.
"""

import uuid
from collections.abc import Collection, Mapping
from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.hiring import service as hiring
from app.modules.hiring.schemas_v2 import DecisionLog, DecisionLogKind
from app.modules.identity import service as identity
from app.modules.identity.dependencies import (
    Permission,
    access_scope,
    require_permission,
    tenant_db,
)
from app.modules.identity.schemas import Principal
from app.modules.ingestion import service as ingestion
from app.platform.pagination import PageParams
from app.platform.problems import errors_as_http, problem_responses
from app.platform.tenancy import AccessScope

router = APIRouter(tags=["decision log"])

AUDIT = Depends(require_permission(Permission.audit_read))

HIRING_ERRORS: dict[type[Exception], int] = {
    hiring.InvalidInputError: status.HTTP_422_UNPROCESSABLE_CONTENT,
}


@router.get(
    "/decision-log",
    operation_id="getDecisionLog",
    response_model=DecisionLog,
    responses=problem_responses(422),
)
async def get_decision_log(
    page: Annotated[PageParams, Depends()],
    campaign_id: Annotated[uuid.UUID | None, Query(description="One campaign's entries.")] = None,
    application_id: Annotated[
        uuid.UUID | None, Query(description="One application's entries: its timeline.")
    ] = None,
    kind: Annotated[list[DecisionLogKind] | None, Query(description="Any of these kinds.")] = None,
    since: Annotated[date | None, Query(description="From this day (UTC), included.")] = None,
    until: Annotated[date | None, Query(description="To this day (UTC), included.")] = None,
    oldest_first: Annotated[
        bool, Query(description="Oldest first, as a timeline reads; else newest first.")
    ] = False,
    db: AsyncSession = Depends(tenant_db),
    scope: AccessScope = Depends(access_scope),
    principal: Principal = AUDIT,
) -> DecisionLog:
    """Scores (model, prompt version, requirements version, verdicts with evidence, tokens) and
    people's actions (stage changes with reasons, category changes, flags dismissed, rescores
    asked for, identities revealed), filtered and paged; with how often people decided against
    the AI in the last 30 days and the 30 before (for the campaign filtered on, else every
    campaign)."""

    async def names(user_ids: Collection[uuid.UUID]) -> Mapping[uuid.UUID, str]:
        return await identity.member_names(db, principal.agency_id, list(user_ids))

    query = hiring.DecisionLogQuery(
        kinds=kind or [],
        campaign_id=campaign_id,
        application_id=application_id,
        since=since,
        until=until,
        oldest_first=oldest_first,
    )
    with errors_as_http(HIRING_ERRORS):
        entries, total = await hiring.decision_log(
            db,
            scope,
            query,
            offset=page.offset,
            limit=page.limit,
            profiles=ingestion.resume_profiles(db),
            names=names,
        )
    disagreement = await hiring.disagreement_resource(
        db, scope, identity.utcnow(), campaign_id=campaign_id
    )
    return DecisionLog(
        items=entries,
        total=total,
        page=page.page,
        page_size=page.page_size,
        disagreement=disagreement,
    )
