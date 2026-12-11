"""Offline capture pilot: protocol-2 scans in two tracks (docs/offline-queue-pilot/api.md).

1. Create: the capture ID is the idempotency key, and the contract chosen offline is pinned. A
   replay must match the stored create request exactly.
2. Text track: the sealed ML Kit text with every photo's SHA-256. One transaction writes the
   sidecars, attempt 1, the extraction job, the audit row and the text receipt; then 202.
3. Photo track: each audit photo must match its declared digest; it is written once to a key
   named by that digest. photos-complete issues the photo receipt once, under a lock on the scan.

Acknowledge only what is durable: every receipt is written in the same transaction as the
state it reports, and a replay returns the stored receipt.
"""

from datetime import UTC, datetime
from typing import Any, Literal
from uuid import UUID

from botocore.exceptions import BotoCoreError, ClientError
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, ValidationError

from app.auth.context import Session
from app.core import storage as object_storage
from app.core.problems import ProblemError
from app.core.storage import StorageConfig
from app.repositories import audit
from app.repositories import offline_capture as repo
from app.repositories import scans as scan_repo
from app.services import ocr_sidecar, scans

PROTOCOL = 2


class OfflineScanCreate(BaseModel):
    client_capture_id: UUID
    equipment_type_id: UUID
    contract_id: UUID  # the contract the phone chose offline
    location_node_id: UUID
    expected_photo_count: int = Field(ge=1, le=4)
    captured_at: AwareDatetime  # the phone's clock; the server keeps its own received time
    retake_of_scan_id: UUID | None = None


class PhotoDigest(BaseModel):
    photo_no: int
    sha256: str


class TextReceipt(BaseModel):
    model_config = ConfigDict(json_schema_serialization_defaults_required=True)

    kind: Literal["text"] = "text"
    scan_id: UUID
    record_no: str
    attempt_no: int | None  # None: kept as unreadable, no extraction job
    contract_id: UUID
    sealed_sha256: str
    photos: list[PhotoDigest]
    unreadable: bool = False
    unreadable_reason: str | None = None
    received_at: datetime


class PhotoReceipt(BaseModel):
    model_config = ConfigDict(json_schema_serialization_defaults_required=True)

    kind: Literal["photos"] = "photos"
    scan_id: UUID
    photos: list[PhotoDigest]
    completed_at: datetime


class Receipts(BaseModel):
    scan_id: UUID
    audit_photos_complete: bool
    text: TextReceipt | None
    photos: PhotoReceipt | None


def _snapshot(bu_id: UUID, body: OfflineScanCreate) -> dict[str, Any]:
    return {"bu_id": str(bu_id), **body.model_dump(mode="json")}


