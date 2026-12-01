"""Auto schema selection (experiment build): contracts/slice-s3-auto-schema-selection.yaml."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Header, Request, Response
from fastapi.responses import JSONResponse

from app.auth.context import SignedIn
from app.routers.scans import _scan_json
from app.services import idempotency, scans
from app.services import type_selection as selection

router = APIRouter(tags=["Capture"])


@router.post(
    "/business-units/{bu_id}/scans/auto-type",
    operation_id="createScanAutoType",
    status_code=201,
    response_model=scans.Scan,
    responses={200: {"description": "Same capture again: the first scan", "model": scans.Scan}},
)
async def create_scan_auto_type(
    bu_id: UUID,
    body: selection.AutoScanCreate,
    request: Request,
    session: SignedIn,
    idempotency_key: Annotated[UUID, Header()],
) -> JSONResponse:
    scan, created = await selection.create(
        session, bu_id, body, idempotency_key, request.app.state.storage
    )
    return JSONResponse(_scan_json(scan), status_code=201 if created else 200)


@router.get(
    "/scans/{scan_id}/type-selection",
    operation_id="getScanTypeSelection",
    response_model=selection.TypeSelection,
)
async def get_scan_type_selection(
    scan_id: UUID, request: Request, session: SignedIn
) -> selection.TypeSelection:
    return await selection.get(session, scan_id, request.app.state.storage)


# GAPS FIX (1 Dec 2026): the technician's choice after an "ask" reuses the asked attempt.
@router.post(
    "/scans/{scan_id}/type-selection/choice",
    operation_id="chooseScanType",
    status_code=202,
    response_model=scans.AttemptSummary,
)
async def choose_scan_type(
    scan_id: UUID,
    body: selection.TypeChoice,
    request: Request,
    session: SignedIn,
    idempotency_key: Annotated[UUID, Header()],
) -> Response:
    async def run() -> Response:
        return idempotency.json_response(await selection.choose(session, scan_id, body), 202)

    return await idempotency.once(session, request, idempotency_key, run)
