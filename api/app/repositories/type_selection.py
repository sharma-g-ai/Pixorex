"""Queries for auto schema selection (experiment build, Nov 2026). Reads only existing
tables and columns: the data model is unchanged."""

from typing import Any
from uuid import UUID

from app.core.db import Conn
from app.repositories.scans import EXTRACTION_EVENT


async def unit_catalog(conn: Conn, bu_id: UUID) -> list[dict[str, Any]]:
    """The unit's published types with their active contract and fields, for the selection.
    Each: {"id", "name", "contract_id", "fields": [...]} (fields as contract_fields gives them)."""
    cur = await conn.execute(
        "SELECT DISTINCT ON (et.id) et.id, et.name, c.id AS contract_id, v.id AS version_id"
        " FROM equipment_type et JOIN equipment_type_version v ON v.equipment_type_id = et.id"
        " JOIN extraction_contract c ON c.type_version_id = v.id AND c.status = 'active'"
        " WHERE et.bu_id = %s AND et.status = 'published'"
        " ORDER BY et.id, c.created_at DESC",
        (bu_id,),
    )
    kinds = [dict(r) for r in await cur.fetchall()]
    kinds.sort(key=lambda k: str(k["name"]).casefold())
    for kind in kinds:
        cur = await conn.execute(
            "SELECT fd.id, fd.field_key, fd.label, fd.data_type, fd.options, fd.is_required,"
            " fd.description, fd.flag_below_confidence::float AS flag_below"
            " FROM field_definition fd WHERE fd.type_version_id = %s ORDER BY fd.sort_order",
            (kind.pop("version_id"),),
        )
        kind["fields"] = await cur.fetchall()
    return kinds


async def catch_all_type(conn: Conn, bu_id: UUID, name: str) -> dict[str, Any] | None:
    """The unit's published "Other equipment" type with its active contract (the type a scan
    starts with when the technician does not choose one)."""
    cur = await conn.execute(
        "SELECT et.id, et.process_id, c.id AS contract_id FROM equipment_type et"
        " JOIN equipment_type_version v ON v.equipment_type_id = et.id"
        " JOIN extraction_contract c ON c.type_version_id = v.id AND c.status = 'active'"
        " WHERE et.bu_id = %s AND et.status = 'published' AND lower(et.name) = lower(%s)"
        " ORDER BY c.created_at DESC LIMIT 1",
        (bu_id, name),
    )
    return await cur.fetchone()


async def approved_scans(conn: Conn, bu_id: UUID, limit: int = 300) -> list[dict[str, Any]]:
    """The unit's approved scans, newest first: the "similar approved scans" bank, each with
    the verified values of its approved revision (values_json: field_key -> value)."""
    cur = await conn.execute(
        "SELECT s.id AS scan_id, s.tenant_id, s.bu_id, s.equipment_type_id, rv.values_json"
        " FROM scan s LEFT JOIN LATERAL ("
        "  SELECT r.values_json FROM revision r JOIN review_decision d ON d.revision_id = r.id"
        "  WHERE r.scan_id = s.id AND d.is_current AND d.decision = 'approved'"
        "  ORDER BY r.revision_no DESC LIMIT 1) rv ON true"
        " WHERE s.bu_id = %s AND s.review_status = 'approved' ORDER BY s.updated_at DESC LIMIT %s",
        (bu_id, limit),
    )
    return await cur.fetchall()
    # PREVIOUS VERSION (before learning from approved scans): no verified values.
    # cur = await conn.execute(
    #     "SELECT id AS scan_id, tenant_id, bu_id, equipment_type_id FROM scan"
    #     " WHERE bu_id = %s AND review_status = 'approved' ORDER BY updated_at DESC LIMIT %s",
    #     (bu_id, limit),
    # )


async def attempt_trigger(conn: Conn, attempt_id: UUID) -> str | None:
    cur = await conn.execute("SELECT trigger FROM extraction_attempt WHERE id = %s", (attempt_id,))
    row = await cur.fetchone()
    return None if row is None else str(row["trigger"])


async def set_attempt_contract(conn: Conn, attempt_id: UUID, contract_id: UUID) -> None:
    """The attempt used the contract of the type picked automatically (FR-4.5: the attempt
    records the contract used)."""
    await conn.execute(
        "UPDATE extraction_attempt SET contract_id = %s, updated_at = now() WHERE id = %s",
        (contract_id, attempt_id),
    )


# GAPS FIX (1 Dec 2026): the type chosen after an "ask" reuses the asked attempt -------------


async def asked_attempt(conn: Conn, scan_id: UUID) -> dict[str, Any] | None:
    """The scan's latest attempt when it ended with the type asked: succeeded with no AI value
    saved (the worker saves none on "ask"; an attempt that read nothing ends as failed)."""
    cur = await conn.execute(
        "SELECT a.id AS attempt_id, a.attempt_no FROM extraction_attempt a"
        " WHERE a.scan_id = %s AND a.status = 'succeeded'"
        " AND a.attempt_no = (SELECT max(attempt_no) FROM extraction_attempt WHERE scan_id = %s)"
        " AND NOT EXISTS (SELECT 1 FROM ai_field_value v WHERE v.attempt_id = a.id)",
        (scan_id, scan_id),
    )
    return await cur.fetchone()


async def requeue_asked_attempt(
    conn: Conn, *, tenant_id: UUID, scan_id: UUID, attempt_id: UUID, contract_id: UUID
) -> None:
    """The asked attempt runs again with the chosen type's contract: no new attempt, so the
    technician's choice does not use one of the scan's 3. The event says the type was chosen,
    so the worker extracts without selecting again."""
    await conn.execute(
        "UPDATE extraction_attempt SET status = 'queued', contract_id = %s, detected_label = NULL,"
        " suggested_type_id = NULL, suggestion_confidence = NULL, tokens_in = NULL,"
        " tokens_out = NULL, updated_at = now() WHERE id = %s",
        (contract_id, attempt_id),
    )
    await conn.execute(
        "UPDATE scan SET processing_status = 'extracting', updated_at = now() WHERE id = %s",
        (scan_id,),
    )
    await conn.execute(
        "INSERT INTO outbox_event (tenant_id, event_type, payload) VALUES (%s, %s,"
        " jsonb_build_object('attempt_id', %s::text, 'scan_id', %s::text, 'type_chosen', true))",
        (tenant_id, EXTRACTION_EVENT, attempt_id, scan_id),
    )


async def record_no(conn: Conn, scan_id: UUID) -> str:
    cur = await conn.execute("SELECT record_no FROM scan WHERE id = %s", (scan_id,))
    row = await cur.fetchone()
    return "" if row is None else str(row["record_no"])


async def type_name(conn: Conn, type_id: UUID) -> str:
    cur = await conn.execute("SELECT name FROM equipment_type WHERE id = %s", (type_id,))
    row = await cur.fetchone()
    return "" if row is None else str(row["name"])