async def create(
    session: Session,
    bu_id: UUID,
    body: OfflineScanCreate,
    idempotency_key: UUID,
    storage: StorageConfig | None,
) -> tuple[scans.Scan, bool]:
    """Returns (scan, created). A scan the phone must repair gets 409 with a stable code:
    contract-not-authorised, location-not-published, invalid-state or forbidden."""
    caller = session.caller
    if bu_id not in caller.units("field_technician"):
        raise ProblemError(403, "forbidden")
    if idempotency_key != body.client_capture_id:
        raise ProblemError(400, "validation", "Idempotency-Key must equal client_capture_id.")
    snapshot = _snapshot(bu_id, body)
    await scan_repo.lock_capture(session.conn, caller.tenant_id, body.client_capture_id)
    existing = await scan_repo.by_capture_id(session.conn, caller.tenant_id, body.client_capture_id)
    if existing is not None:
        state = await repo.capture_state(session.conn, existing["scan_id"])
        same = (
            state is not None
            and state["capture_protocol"] == PROTOCOL
            and state["technician_id"] == caller.user_id
            and state["create_snapshot"] == snapshot
        )
        if not same:
            raise ProblemError(
                409, "idempotency-conflict", "This capture was already sent with other details."
            )
        return await scans.get(session, existing["scan_id"], storage), False

    kind = await repo.chosen_contract(session.conn, bu_id, body.equipment_type_id, body.contract_id)
    if kind is None:
        raise ProblemError(
            409,
            "contract-not-authorised",
            "The equipment type chosen on the phone is no longer published with this contract.",
        )
    path = await scan_repo.published_node_path(session.conn, bu_id, body.location_node_id)
    if path is None:
        raise ProblemError(
            409, "location-not-published", "This location isn't in the unit's published tree."
        )
    if body.retake_of_scan_id is not None:
        original = await scan_repo.scan_for_update(session.conn, body.retake_of_scan_id)
        retakeable = original is not None and (
            original["technician_id"] == caller.user_id
            and (
                original["review_status"] == "rejected"
                or (
                    original["review_status"] == "draft"
                    and original["processing_status"] in ("failed", "retake_required")
                )
            )
        )
        if original is None or not retakeable:
            raise ProblemError(409, "invalid-state", "This scan can't be retaken now.")
        await scan_repo.close(session.conn, original["scan_id"])

    scan_id = await repo.insert_scan(
        session.conn,
        tenant_id=caller.tenant_id,
        bu_id=bu_id,
        process_id=kind["process_id"],
        record_no=await scan_repo.next_record_no(session.conn, caller.tenant_id),
        client_capture_id=body.client_capture_id,
        technician_id=caller.user_id,
        equipment_type_id=body.equipment_type_id,
        contract_id=body.contract_id,
        location_node_id=body.location_node_id,
        location_path=path,
        retake_of_scan_id=body.retake_of_scan_id,
        captured_at=body.captured_at,
        expected_photo_count=body.expected_photo_count,
        snapshot=snapshot,
    )
    await scan_repo.count_quota(session.conn, caller.tenant_id, bu_id)
    return await scans.get(session, scan_id, storage), True


async def _own_offline_scan(session: Session, scan_id: UUID) -> dict[str, Any]:
    """The caller's own protocol-2 scan, locked; 404 if they can't see it."""
    row = await repo.capture_state(session.conn, scan_id)
    if row is None:
        raise ProblemError(404, "not-found")
    if row["technician_id"] != session.caller.user_id:
        raise ProblemError(403, "forbidden")
    if row["bu_id"] not in session.caller.units("field_technician"):
        raise ProblemError(403, "forbidden")
    if row["capture_protocol"] != PROTOCOL:
        raise ProblemError(409, "invalid-state", "This scan was not created for offline capture.")
    return row


def _parse(raw: bytes) -> ocr_sidecar.SealedText:
    try:
        return ocr_sidecar.SealedText.model_validate_json(raw)
    except ValidationError as exc:
        first = exc.errors()[0]
        where = ".".join(str(p) for p in first.get("loc", ()))
        raise ProblemError(400, "validation", f"Sealed text: {where} {first['msg']}") from None


