"""Offline capture pilot (contracts/slice-oq-offline-capture.yaml): text track and photo track."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Header, Path, Request, Response
from fastapi.responses import JSONResponse

from app.auth.context import SignedIn
from app.core.problems import ProblemError
from app.routers.scans import _limited_body, _scan_json
from app.services import ocr_sidecar, offline_capture, scans

router = APIRouter(tags=["Offline capture (pilot)"])


@router.get(
    "/business-units/{bu_id}/offline-types",
    operation_id="getOfflineTypes",
    response_model=offline_capture.OfflineTypes,
)
async def get_offline_types(bu_id: UUID, session: SignedIn) -> offline_capture.OfflineTypes:
    return await offline_capture.offline_types(session, bu_id)


@router.post(
    "/business-units/{bu_id}/offline-scans",
    operation_id="createOfflineScan",
    status_code=201,
    response_model=scans.Scan,
    responses={200: {"description": "Same capture again: the first scan", "model": scans.Scan}},
)
async def create_offline_scan(
    bu_id: UUID,
    body: offline_capture.OfflineScanCreate,
    request: Request,
    session: SignedIn,
    idempotency_key: Annotated[UUID, Header()],
) -> JSONResponse:
    scan, created = await offline_capture.create(
        session, bu_id, body, idempotency_key, request.app.state.storage
    )
    return JSONResponse(_scan_json(scan), status_code=201 if created else 200)


async def _sealed_body(request: Request) -> bytes:
    """The raw bytes: their SHA-256 is what makes a replay identical."""
    if request.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
        raise ProblemError(400, "validation", "Send the sealed text as application/json.")
    cap = ocr_sidecar.limits().sidecar_max_scan_bytes
    data = bytearray()
    async for chunk in request.stream():
        data += chunk
        if len(data) > cap:
            raise ProblemError(
                413, "sealed-text-too-large", f"The sealed text is over {cap} bytes."
            )
    return bytes(data)


@router.post(
    "/scans/{scan_id}/ocr-extract",
    operation_id="sendScanText",
    status_code=202,
    response_model=offline_capture.TextReceipt,
    openapi_extra={
        "requestBody": {
            "required": True,
            # Top level only; the full shape: SealedText in contracts/slice-oq-offline-capture.yaml
            "content": {
                "application/json": {
                    "schema": {
                        "type": "object",
                        "required": ["format_version", "contract_id", "photos"],
                        "properties": {
                            "format_version": {"type": "integer"},
                            "contract_id": {"type": "string", "format": "uuid"},
                            "photos": {"type": "array", "items": {"type": "object"}},
                            "unreadable": {"type": "boolean", "default": False},
                            "unreadable_reason": {"type": ["string", "null"]},
                        },
                    }
                }
            },
        }
    },
)
async def send_scan_text(
    scan_id: UUID, request: Request, session: SignedIn
) -> offline_capture.TextReceipt:
    return await offline_capture.send_text(session, scan_id, await _sealed_body(request))


@router.put(
    "/scans/{scan_id}/audit-photos/{photo_no}",
    operation_id="uploadAuditPhoto",
    status_code=204,
    response_class=Response,
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {"image/jpeg": {"schema": {"type": "string", "format": "binary"}}},
        }
    },
)
async def upload_audit_photo(
    scan_id: UUID,
    photo_no: Annotated[int, Path(ge=1, le=4)],
    request: Request,
    session: SignedIn,
    content_digest: Annotated[str, Header()],
) -> Response:
    if request.headers.get("content-type", "").split(";")[0].strip().lower() != "image/jpeg":
        raise ProblemError(400, "validation", "Send the photo as image/jpeg.")
    body = await _limited_body(request)
    await offline_capture.upload_audit_photo(
        session, scan_id, photo_no, body, content_digest, request.app.state.storage
    )
    return Response(status_code=204)


@router.post(
    "/scans/{scan_id}/photos-complete",
    operation_id="completeAuditPhotos",
    response_model=offline_capture.PhotoReceipt,
)
async def complete_audit_photos(scan_id: UUID, session: SignedIn) -> offline_capture.PhotoReceipt:
    return await offline_capture.photos_complete(session, scan_id)


@router.get(
    "/scans/{scan_id}/receipts",
    operation_id="getScanReceipts",
    response_model=offline_capture.Receipts,
)
async def get_scan_receipts(scan_id: UUID, session: SignedIn) -> offline_capture.Receipts:
    return await offline_capture.receipts(session, scan_id)
