"""``/api/v2`` applications: the campaign's list, CSV export, bulk actions and rescore, and one
application's detail, update, rescore and delete (hiring + ingestion).

An ``Application`` shows facts from its current resume's extraction snapshot (ingestion) next to
hiring's scoring and recruiter fields (spec §7.1), so hiring builds it with
``ingestion.resume_profiles(db)``. Deletes remove hiring's applications and ingestion's resumes
in one transaction, then the stored PDFs.

A rescore (E7-03, spec EPIC-07 §6.6) records who asked (a ``rescore_requested`` event), commits,
then queues one AI task per application; ``202`` with how many. ``GET`` on the campaign's rescore
says what it would do (E7-05), for the confirmation.

Integrity flags (E7-05, §7.3) are ingestion's, on the resume; dismissing them is hiring's, a
``flag_dismissed`` event on the application. The list's ``flagged`` filter asks both.

Blind review (E7-08, spec EPIC-07 §9.5): in a blind campaign the list, the export, the detail and
an update's answer show each candidate as a label, with no email, until the user asking reveals
them (``POST .../reveal``, recorded once).

Permissions (EPIC-02 §8.3): reads need ``workspace:read``; changes, rescores (and their preview),
dismissals and reveals ``application:review``; deletes ``application:delete`` (the bulk ``delete`` action too), the CSV ``application:export``.
Everything goes through the campaign, so it follows the campaign's client (§5.3).
"""

import uuid
from dataclasses import replace
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v2.schemas import ApplicationDetail
from app.modules.hiring import service as hiring
from app.modules.hiring.schemas_v2 import (
    Application,
    ApplicationCategory,
    ApplicationPage,
    ApplicationSort,
    ApplicationUpdate,
    BulkApplicationAction,
    BulkApplicationResult,
    FlagDismissal,
    PipelineStage,
    RescorePreview,
    RescoreRequest,
    RescoreResult,
)
from app.modules.identity.dependencies import (
    Permission,
    access_scope,
    ensure_permission,
    require_permission,
    tenant_db,
)
from app.modules.identity.schemas import Principal
from app.modules.ingestion import service as ingestion
from app.modules.ingestion.schemas_v2 import Integrity
from app.platform.pagination import PageParams
from app.platform.problems import errors_as_http, problem_responses
from app.platform.tenancy import AccessScope

router = APIRouter(tags=["applications"])

HIRING_ERRORS: dict[type[Exception], int] = {
    hiring.NotFoundError: status.HTTP_404_NOT_FOUND,
    hiring.InvalidInputError: status.HTTP_422_UNPROCESSABLE_CONTENT,
}

READ = Depends(require_permission(Permission.workspace_read))
REVIEW = Depends(require_permission(Permission.application_review))
DELETE = Depends(require_permission(Permission.application_delete))
EXPORT = Depends(require_permission(Permission.application_export))


def application_filters(
    campaign_id: uuid.UUID,
    q: Annotated[
        str | None,
        Query(max_length=200, description="Contained in the name or the email."),
    ] = None,
    category: Annotated[
        list[ApplicationCategory] | None, Query(description="Any of these categories.")
    ] = None,
    stage: Annotated[
        list[PipelineStage] | None, Query(description="Any of these pipeline stages.")
    ] = None,
    min_score: Annotated[float | None, Query(ge=0, le=100)] = None,
    max_score: Annotated[float | None, Query(ge=0, le=100)] = None,
    skill: Annotated[
        str | None, Query(max_length=100, description="Contained in one of the skills.")
    ] = None,
    min_experience: Annotated[
        float | None, Query(ge=0, description="Years of experience, at least.")
    ] = None,
    second_look: Annotated[
        bool,
        Query(
            description="Only undecided weak and low matches missing exactly one must-have, or "
            "with a must-have the model claimed without a quote in the resume (E7-05)."
        ),
    ] = False,
    flagged: Annotated[
        bool,
        Query(description="Only resumes with an integrity flag nobody has dismissed (E7-05)."),
    ] = False,
    sort: Annotated[
        ApplicationSort,
        Query(description="Order; scores sort unscored last; ties by id."),
    ] = ApplicationSort.score_desc,
) -> hiring.ApplicationQuery:
    """The list filters, shared by the list and the export (the export applies all of them:
    B8)."""
    return hiring.ApplicationQuery(
        campaign_id=campaign_id,
        q=q,
        categories=[c.value for c in category or []],
        stages=[s.value for s in stage or []],
        min_score=min_score,
        max_score=max_score,
        skill=skill,
        min_experience=min_experience,
        second_look=second_look,
        flagged=flagged,
        sort=sort,
    )


Filters = Annotated[hiring.ApplicationQuery, Depends(application_filters)]


