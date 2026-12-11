"""ingestion HTTP layer of ``/api/v2``: uploads, the resume list, retrying failed resumes, the
per-campaign progress stream (EPIC-01 spec §5.3, §6) and a resume's stored PDF (R3).

Thin, like ``router.py``: each endpoint calls one ``service`` function. Errors become RFC 9457
problem details through the v2 application's handlers (``app.platform.problems``); every
operation has an explicit, stable ``operation_id`` (the generated client's function names).
Ingestion may call hiring, so these endpoints check the campaign themselves (404 for an unknown
one, where v1 answers 200 with nothing: B7), in the caller's scope: they follow the campaign's
client (EPIC-02 §5.3). Uploading and retrying need ``resume:upload``; the resume list, the
progress stream and the PDF ``workspace:read`` (§8.3).

**The PDF** (``GET /resumes/{resume_id}/pdf``) is addressed by resume, not by application: an
application can have several resumes (a revised upload replaces the scored one), and
``Application.resume_id`` names the one its scores and extraction come from, so the panel shows
the very file it was read from, and the Uploads list (resume ids, failed ones included) can link
to its files too. It comes through the API rather than as a presigned storage URL: one origin
(object storage is never exposed), and the session, permission and client scope are checked on
every fetch. ``Cache-Control: private, no-store`` and ``nosniff`` like every v2 response;
``Content-Disposition`` is ``inline`` (``attachment`` with ``?download=true``) with the uploaded
file name. Reading a PDF is not audited: no read of candidate data is (EPIC-02 §4.7 audits
sign-in, team and client changes).
"""

import re
import uuid
from typing import Annotated
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, Query, Response, UploadFile, status
from sqlalchemy.ext.asyncio import AsyncSession
from sse_starlette.sse import EventSourceResponse
from starlette.background import BackgroundTask

from app.modules.identity.dependencies import (
    LiveSession,
    Permission,
    SessionFactory,
    access_scope,
    check_sessions,
    require_permission,
    tenant_db,
)
from app.modules.identity.schemas import Principal
from app.modules.ingestion import service
from app.modules.ingestion.schemas_v2 import ResumePage, ResumeStatus, RetryResult, UploadResult
from app.platform.pagination import PageParams
from app.platform.problems import errors_as_http, problem_responses
from app.platform.tenancy import AccessScope
from app.platform.uploads import UploadRoute

# UploadRoute: the upload body is parsed with explicit limits (app.platform.uploads, S1).
router = APIRouter(prefix="/campaigns/{campaign_id}", tags=["uploads"], route_class=UploadRoute)
# A resume on its own (its stored PDF), outside the campaign's path.
resumes_router = APIRouter(prefix="/resumes", tags=["uploads"])
routers = (router, resumes_router)

STATUS_CODES: dict[type[Exception], int] = {
    service.NotFoundError: status.HTTP_404_NOT_FOUND,
    # Too many files: a request that can never succeed as sent (v1 answers 400).
    service.InvalidInputError: status.HTTP_422_UNPROCESSABLE_CONTENT,
}

READ = Depends(require_permission(Permission.workspace_read))
UPLOAD = Depends(require_permission(Permission.resume_upload))


@router.post(
    "/uploads",
    operation_id="uploadResumes",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=UploadResult,
    responses=problem_responses(400, 404, 422),
)
async def upload_resumes(
    campaign_id: uuid.UUID,
    files: Annotated[list[UploadFile], File(description="PDF resumes (multipart field files).")],
    db: AsyncSession = Depends(tenant_db),
    scope: AccessScope = Depends(access_scope),
    principal: Principal = UPLOAD,
) -> UploadResult:
    """Upload PDFs to a campaign. Each accepted file is stored and queued for processing; a
    file that is not a PDF, too large, or a duplicate of one already processed or in progress
    is listed in ``rejected`` with the reason. Too many files is a 422. A body that is not
    parsed is a 400: malformed, or over a parsing limit (a non-file field over 16 KiB, more than
    10 non-file fields, more files than the batch limit plus one)."""
    with errors_as_http(STATUS_CODES):
        return await service.upload_resumes_v2(db, scope, campaign_id, files, principal.user_id)


@router.get(
    "/resumes",
    operation_id="listCampaignResumes",
    response_model=ResumePage,
    responses=problem_responses(404, 422),
    dependencies=[READ],
)
async def list_campaign_resumes(
    campaign_id: uuid.UUID,
    page: Annotated[PageParams, Depends()],
    resume_status: Annotated[
        list[ResumeStatus] | None,
        Query(alias="status", description="Only resumes in any of these statuses."),
    ] = None,
    db: AsyncSession = Depends(tenant_db),
    scope: AccessScope = Depends(access_scope),
) -> ResumePage:
    """The campaign's resumes, newest upload first."""
    statuses = [s.value for s in resume_status or []]
    with errors_as_http(STATUS_CODES):
        items, total = await service.list_resumes_page(
            db, scope, campaign_id, statuses, page.offset, page.limit
        )
    return ResumePage(items=items, total=total, page=page.page, page_size=page.page_size)