async def send_text(session: Session, scan_id: UUID, raw: bytes) -> TextReceipt:
    """The text track. Safe to repeat: the same bytes return the same receipt; different bytes
    are refused, because the text was sealed on the phone."""
    sealed_sha = ocr_sidecar.sha256_hex(raw)
    row = await _own_offline_scan(session, scan_id)
    stored = await repo.receipt(session.conn, scan_id, "text")
    if stored is not None:
        if stored["sealed_sha256"] != sealed_sha:
            raise ProblemError(
                409, "sealed-text-conflict", "This scan's text was already received, sealed."
            )
        return TextReceipt.model_validate(stored)
    sealed = _parse(raw)
    if row["review_status"] != "draft" or row["processing_status"] != "uploading":
        raise ProblemError(409, "invalid-state", "This scan isn't waiting for its text.")
    if sealed.contract_id != row["contract_id"]:
        raise ProblemError(409, "contract-mismatch", "The text was sealed for another contract.")
    if len(sealed.photos) != row["expected_photo_count"]:
        raise ProblemError(
            409, "photo-count-mismatch", "The text names a different number of photos."
        )
    cap = ocr_sidecar.limits()
    problems = ocr_sidecar.limit_problems(sealed, len(raw), cap)
    if problems:
        raise ProblemError(413, "sealed-text-too-large", "; ".join(problems))

    tenant_id = row["tenant_id"]
    for photo in sealed.photos:
        await repo.save_photo_text(
            session.conn,
            tenant_id=tenant_id,
            scan_id=scan_id,
            photo_no=photo.photo_no,
            format_version=sealed.format_version,
            jpeg_sha256=photo.jpeg_sha256,
            sidecar=photo.model_dump(mode="json"),
            line_count=len(photo.lines()),
            barcode_count=len(photo.barcodes),
        )
    if sealed.unreadable:
        # Kept as unreadable: no extraction job and no attempt. The digests are recorded so the
        # photo track can still verify each audit photo; the scan goes to review without values.
        await scan_repo.set_processing(session.conn, scan_id, "ready_to_review")
        attempt_no = None
        summary = (
            f"Scan {row['record_no']}: kept as unreadable ({sealed.unreadable_reason});"
            " sent for review without extraction"
        )
    else:
        await repo.start_ocr_attempt(
            session.conn,
            tenant_id=tenant_id,
            scan_id=scan_id,
            attempt_no=1,
            contract_id=row["contract_id"],
            trigger="first",
            ambiguous_allowance=cap.ambiguous_allowance,
            malformed_allowance=cap.malformed_allowance,
        )
        attempt_no = 1
        summary = f"Scan {row['record_no']}: label text received; extraction queued"
    receipt = TextReceipt(
        scan_id=scan_id,
        record_no=row["record_no"],
        attempt_no=attempt_no,
        contract_id=row["contract_id"],
        sealed_sha256=sealed_sha,
        photos=[PhotoDigest(photo_no=p.photo_no, sha256=p.jpeg_sha256) for p in sealed.photos],
        unreadable=sealed.unreadable,
        unreadable_reason=sealed.unreadable_reason,
        received_at=datetime.now(UTC),
    )
    await audit.record(
        session.conn,
        tenant_id=tenant_id,
        actor_user_id=session.caller.user_id,
        category="capture",
        action="scan.unreadable_received" if sealed.unreadable else "scan.text_received",
        summary=summary,
        bu_id=row["bu_id"],
        object_type="scan",
        object_id=scan_id,
    )
    await repo.save_receipt(
        session.conn,
        tenant_id=tenant_id,
        scan_id=scan_id,
        kind="text",
        body=receipt.model_dump(mode="json"),
    )
    return receipt


async def upload_audit_photo(
    session: Session,
    scan_id: UUID,
    photo_no: int,
    body: bytes,
    content_digest: str,
    storage: StorageConfig | None,
) -> None:
    """The photo track: the photo must match the digest the text declared for its slot. It is
    stored write-once at tenant/unit/scan/slot/<sha256>.jpg; the same bytes again succeed."""
    row = await _own_offline_scan(session, scan_id)
    text = await repo.receipt(session.conn, scan_id, "text")
    if text is None:
        raise ProblemError(409, "text-not-received", "Send the scan's text before its photos.")
    declared = {p["photo_no"]: p["sha256"] for p in text["photos"]}
    if photo_no not in declared:
        raise ProblemError(409, "photo-not-declared", "The scan's text names no such photo.")
    if len(body) > scans.MAX_PHOTO_BYTES:
        raise ProblemError(400, "photo-too-large", "A photo can be at most 2 MB.")
    if not body.startswith(scans.JPEG_START):
        raise ProblemError(400, "validation", "The photo must be a JPEG.")
    digest = ocr_sidecar.sha256_hex(body)
    if bytes.fromhex(digest) != scans._digest(content_digest):
        raise ProblemError(400, "digest-mismatch", "The photo doesn't match its Content-Digest.")
    if digest != declared[photo_no]:
        raise ProblemError(
            409, "photo-digest-mismatch", "This isn't the photo the scan's text was read from."
        )
    bound = {p["photo_no"]: p for p in await repo.bound_photos(session.conn, scan_id)}
    if photo_no in bound:
        return  # bound before with the same digest (the slot only accepts the declared one)
    if storage is None:
        raise ProblemError(503, "service-unavailable", "Photo storage isn't available.")
    key = f"{row['tenant_id']}/{row['bu_id']}/{scan_id}/{photo_no}/{digest}.jpg"
    try:
        await object_storage.put(storage, key, body, "image/jpeg")
    except (BotoCoreError, ClientError) as e:
        # MinIO down or refusing: only the photo track waits; the phone retries the same bytes.
        raise ProblemError(503, "service-unavailable", "Photo storage isn't available.") from e
    await repo.bind_photo(
        session.conn,
        tenant_id=row["tenant_id"],
        scan_id=scan_id,
        photo_no=photo_no,
        object_key=key,
        sha256=digest,
    )


