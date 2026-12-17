"""The admins' view of scans (contracts 3.4, 3.5, 3.18): the list, one scan's values and edits.

A scan's current revision is its highest revision_no: the technician's submit, or the latest
admin edit after it."""

from datetime import date
from typing import Any
from uuid import UUID

from app.core.db import Conn
from app.core.timezone import from_day, to_day

NOT_SUBMITTED = "not_submitted"  # review_status is empty until the technician submits

_CURRENT = (
    " LEFT JOIN LATERAL (SELECT r.* FROM revision r WHERE r.scan_id = s.id"
    "   ORDER BY r.revision_no DESC LIMIT 1) cr ON true"
)


async def page(
    conn: Conn,
    *,
    units: list[UUID] | None,
    bu_id: UUID | None,
    statuses: list[str] | None,
    type_ids: list[UUID] | None,
    captured_by: list[UUID] | None,
    q: str | None,
    since: date | None,
    until: date | None,
    newest_first: bool,
    after: list[str] | None,
    limit: int,
) -> list[dict[str, Any]]:
    """By capture time. units=None: every unit RLS shows (the EA). q: the scan ID, the type,
    the technician, or a value in the current revision (the batch number lives there)."""
    where: list[str] = ["true"]
    params: list[object] = []
    if units is not None:
        where.append("s.bu_id = ANY(%s)")
        params.append(units)
    if bu_id:
        where.append("s.bu_id = %s")
        params.append(bu_id)
    if statuses:
        where.append(f"coalesce(s.review_status, '{NOT_SUBMITTED}') = ANY(%s)")
        params.append(statuses)
    if type_ids:
        where.append("s.equipment_type_id = ANY(%s::uuid[])")
        params.append(type_ids)
    if captured_by:
        where.append("s.technician_id = ANY(%s::uuid[])")
        params.append(captured_by)
    if q:
        where.append(
            "(s.record_no ILIKE %s OR et.name ILIKE %s OR tech.full_name ILIKE %s"
            " OR cr.values_json::text ILIKE %s)"
        )
        like = "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        # The scan ID is shown grouped (100 000 004 0): match it with or without the spaces.
        params += [like.replace(" ", ""), like, like, like]
    if since:
        where.append(from_day("s.captured_at"))
        params.append(since)
    if until:
        where.append(to_day("s.captured_at"))
        params.append(until)
    order, cmp = ("DESC", "<") if newest_first else ("ASC", ">")
    if after:
        where.append(f"(s.captured_at, s.id) {cmp} (%s::timestamptz, %s::uuid)")
        params += after
    cur = await conn.execute(
        "SELECT s.id AS scan_id, s.record_no, s.bu_id, b.name AS bu_name,"
        " et.name AS equipment_type_name, tech.full_name AS captured_by_name,"
        " s.location_path_snapshot AS location_path, s.processing_status, s.review_status,"
        " s.captured_at, first.submitted_at,"
        " CASE WHEN cr.origin = 'admin_edit' THEN editor.full_name END AS edited_by_name,"
        " CASE WHEN cr.origin = 'admin_edit' THEN cr.submitted_at END AS edited_at"
        f" FROM scan s JOIN business_unit b ON b.id = s.bu_id {_CURRENT}"
        " LEFT JOIN LATERAL (SELECT r.submitted_at FROM revision r WHERE r.scan_id = s.id"
        "   AND r.origin <> 'admin_edit' AND s.review_status IS NOT NULL"
        "   ORDER BY r.revision_no DESC LIMIT 1) first ON true"
        " LEFT JOIN equipment_type et ON et.id = s.equipment_type_id"
        " JOIN app_user tech ON tech.id = s.technician_id"
        " LEFT JOIN app_user editor ON editor.id = cr.submitted_by"
        f" WHERE {' AND '.join(where)} ORDER BY s.captured_at {order}, s.id {order} LIMIT %s",
        [*params, limit + 1],
    )
    return await cur.fetchall()


async def scan(conn: Conn, scan_id: UUID, *, lock: bool = False) -> dict[str, Any] | None:
    """The scan with its current revision (its columns are null before the first submit)."""
    cur = await conn.execute(
        "SELECT s.id AS scan_id, s.bu_id, s.record_no, s.technician_id, s.processing_status,"
        " s.review_status, s.contract_id, s.captured_at,"
        " s.location_path_snapshot AS location_path, s.equipment_type_id,"
        " et.name AS equipment_type_name, tech.full_name AS captured_by_name,"
        " cr.id AS revision_id, cr.revision_no"
        f" FROM scan s {_CURRENT}"
        " LEFT JOIN equipment_type et ON et.id = s.equipment_type_id"
        " JOIN app_user tech ON tech.id = s.technician_id"
        " WHERE s.id = %s" + (" FOR UPDATE OF s" if lock else ""),
        (scan_id,),
    )
    return await cur.fetchone()


async def fields(
    conn: Conn, scan_id: UUID, contract_id: UUID, revision_id: UUID | None
) -> list[dict[str, Any]]:
    """Every field of the scan's type, in order: what the AI read, and the current value."""
    cur = await conn.execute(
        "SELECT fd.field_key, fd.label, fd.data_type, fd.options, fd.is_required,"
        " fd.is_primary_key, av.id AS ai_field_value_id, av.value AS ai_value,"
        " av.confidence::float AS confidence, coalesce(av.flag_reasons, '{}') AS flag_reasons,"
        " rf.value, rf.verification_state, rf.unreadable_reason, rf.note"
        " FROM extraction_contract ec"
        " JOIN field_definition fd ON fd.type_version_id = ec.type_version_id"
        " LEFT JOIN revision_field rf ON rf.revision_id = %s AND rf.field_key = fd.field_key"
        " LEFT JOIN ai_field_value av ON av.field_definition_id = fd.id AND av.attempt_id = ("
        "   SELECT a.id FROM extraction_attempt a WHERE a.scan_id = %s"
        "   AND a.status = 'succeeded' ORDER BY a.attempt_no DESC LIMIT 1)"
        " WHERE ec.id = %s ORDER BY fd.sort_order, fd.created_at",
        (revision_id, scan_id, contract_id),
    )
    return await cur.fetchall()