@router.get(
    "/campaigns/{campaign_id}/applications",
    operation_id="listCampaignApplications",
    response_model=ApplicationPage,
    responses=problem_responses(404, 422),
    dependencies=[READ],
)
async def list_campaign_applications(
    filters: Filters,
    page: Annotated[PageParams, Depends()],
    db: AsyncSession = Depends(tenant_db),
    scope: AccessScope = Depends(access_scope),
) -> ApplicationPage:
    """The campaign's applications matching the filters, best score first by default."""
    with errors_as_http(HIRING_ERRORS):
        items, total = await hiring.list_applications_page(
            db, scope, filters, page.offset, page.limit, ingestion.resume_profiles(db)
        )
    return ApplicationPage(items=items, total=total, page=page.page, page_size=page.page_size)


@router.get(
    "/campaigns/{campaign_id}/applications/export",
    operation_id="exportCampaignApplications",
    response_class=Response,
    responses={
        200: {
            "description": "CSV, one row per application, in the list's order.",
            "content": {"text/csv": {"schema": {"type": "string"}}},
        },
        **problem_responses(404, 422),
    },
    dependencies=[EXPORT],
)
async def export_campaign_applications(
    campaign_id: uuid.UUID,
    filters: Filters,
    ids: Annotated[
        list[uuid.UUID] | None,
        Query(max_length=500, description="Only these applications (export a selection)."),
    ] = None,
    db: AsyncSession = Depends(tenant_db),
    scope: AccessScope = Depends(access_scope),
) -> Response:
    """Every application matching the filters (no paging) as CSV."""
    query = replace(filters, ids=ids) if ids else filters
    with errors_as_http(HIRING_ERRORS):
        csv_text = await hiring.export_applications_csv(
            db, scope, query, ingestion.resume_profiles(db)
        )
    return Response(
        content=csv_text,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="applications_{campaign_id}.csv"'},
    )


@router.post(
    "/campaigns/{campaign_id}/applications/bulk",
    operation_id="bulkApplicationAction",
    response_model=BulkApplicationResult,
    responses=problem_responses(404, 422),
)
async def bulk_application_action(
    campaign_id: uuid.UUID,
    payload: BulkApplicationAction,
    db: AsyncSession = Depends(tenant_db),
    scope: AccessScope = Depends(access_scope),
    principal: Principal = REVIEW,
) -> BulkApplicationResult:
    """Move the applications to a stage, reject them (stage ``rejected_manual``, with one
    ``rejection`` for all) or delete them (with their resumes; the ``delete`` action also needs
    ``application:delete``). Each stage change is recorded with who made it. Ids that are not
    this campaign's applications are reported in ``not_found``; the others are acted on."""
    if payload.root.action == "delete":
        ensure_permission(principal, Permission.application_delete)
    with errors_as_http(HIRING_ERRORS):
        result, deleted = await hiring.bulk_applications(
            db, scope, campaign_id, payload.root, principal.user_id
        )
    files = await ingestion.delete_application_resumes(db, deleted)
    await db.commit()
    await ingestion.delete_stored_files(files)
    return result


@router.post(
    "/campaigns/{campaign_id}/applications/rescore",
    operation_id="rescoreCampaignApplications",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=RescoreResult,
    responses=problem_responses(404, 422),
)
async def rescore_campaign_applications(
    campaign_id: uuid.UUID,
    payload: RescoreRequest | None = None,
    db: AsyncSession = Depends(tenant_db),
    scope: AccessScope = Depends(access_scope),
    principal: Principal = REVIEW,
) -> RescoreResult:
    """Rescore the given applications, or every one scored before E7-03 or against an earlier
    version of the campaign's brief: one model call each, on the AI queue. Ids that aren't this
    campaign's applications are skipped. The body is optional: none rescores every stale one."""
    with errors_as_http(HIRING_ERRORS):
        ids = await hiring.request_rescores(
            db, scope, campaign_id, payload or RescoreRequest(), principal.user_id
        )
    for application_id in ids:
        hiring.enqueue_rescore(principal.agency_id, application_id, principal.user_id)
    return RescoreResult(count=len(ids))


@router.get(
    "/campaigns/{campaign_id}/applications/rescore",
    operation_id="previewCampaignRescore",
    response_model=RescorePreview,
    responses=problem_responses(404, 422),
    dependencies=[REVIEW],
)
async def preview_campaign_rescore(
    campaign_id: uuid.UUID,
    ids: Annotated[
        list[uuid.UUID] | None,
        Query(max_length=500, description="Only these applications (a selection)."),
    ] = None,
    db: AsyncSession = Depends(tenant_db),
    scope: AccessScope = Depends(access_scope),
) -> RescorePreview:
    """How many applications the same ``POST`` would rescore, and the model calls it would
    make, for its confirmation. Without ids: every score made before E7-03 or against an
    earlier version of the brief."""
    with errors_as_http(HIRING_ERRORS):
        return await hiring.rescore_preview(
            db, scope, campaign_id, ids or None, ingestion.resume_profiles(db)
        )


