"""``/api/v2/stats`` and ``/api/v2/home``: workspace counts and the Home screen (all modules).

``GET /home`` answers everything the Home screen shows in one call (spec §4, Home v2:
``docs/specs/HOME-v2.md`` §3): the active campaigns with their counts, the resumes still being
processed, the review queue, what needs attention, the week and the getting-started steps. Each
part is bounded (:data:`HOME_CAMPAIGNS`, :data:`HOME_PROCESSING`, :data:`HOME_MATCHES`,
:data:`HOME_QUEUE`, :data:`HOME_POOL_SUGGESTIONS` items; ``hiring.service.QUIET_SHOWN``), and the
number of queries does not depend on the data: each module answers with grouped queries
(``hiring.home_applications``, ``ingestion.resume_activity``, ``agents.runs_awaiting_decisions``),
and the people and campaigns shown are looked up once.

The talent pool's waiting suggestions (E8-07) are for those who decide them: a role with
``talent:source`` in an agency with ``talent_rediscovery`` on. For anyone else the list is empty,
and its query is not run.

Both need ``workspace:read`` and count only the campaigns of the caller's clients (EPIC-02
§5.3), narrowed further by the repeatable ``client_id`` filter (§8.3). The number of people is
agency-wide, like the talent pool, and so is Home's "teammate" step (members are the agency's).

Days are UTC days until agencies have a time zone; "now" is :func:`utcnow` (tests set it).
"""

import uuid
from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime, time, timedelta

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v2.campaigns import ClientFilter
from app.api.v2.schemas import (
    Attention,
    Home,
    HomeProcessing,
    Onboarding,
    PoolSuggestions,
    ProcessingResume,
    Stats,
    Week,
    WeekDay,
    WeekTotals,
)
from app.modules.agents import service as agents
from app.modules.hiring import service as hiring
from app.modules.hiring.schemas_v2 import CampaignCount, CampaignRef, CampaignStatus
from app.modules.identity import service as identity
from app.modules.identity.dependencies import (
    Permission,
    access_scope,
    require_permission,
    tenant_db,
)
from app.modules.identity.schemas import Feature, Principal
from app.modules.ingestion import service as ingestion
from app.modules.talent import service as talent
from app.platform.problems import problem_responses
from app.platform.tenancy import AccessScope

router = APIRouter(tags=["dashboard"])

HOME_CAMPAIGNS = 10
HOME_PROCESSING = 10
HOME_MATCHES = 10
HOME_QUEUE = 10
HOME_POOL_SUGGESTIONS = 10
WEEK_DAYS = 7


def utcnow() -> datetime:
    return datetime.now(UTC)


def _week_window(today: date) -> tuple[datetime, datetime]:
    """``[since, until)``: midnight UTC of the first day of the previous week, and of
    tomorrow."""
    since = today - timedelta(days=2 * WEEK_DAYS - 1)
    until = today + timedelta(days=1)
    return datetime.combine(since, time(), UTC), datetime.combine(until, time(), UTC)


def week_series(today: date, resumes: Mapping[date, int], strong: Mapping[date, int]) -> Week:
    """The last :data:`WEEK_DAYS` days up to ``today``, oldest first, and the totals of the
    days before them, from per-day counts."""
    days = [today - timedelta(days=n) for n in range(WEEK_DAYS - 1, -1, -1)]
    before = [today - timedelta(days=n) for n in range(2 * WEEK_DAYS - 1, WEEK_DAYS - 1, -1)]
    return Week(
        days=[
            WeekDay(date=d, resumes=resumes.get(d, 0), strong_matches=strong.get(d, 0))
            for d in days
        ],
        previous=WeekTotals(
            resumes=sum(resumes.get(d, 0) for d in before),
            strong_matches=sum(strong.get(d, 0) for d in before),
        ),
    )


READ = Depends(require_permission(Permission.workspace_read))


@router.get(
    "/stats",
    operation_id="getStats",
    response_model=Stats,
    responses=problem_responses(422),
    dependencies=[READ],
)
async def get_stats(
    client_ids: ClientFilter = None,
    db: AsyncSession = Depends(tenant_db),
    scope: AccessScope = Depends(access_scope),
) -> Stats:
    """Counts across the campaigns of the clients you have access to: campaigns by status,
    resumes by status, applications by category and stage; and the agency's people."""
    scope = scope.restricted_to(client_ids)
    workspace = await hiring.workspace_stats(db, scope, await ingestion.resume_tally(db, scope))
    return Stats(**workspace.model_dump(), people=await talent.count_people(db))