@router.post(
    "/resumes/retry-failed",
    operation_id="retryFailedResumes",
    response_model=RetryResult,
    responses=problem_responses(404, 422),
    dependencies=[UPLOAD],
)
async def retry_failed_resumes(
    campaign_id: uuid.UUID,
    db: AsyncSession = Depends(tenant_db),
    scope: AccessScope = Depends(access_scope),
) -> RetryResult:
    """Queue the campaign's failed and quota-exceeded resumes again; each resumes from the
    step it stopped at."""
    with errors_as_http(STATUS_CODES):
        return await service.retry_failed_v2(db, scope, campaign_id)


@router.get(
    "/events",
    operation_id="streamCampaignEvents",
    response_class=EventSourceResponse,
    responses={
        200: {
            "description": "Server-Sent Events: first `connected` (data: ConnectedEvent), then "
            "`resume_update` (data: ResumeEvent) each time one of the campaign's resumes changes "
            "status. Only this campaign's resumes.",
            "content": {"text/event-stream": {"schema": {"type": "string"}}},
        },
        **problem_responses(404, 422),
    },
)
async def stream_campaign_events(
    campaign_id: uuid.UUID,
    db: AsyncSession = Depends(tenant_db),
    scope: AccessScope = Depends(access_scope),
    principal: Principal = READ,
    sessions: SessionFactory = Depends(check_sessions),
) -> EventSourceResponse:
    """Live processing progress of the campaign's resumes (one connection per open campaign)."""
    # Re-checked while open (E5-03): the stream ends when the session ends or the campaign leaves
    # the caller's scope; the client's reconnect then gets the 401, 403 or 404 a new request
    # would. (Not in the docstring: it is the operation's description in the OpenAPI document.)
    caller = LiveSession(principal, Permission.workspace_read, sessions)
    with errors_as_http(STATUS_CODES):
        stream = await service.open_campaign_stream(db, scope, campaign_id, caller)
    # Closed once the response is done (the client left, or the stream ended): a stream the
    # cancellation left suspended at a ``yield`` releases its Redis subscription at once.
    return EventSourceResponse(stream, background=BackgroundTask(stream.aclose))


# ── A resume's PDF (R3) ───────────────────────────────────────
# Outside printable ASCII, and the two characters a quoted-string escapes: replaced in the plain
# ``filename`` (old clients); ``filename*`` carries the exact name (RFC 6266, RFC 8187).
_NOT_IN_QUOTED_FILENAME = re.compile(r'[^\x20-\x7e]|["\\]')


def content_disposition(disposition: str, filename: str) -> str:
    """A ``Content-Disposition`` value for a user-supplied file name: it can never break out of
    the header (CR, LF and quotes are replaced in ``filename``, percent-encoded in
    ``filename*``)."""
    fallback = _NOT_IN_QUOTED_FILENAME.sub("_", filename) or "resume.pdf"
    return f"{disposition}; filename=\"{fallback}\"; filename*=UTF-8''{quote(filename, safe='')}"


@resumes_router.get(
    "/{resume_id}/pdf",
    operation_id="getResumePdf",
    response_class=Response,
    responses={
        200: {
            "description": "The PDF as it was uploaded, `inline` (an `attachment` with "
            "`download=true`) under the uploaded file name; never cached (`private, no-store`).",
            "content": {"application/pdf": {"schema": {"type": "string", "format": "binary"}}},
        },
        **problem_responses(404, 422),
    },
    dependencies=[READ],
)
async def get_resume_pdf(
    resume_id: uuid.UUID,
    download: Annotated[
        bool, Query(description="Send it as an attachment, to save, rather than to show.")
    ] = False,
    db: AsyncSession = Depends(tenant_db),
    scope: AccessScope = Depends(access_scope),
) -> Response:
    """A resume's original PDF (an application's is its `resume_id`). Follows the campaign's
    client: a resume outside the caller's clients, or unknown, is a 404 "Resume not found"; one
    whose file is no longer stored a 404 "Resume PDF not found"."""
    with errors_as_http(STATUS_CODES):
        pdf = await service.resume_pdf(db, scope, resume_id)
    return Response(
        content=pdf.content,
        media_type="application/pdf",
        headers={
            "Content-Disposition": content_disposition(
                "attachment" if download else "inline", pdf.filename
            ),
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )
