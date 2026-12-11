"""Offline capture pilot data: protocol-2 scans, sealed OCR text, receipts, audit photo slots.

Shares scan lookups with repositories/scans.py; everything here is for capture_protocol 2.
"""

import json
from datetime import datetime
from typing import Any
from uuid import UUID

from app.core.db import Conn

OCR_EVENT = "extraction.ocr_run"  # the worker reads the sealed text, one text-only call


async def capture_state(conn: Conn, scan_id: UUID) -> dict[str, Any] | None:
    """The protocol fields of a scan the caller can see (RLS), locked."""
    cur = await conn.execute(
        "SELECT id AS scan_id, tenant_id, bu_id, technician_id, record_no, contract_id,"
        " capture_protocol, expected_photo_count, create_snapshot, audit_photos_complete,"
        " processing_status, review_status FROM scan WHERE id = %s FOR UPDATE",
        (scan_id,),
    )
    return await cur.fetchone()


async def chosen_contract(
    conn: Conn, bu_id: UUID, type_id: UUID, contract_id: UUID
) -> dict[str, Any] | None:
    """The contract the phone chose offline, if it is still active for this type, and the type
    is still published in the unit. A newer contract does not replace it."""
    cur = await conn.execute(
        "SELECT et.id, et.process_id, c.id AS contract_id FROM equipment_type et"
        " JOIN equipment_type_version v ON v.equipment_type_id = et.id"
        " JOIN extraction_contract c ON c.type_version_id = v.id"
        " WHERE et.id = %s AND et.bu_id = %s AND et.status = 'published'"
        " AND c.id = %s AND c.status = 'active'",
        (type_id, bu_id, contract_id),
    )
    return await cur.fetchone()


async def insert_scan(
    conn: Conn,
    *,
    tenant_id: UUID,
    bu_id: UUID,
    process_id: UUID,
    record_no: str,
    client_capture_id: UUID,
    technician_id: UUID,
    equipment_type_id: UUID,
    contract_id: UUID,
    location_node_id: UUID,
    location_path: str,
    retake_of_scan_id: UUID | None,
    captured_at: datetime,
    expected_photo_count: int,
    snapshot: dict[str, Any],
) -> UUID:
    cur = await conn.execute(
        "INSERT INTO scan (tenant_id, bu_id, process_id, record_no, client_capture_id,"
        " technician_id, equipment_type_id, contract_id, location_node_id,"
        " location_path_snapshot, retake_of_scan_id, captured_at, capture_protocol,"
        " expected_photo_count, create_snapshot)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 2, %s, %s) RETURNING id",
        (
            tenant_id,
            bu_id,
            process_id,
            record_no,
            client_capture_id,
            technician_id,
            equipment_type_id,
            contract_id,
            location_node_id,
            location_path,
            retake_of_scan_id,
            captured_at,
            expected_photo_count,
            json.dumps(snapshot),
        ),
    )
    row = await cur.fetchone()
    if row is None:
        raise RuntimeError("INSERT ... RETURNING returned no row")
    scan_id: UUID = row["id"]
    return scan_id


async def save_photo_text(
    conn: Conn,
    *,
    tenant_id: UUID,
    scan_id: UUID,
    photo_no: int,
    format_version: int,
    jpeg_sha256: str,
    sidecar: dict[str, Any],
    line_count: int,
    barcode_count: int,
) -> None:
    await conn.execute(
        "INSERT INTO scan_photo_ocr (tenant_id, scan_id, photo_no, format_version, jpeg_sha256,"
        " sidecar, line_count, barcode_count) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
        (
            tenant_id,
            scan_id,
            photo_no,
            format_version,
            jpeg_sha256,
            json.dumps(sidecar),
            line_count,
            barcode_count,
        ),
    )


async def photo_texts(conn: Conn, scan_id: UUID) -> list[dict[str, Any]]:
    cur = await conn.execute(
        "SELECT photo_no, jpeg_sha256, sidecar FROM scan_photo_ocr WHERE scan_id = %s"
        " ORDER BY photo_no",
        (scan_id,),
    )
    return await cur.fetchall()


async def receipt(conn: Conn, scan_id: UUID, kind: str) -> dict[str, Any] | None:
    cur = await conn.execute(
        "SELECT receipt FROM scan_upload_receipt WHERE scan_id = %s AND kind = %s",
        (scan_id, kind),
    )
    row = await cur.fetchone()
    return row["receipt"] if row else None


