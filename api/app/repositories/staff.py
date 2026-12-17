"""Technicians of a unit (contract 1.18)."""

from typing import Any
from uuid import UUID

from app.core.db import Conn
from app.core.timezone import MONTH_START


async def technicians_page(
    conn: Conn, *, bu_id: UUID, after: list[str] | None, limit: int
) -> list[dict[str, Any]]:
    keyset = " AND (u.full_name, u.id) > (%(after_name)s, %(after_id)s::uuid)" if after else ""
    cur = await conn.execute(
        "SELECT u.id AS user_id, u.full_name, u.email, u.status, u.last_active_at,"
        " u.keycloak_user_id,"
        " (SELECT json_agg(json_build_object('bu_id', b.id, 'name', b.name) ORDER BY b.name)"
        "    FROM user_unit_role o JOIN business_unit b ON b.id = o.bu_id"
        "   WHERE o.user_id = u.id AND o.role = 'field_technician' AND o.removed_at IS NULL"
        " ) AS units,"
        " (SELECT count(*) FROM scan s WHERE s.technician_id = u.id AND s.bu_id = %(bu)s"
        f"    AND s.created_at >= {MONTH_START}) AS scans_this_month"
        " FROM app_user u"
        " JOIN user_unit_role r ON r.user_id = u.id AND r.bu_id = %(bu)s"
        "  AND r.role = 'field_technician' AND r.removed_at IS NULL"
        f" WHERE true{keyset}"
        " ORDER BY u.full_name, u.id LIMIT %(limit)s",
        {
            "bu": bu_id,
            "limit": limit + 1,
            "after_name": after[0] if after else None,
            "after_id": after[1] if after else None,
        },
    )
    return await cur.fetchall()
