"""Contracts 3.4, 3.5, 3.18: the admins' list of scans, one scan's values, and edits."""

from datetime import date
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Header, Query, Request, Response

from app.auth.context import SignedIn
from app.core.paging import Cursor, Limit
from app.services import idempotency, scan_records

router = APIRouter(tags=["Scans"])


@router.get("/scans", operation_id="listScans")
async def list_scans(
    session: SignedIn,
    bu_id: UUID | None = None,
    review_status: Annotated[list[scan_records.StatusFilter] | None, Query()] = None,
    equipment_type_id: Annotated[list[UUID] | None, Query()] = None,
    captured_by: Annotated[list[UUID] | None, Query()] = None,
    q: Annotated[str | None, Query(max_length=200)] = None,
    since: Annotated[date | None, Query(alias="from")] = None,
    until: Annotated[date | None, Query(alias="to")] = None,
    sort: Literal["oldest_first", "newest_first"] = "newest_first",
    cursor: Cursor = None,
    limit: Limit = 25,
) -> scan_records.ScanPage:
    return await scan_records.list_scans(
        session,
        bu_id=bu_id,
        statuses=review_status,
        type_ids=equipment_type_id,
        captured_by=captured_by,
        q=q,
        since=since,
        until=until,
        newest_first=sort == "newest_first",
        cursor=cursor,
        limit=limit,
    )


@router.get("/scans/{scan_id}/record", operation_id="getScanRecord")
async def scan_record(
    scan_id: UUID, request: Request, session: SignedIn
) -> scan_records.ScanRecord:
    return await scan_records.record(session, scan_id, request.app.state.storage)


@router.post(
    "/scans/{scan_id}/edits",
    operation_id="editScan",
    status_code=201,
    response_model=scan_records.Edited,
)
async def edit_scan(
    scan_id: UUID,
    body: scan_records.EditInput,
    request: Request,
    session: SignedIn,
    idempotency_key: Annotated[UUID, Header()],
) -> Response:
    async def run() -> Response:
        return idempotency.json_response(await scan_records.edit(session, scan_id, body), 201)

    return await idempotency.once(session, request, idempotency_key, run)