@router.get(
    "/applications/{application_id}",
    operation_id="getApplication",
    response_model=ApplicationDetail,
    responses=problem_responses(404, 422),
    dependencies=[READ],
)
async def get_application(
    application_id: uuid.UUID,
    db: AsyncSession = Depends(tenant_db),
    scope: AccessScope = Depends(access_scope),
) -> ApplicationDetail:
    """The application, with the verdicts and evidence of its score (``assessment``) and its
    resume's integrity check (``integrity``, E7-04)."""
    with errors_as_http(HIRING_ERRORS):
        assessed = await hiring.get_application_v2(
            db, scope, application_id, ingestion.resume_profiles(db)
        )
    integrity = await ingestion.resume_integrity(db, assessed.resume_id)
    if integrity is not None:
        integrity.dismissed = await hiring.flags_dismissed(db, application_id)
    return ApplicationDetail(**assessed.model_dump(), integrity=integrity)


@router.patch(
    "/applications/{application_id}",
    operation_id="updateApplication",
    response_model=Application,
    responses=problem_responses(404, 422),
)
async def update_application(
    application_id: uuid.UUID,
    payload: ApplicationUpdate,
    db: AsyncSession = Depends(tenant_db),
    scope: AccessScope = Depends(access_scope),
    principal: Principal = REVIEW,
) -> Application:
    """A person's changes (only those sent): the pipeline stage, notes, and their category over
    the AI's. ``rejected_manual`` ("not a fit") needs a ``rejection`` with a reason. Stage and
    category changes are recorded with who made them (spec EPIC-07 §9.1)."""
    with errors_as_http(HIRING_ERRORS):
        return await hiring.update_application_v2(
            db, scope, application_id, payload, ingestion.resume_profiles(db), principal.user_id
        )


@router.post(
    "/applications/{application_id}/rescore",
    operation_id="rescoreApplication",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=RescoreResult,
    responses=problem_responses(404, 422),
)
async def rescore_application(
    application_id: uuid.UUID,
    db: AsyncSession = Depends(tenant_db),
    scope: AccessScope = Depends(access_scope),
    principal: Principal = REVIEW,
) -> RescoreResult:
    """Score the application again against the campaign's current brief: one model call, on
    the AI queue. The old score stays in the decision log."""
    with errors_as_http(HIRING_ERRORS):
        result = await hiring.request_rescore(db, scope, application_id, principal.user_id)
    hiring.enqueue_rescore(principal.agency_id, application_id, principal.user_id)
    return result


@router.post(
    "/applications/{application_id}/integrity/dismiss",
    operation_id="dismissApplicationFlags",
    response_model=Integrity,
    responses=problem_responses(404, 422),
)
async def dismiss_application_flags(
    application_id: uuid.UUID,
    payload: FlagDismissal | None = None,
    db: AsyncSession = Depends(tenant_db),
    scope: AccessScope = Depends(access_scope),
    principal: Principal = REVIEW,
) -> Integrity:
    """Dismiss the resume's integrity flags on this application, with an optional note (a
    ``flag_dismissed`` event). The flags stay, marked dismissed; the score and stage don't
    change. Dismissing again changes nothing. ``422`` when the resume has no flags."""
    with errors_as_http(HIRING_ERRORS):
        resume_id = await hiring.application_resume(db, scope, application_id)
        integrity = await ingestion.resume_integrity(db, resume_id)
        if integrity is None or not integrity.flags:
            raise hiring.InvalidInputError("This candidate's resume has no flags to dismiss")
        await hiring.dismiss_flags(
            db,
            scope,
            application_id,
            principal.user_id,
            kinds=[flag.kind.value for flag in integrity.flags],
            note=payload.note if payload else None,
        )
    integrity.dismissed = True
    return integrity


@router.post(
    "/applications/{application_id}/reveal",
    operation_id="revealApplicationIdentity",
    response_model=ApplicationDetail,
    responses=problem_responses(404, 422),
)
async def reveal_application_identity(
    application_id: uuid.UUID,
    db: AsyncSession = Depends(tenant_db),
    scope: AccessScope = Depends(access_scope),
    principal: Principal = REVIEW,
) -> ApplicationDetail:
    """Show who a candidate of a blind campaign is, to you, from now on: the application with
    its identity. Recorded once (an ``identity_revealed`` event, in the decision log). ``422``
    when the campaign isn't blind."""
    with errors_as_http(HIRING_ERRORS):
        assessed = await hiring.reveal_identity(
            db, scope, application_id, ingestion.resume_profiles(db), principal.user_id
        )
    integrity = await ingestion.resume_integrity(db, assessed.resume_id)
    if integrity is not None:
        integrity.dismissed = await hiring.flags_dismissed(db, application_id)
    return ApplicationDetail(**assessed.model_dump(), integrity=integrity)


@router.delete(
    "/applications/{application_id}",
    operation_id="deleteApplication",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=problem_responses(404, 422),
    dependencies=[DELETE],
)
async def delete_application(
    application_id: uuid.UUID,
    db: AsyncSession = Depends(tenant_db),
    scope: AccessScope = Depends(access_scope),
) -> None:
    """Delete the application with its resumes and their stored PDFs."""
    with errors_as_http(HIRING_ERRORS):
        deleted = await hiring.delete_application_v2(db, scope, application_id)
    files = await ingestion.delete_application_resumes(db, [deleted])
    await db.commit()
    await ingestion.delete_stored_files(files)