async def save_receipt(
    conn: Conn, *, tenant_id: UUID, scan_id: UUID, kind: str, body: dict[str, Any]
) -> None:
    await conn.execute(
        "INSERT INTO scan_upload_receipt (tenant_id, scan_id, kind, receipt)"
        " VALUES (%s, %s, %s, %s)",
        (tenant_id, scan_id, kind, json.dumps(body)),
    )


async def start_ocr_attempt(
    conn: Conn,
    *,
    tenant_id: UUID,
    scan_id: UUID,
    attempt_no: int,
    contract_id: UUID,
    trigger: str,
    ambiguous_allowance: int,
    malformed_allowance: int,
) -> UUID:
    """A queued text-only attempt, the scan moved to extracting, and its outbox job with a
    fresh retry window, in the caller's transaction."""
    cur = await conn.execute(
        "INSERT INTO extraction_attempt (tenant_id, scan_id, attempt_no, contract_id, trigger,"
        " input_kind) VALUES (%s, %s, %s, %s, %s, 'ocr_text') RETURNING id",
        (tenant_id, scan_id, attempt_no, contract_id, trigger),
    )
    row = await cur.fetchone()
    if row is None:
        raise RuntimeError("INSERT ... RETURNING returned no row")
    attempt_id: UUID = row["id"]
    await conn.execute(
        "UPDATE scan SET processing_status = 'extracting', updated_at = now() WHERE id = %s",
        (scan_id,),
    )
    await conn.execute(
        "INSERT INTO outbox_event (tenant_id, event_type, payload, retry_window_started_at,"
        " ambiguous_left, malformed_left) VALUES (%s, %s,"
        " jsonb_build_object('attempt_id', %s::text, 'scan_id', %s::text), now(), %s, %s)",
        (tenant_id, OCR_EVENT, attempt_id, scan_id, ambiguous_allowance, malformed_allowance),
    )
    return attempt_id


async def bound_photos(conn: Conn, scan_id: UUID) -> list[dict[str, Any]]:
    cur = await conn.execute(
        "SELECT photo_no, sha256, object_key FROM scan_photo WHERE scan_id = %s ORDER BY photo_no",
        (scan_id,),
    )
    return await cur.fetchall()


async def bind_photo(
    conn: Conn, *, tenant_id: UUID, scan_id: UUID, photo_no: int, object_key: str, sha256: str
) -> None:
    """Binds a verified audit photo to its slot, once."""
    await conn.execute(
        "INSERT INTO scan_photo (tenant_id, scan_id, photo_no, object_key, sha256)"
        " VALUES (%s, %s, %s, %s, %s) ON CONFLICT (scan_id, photo_no) DO NOTHING",
        (tenant_id, scan_id, photo_no, object_key, sha256),
    )


async def mark_photos_complete(conn: Conn, scan_id: UUID) -> None:
    await conn.execute(
        "UPDATE scan SET audit_photos_complete = true, updated_at = now() WHERE id = %s",
        (scan_id,),
    )


async def offline_types(conn: Conn, bu_id: UUID) -> list[dict[str, Any]]:
    """The unit's published types, each with its active contract (newest) and its fields, for
    the phone's offline cache."""
    cur = await conn.execute(
        "SELECT DISTINCT ON (et.id) et.id AS type_id, et.name, c.id AS contract_id,"
        " v.id AS type_version_id FROM equipment_type et"
        " JOIN equipment_type_version v ON v.equipment_type_id = et.id"
        " JOIN extraction_contract c ON c.type_version_id = v.id AND c.status = 'active'"
        " WHERE et.bu_id = %s AND et.status = 'published'"
        " ORDER BY et.id, c.created_at DESC",
        (bu_id,),
    )
    types = await cur.fetchall()
    if not types:
        return []
    cur = await conn.execute(
        "SELECT type_version_id, field_key, label, data_type, options, is_required, description,"
        " barcode_sources FROM field_definition WHERE type_version_id = ANY(%s)"
        " ORDER BY sort_order",
        ([t["type_version_id"] for t in types],),
    )
    fields: dict[UUID, list[dict[str, Any]]] = {}
    for f in await cur.fetchall():
        fields.setdefault(f.pop("type_version_id"), []).append(f)
    return sorted(
        (
            {
                "type_id": t["type_id"],
                "name": t["name"],
                "contract_id": t["contract_id"],
                "fields": fields.get(t["type_version_id"], []),
            }
            for t in types
        ),
        key=lambda t: str(t["name"]).casefold(),
    )