async def photos_complete(session: Session, scan_id: UUID) -> PhotoReceipt:
    """Issues the photo receipt once every declared slot is bound. Under the scan's lock, so
    two final uploads landing together still give exactly one receipt."""
    row = await _own_offline_scan(session, scan_id)
    stored = await repo.receipt(session.conn, scan_id, "photos")
    if stored is not None:
        return PhotoReceipt.model_validate(stored)
    text = await repo.receipt(session.conn, scan_id, "text")
    if text is None:
        raise ProblemError(409, "text-not-received", "Send the scan's text before its photos.")
    bound = {p["photo_no"]: p["sha256"] for p in await repo.bound_photos(session.conn, scan_id)}
    missing = [p["photo_no"] for p in text["photos"] if bound.get(p["photo_no"]) != p["sha256"]]
    if missing:
        raise ProblemError(
            409,
            "photos-missing",
            "Send every photo before completing: " + ", ".join(map(str, missing)) + ".",
            photos=missing,
        )
    receipt = PhotoReceipt(
        scan_id=scan_id,
        photos=[PhotoDigest(photo_no=n, sha256=s) for n, s in sorted(bound.items())],
        completed_at=datetime.now(UTC),
    )
    await repo.mark_photos_complete(session.conn, scan_id)
    await audit.record(
        session.conn,
        tenant_id=row["tenant_id"],
        actor_user_id=session.caller.user_id,
        category="capture",
        action="scan.photos_received",
        summary=f"Scan {row['record_no']}: all audit photos received",
        bu_id=row["bu_id"],
        object_type="scan",
        object_id=scan_id,
    )
    await repo.save_receipt(
        session.conn,
        tenant_id=row["tenant_id"],
        scan_id=scan_id,
        kind="photos",
        body=receipt.model_dump(mode="json"),
    )
    return receipt


async def receipts(session: Session, scan_id: UUID) -> Receipts:
    """Both receipts, so a phone that lost a response can read it back."""
    await scans.visible_scan(session, scan_id)
    row = await repo.capture_state(session.conn, scan_id)
    if row is None:
        raise ProblemError(404, "not-found")
    text = await repo.receipt(session.conn, scan_id, "text")
    photos = await repo.receipt(session.conn, scan_id, "photos")
    return Receipts(
        scan_id=scan_id,
        audit_photos_complete=row["audit_photos_complete"],
        text=TextReceipt.model_validate(text) if text else None,
        photos=PhotoReceipt.model_validate(photos) if photos else None,
    )


class OfflineField(BaseModel):
    field_key: str
    label: str
    data_type: Literal["text", "number", "date", "dropdown", "boolean"]
    options: list[str] | None
    is_required: bool
    description: str | None
    barcode_sources: list[dict[str, Any]]


class OfflineType(BaseModel):
    type_id: UUID
    name: str
    contract_id: UUID  # the contract a scan captured offline pins
    fields: list[OfflineField]


class OfflineTypes(BaseModel):
    bu_id: UUID
    items: list[OfflineType]
    fetched_at: datetime


async def offline_types(session: Session, bu_id: UUID) -> OfflineTypes:
    """The unit's published types with their active contract, for the phone's offline cache
    (refreshed at sign-in, on resume and on a unit switch)."""
    if bu_id not in session.caller.units("field_technician"):
        raise ProblemError(403, "forbidden")
    rows = await repo.offline_types(session.conn, bu_id)
    return OfflineTypes(
        bu_id=bu_id,
        items=[OfflineType.model_validate(r) for r in rows],
        fetched_at=datetime.now(UTC),
    )
