"""Contracts 3.1, 3.2: a technician's own scans."""

from datetime import date
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Header, Query, Request, Response

from app.auth.context import SignedIn
from app.core.paging import Cursor, Limit
from app.services import idempotency, my_scans

router = APIRouter(tags=["My Scans"])


@router.get("/me/scans", operation_id="listMyScans")
async def list_my_scans(
    request: Request,
    session: SignedIn,
    bu_id: UUID | None = None,
    tab: Literal["all", "needs_action", "in_progress", "submitted"] | None = None,
    review_status: str | None = None,
    equipment_type_id: UUID | None = None,
    from_: Annotated[date | None, Query(alias="from")] = None,
    to: date | None = None,
    q: str | None = None,
    cursor: Cursor = None,
    limit: Limit = 25,
) -> my_scans.MyScanPage:
    return await my_scans.list_mine(
        session,
        tab=tab,
        bu_id=bu_id,
        review_status=review_status,
        equipment_type_id=equipment_type_id,
        from_=from_,
        to=to,
        q=q,
        cursor=cursor,
        limit=limit,
        storage=request.app.state.storage,
    )


@router.post(
    "/scans/{scan_id}/revisions",
    operation_id="submitRevision",
    status_code=201,
    response_model=my_scans.Revision,
)
async def submit_revision(
    scan_id: UUID,
    body: my_scans.RevisionInput,
    request: Request,
    session: SignedIn,
    idempotency_key: Annotated[UUID, Header()],
) -> Response:
    async def run() -> Response:
        return idempotency.json_response(await my_scans.submit(session, scan_id, body), 201)

    return await idempotency.once(session, request, idempotency_key, run)
