"""``/api/v2/talent/search``: the talent pool searched by meaning and words (spec EPIC-06-08 §6.4,
§9; E6-04).

Composed here because it needs two modules: ``ai`` embeds the query, ``talent`` searches its
index with the vector. The search is agency-wide for every member with ``workspace:read``
(§6.5), like the talent list, and returns Person-level data only: no application, score, stage or
note of any campaign. It exists only for agencies with the ``semantic_search`` flag (404 for the
others, as for an unknown route).

A query that looks like an email address or a phone number goes to the name and contact search
instead (``mode: contact``): the index holds no contact details. The query is personal data, so
log lines carry its length, never its text (§9).
"""

import asyncio
import math
from typing import Annotated

import structlog
from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.ai import service as ai
from app.modules.identity.dependencies import (
    Permission,
    require_feature,
    require_permission,
    tenant_db,
)
from app.modules.identity.schemas import Feature
from app.modules.talent import service as talent
from app.modules.talent.schemas_v2 import SearchMode, TalentSearchResult
from app.platform.problems import ProblemError, problem_responses

logger = structlog.get_logger()

router = APIRouter(prefix="/talent", tags=["people"])

READ = Depends(require_permission(Permission.workspace_read))
SEARCH_ON = Depends(require_feature(Feature.semantic_search))

AI_UNAVAILABLE = "The search could not read your query. Try again in a moment."


def _embedding_error(exc: Exception) -> ProblemError:
    """A failed query embedding as a problem: 503 with ``Retry-After`` when the provider's quota
    is used up, else 502."""
    if isinstance(exc, ai.AIQuotaExceeded):
        retry_after = math.ceil(exc.retry_after) if exc.retry_after else 60
        return ProblemError(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            AI_UNAVAILABLE,
            headers={"Retry-After": str(retry_after)},
        )
    return ProblemError(status.HTTP_502_BAD_GATEWAY, AI_UNAVAILABLE)


@router.get(
    "/search",
    operation_id="searchTalent",
    response_model=TalentSearchResult,
    responses=problem_responses(404, 422, 502, 503),
    dependencies=[READ, SEARCH_ON],
)
async def search_talent(
    q: Annotated[
        str,
        Query(
            min_length=2,
            max_length=200,
            description="What to look for, in words: skills, roles, domains. An email address "
            "or a phone number searches names and contacts instead.",
        ),
    ],
    limit: Annotated[int, Query(ge=1, le=50)] = 20,
    db: AsyncSession = Depends(tenant_db),
) -> TalentSearchResult:
    """People of the agency's talent pool who best match ``q``, by meaning and by words, best
    first, each with the profile sections that matched. Needs the agency's semantic search
    (404 otherwise); 502 or 503 when the AI provider cannot embed the query."""
    query = q.strip()
    if talent.is_contact_query(query):
        items = await talent.search_contacts(db, query, limit)
        logger.info("talent_search", mode="contact", query_length=len(query), results=len(items))
        return TalentSearchResult(mode=SearchMode.contact, items=items)

    service = ai.get_ai_service()
    try:
        # The provider's client is synchronous: off the event loop.
        embedding = await asyncio.to_thread(service.embed_query, query)
    except Exception as exc:
        logger.warning(
            "talent_search_embedding_failed", query_length=len(query), error=type(exc).__name__
        )
        raise _embedding_error(exc) from exc

    items = await talent.search(db, query, embedding.values, model=embedding.model, k=limit)
    logger.info("talent_search", mode="semantic", query_length=len(query), results=len(items))
    return TalentSearchResult(mode=SearchMode.semantic, items=items)