@router.get(
    "/home",
    operation_id="getHome",
    response_model=Home,
    responses=problem_responses(422),
    dependencies=[READ],
)
async def get_home(
    client_ids: ClientFilter = None,
    db: AsyncSession = Depends(tenant_db),
    scope: AccessScope = Depends(access_scope),
    principal: Principal = READ,
) -> Home:
    """The Home screen in one call (the campaigns of the clients you have access to)."""
    scope = scope.restricted_to(client_ids)
    now = utcnow()
    today = now.astimezone(UTC).date()
    window = _week_window(today)
    resumes = await ingestion.resume_activity(db, scope, window)
    campaigns = await hiring.active_campaigns(
        db, scope, HOME_CAMPAIGNS, ingestion.resume_tallies(db)
    )
    in_progress, total = await ingestion.resumes_in_progress(db, scope, HOME_PROCESSING)
    applications = await hiring.home_applications(
        db,
        scope,
        now=now,
        queue_limit=HOME_QUEUE,
        matches_limit=HOME_MATCHES,
        week=window,
        resumes_changed=resumes.changed_by_campaign,
        profiles=ingestion.resume_profiles(db),
    )
    awaiting = (
        await agents.runs_awaiting_decisions(db, scope) if _decides_suggestions(principal) else []
    )
    refs, blind_campaigns = await hiring.campaign_refs_and_blind(
        db,
        scope,
        list(
            dict.fromkeys(
                [
                    *(r.campaign_id for r in in_progress),
                    *resumes.failed_by_campaign,
                    *(run.campaign_id for run in awaiting),
                ]
            )
        ),
    )
    # Blind review (E7-08): a resume's file name is often the person's.
    in_progress = ingestion.blinded(
        in_progress,
        await hiring.blindness_in(
            db,
            scope,
            blind_campaigns & {r.campaign_id for r in in_progress},
            [r.application_id for r in in_progress if r.application_id],
        ),
    )
    return Home(
        active_campaigns=campaigns,
        processing=HomeProcessing(
            total=total,
            items=[
                ProcessingResume(**r.model_dump(), campaign=refs.get(r.campaign_id))
                for r in in_progress
            ],
            last_processed_at=resumes.last_processed_at,
        ),
        recent_strong_matches=applications.recent_strong_matches,
        ready_for_review=applications.ready_for_review,
        attention=Attention(
            failed_resumes=_failed(resumes.failed_by_campaign, refs),
            stuck=applications.stuck,
            offers_waiting=applications.offers_waiting,
            quiet_campaigns=applications.quiet_campaigns,
            pool_suggestions=_pool_suggestions(awaiting, refs),
            flagged=applications.flagged,
        ),
        week=week_series(today, resumes.uploaded_per_day, applications.strong_matches_per_day),
        onboarding=Onboarding(
            client=applications.has_client,
            campaign=applications.has_campaign,
            resume=resumes.any_resume,
            teammate=await identity.has_teammate(db, scope.agency_id),
        ),
    )


def _failed(
    failed: Mapping[uuid.UUID, int], refs: Mapping[uuid.UUID, CampaignRef]
) -> list[CampaignCount]:
    """The open campaigns with failed resumes, most first, then by title."""
    counts = [
        CampaignCount(campaign=ref, count=n)
        for cid, n in failed.items()
        if (ref := refs.get(cid)) is not None and ref.status is CampaignStatus.active
    ]
    return sorted(counts, key=lambda c: (-c.count, c.campaign.title.casefold(), c.campaign.id))


def _decides_suggestions(principal: Principal) -> bool:
    """Whether Home shows the talent pool's waiting suggestions to ``principal``: it can decide
    them (``talent:source``) and its agency has the agent on."""
    membership = principal.session.membership
    return (
        identity.principal_has(principal, Permission.talent_source)
        and membership is not None
        and Feature.talent_rediscovery in membership.agency_features
    )


def _pool_suggestions(
    awaiting: Sequence[agents.AwaitingRun], refs: Mapping[uuid.UUID, CampaignRef]
) -> list[PoolSuggestions]:
    """The open campaigns in scope whose search waits for decisions: most pending first, then by
    title; at most :data:`HOME_POOL_SUGGESTIONS`."""
    items = [
        PoolSuggestions(campaign=ref, run_id=run.run_id, pending=run.pending)
        for run in awaiting
        if (ref := refs.get(run.campaign_id)) is not None and ref.status is CampaignStatus.active
    ]
    items.sort(key=lambda p: (-p.pending, p.campaign.title.casefold(), p.campaign.id))
    return items[:HOME_POOL_SUGGESTIONS]
