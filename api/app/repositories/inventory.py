"""Inventory (contracts 3.29-3.31): submitted scans of one type, grouped by the value of the
type's count field (field_definition.is_primary_key, migration 0011).

Nothing is stored for it: every count is read from the scans' current revisions, so an admin
edit or a new submit shows at once."""

from datetime import date
from typing import Any
from uuid import UUID

from app.core.db import Conn
from app.core.timezone import from_day, to_day

DETAIL_COLUMNS = 3  # the type's first fields, shown beside the count
# SQL: the spelling most scans of a value use; capitals win a tie (they sort first in "C").
_USUAL = 'mode() WITHIN GROUP (ORDER BY written COLLATE "C")'


def _norm(expr: str) -> str:
    """SQL: the form two spellings of one value share. Case and spaces never count ("b-1023 "
    is B-1023); for a number field neither do trailing zeros (17 is 17.0)."""
    bare = f"regexp_replace({expr}, '\\s+', '', 'g')"
    return (
        f"CASE WHEN %(is_number)s AND {bare} ~ '^[+-]?[0-9]+([.][0-9]+)?$'"
        f" THEN trim_scale(({bare})::numeric)::text ELSE upper({bare}) END"
    )


async def counted_types(conn: Conn, bu_id: UUID) -> list[dict[str, Any]]:
    """The unit's published types that have a count field, the one scans take now first."""
    cur = await conn.execute(
        "SELECT et.id AS equipment_type_id, et.name, fd.field_key, fd.label AS count_field_label,"
        " fd.data_type = 'number' AS is_number, v.id AS version_id"
        " FROM equipment_type et JOIN equipment_type_version v ON v.equipment_type_id = et.id"
        " JOIN field_definition fd ON fd.type_version_id = v.id AND fd.is_primary_key"
        " WHERE et.bu_id = %s AND et.status = 'published' ORDER BY v.published_at DESC, et.id",
        (bu_id,),
    )
    return await cur.fetchall()


async def detail_fields(conn: Conn, version_id: UUID) -> list[dict[str, Any]]:
    cur = await conn.execute(
        "SELECT field_key, label FROM field_definition WHERE type_version_id = %s"
        " AND NOT is_primary_key ORDER BY sort_order, created_at LIMIT %s",
        (version_id, DETAIL_COLUMNS),
    )
    return await cur.fetchall()


def _filters(
    kind: dict[str, Any],
    bu_id: UUID,
    *,
    place: str | None,
    since: date | None,
    until: date | None,
) -> tuple[str, dict[str, Any]]:
    """place: the id path of a location; the places inside it count too."""
    where = ["s.bu_id = %(bu_id)s", "s.equipment_type_id = %(type_id)s"]
    params: dict[str, Any] = {
        "bu_id": bu_id,
        "type_id": kind["equipment_type_id"],
        "field_key": kind["field_key"],
        "is_number": kind["is_number"],
    }
    if place:
        where.append("starts_with(n.path || '/', %(place)s || '/')")
        params["place"] = place
    if since:
        where.append(from_day("s.captured_at").replace("%s", "%(since)s"))
        params["since"] = since
    if until:
        where.append(to_day("s.captured_at").replace("%s", "%(until)s"))
        params["until"] = until
    return " AND ".join(where), params


def _scans(
    kind: dict[str, Any],
    bu_id: UUID,
    *,
    place: str | None = None,
    since: date | None = None,
    until: date | None = None,
) -> tuple[str, dict[str, Any]]:
    """SQL of the submitted scans that count, one row each, with the value as written and the
    form it is grouped by."""
    where, params = _filters(kind, bu_id, place=place, since=since, until=until)
    written = "btrim(cr.values_json ->> %(field_key)s)"
    sql = (
        "SELECT s.id, s.record_no, s.captured_at, s.technician_id,"
        f" s.location_path_snapshot AS place, {written} AS written, {_norm(written)} AS value_key,"
        " cr.values_json AS vals FROM scan s"
        " JOIN location_node n ON n.id = s.location_node_id"
        " JOIN LATERAL (SELECT r.values_json FROM revision r WHERE r.scan_id = s.id"
        "   ORDER BY r.revision_no DESC LIMIT 1) cr ON true"
        f" WHERE s.review_status = 'submitted' AND {where} AND {written} <> ''"
    )
    return sql, params


# How each sort orders the groups, and which come after a cursor (key, value_key). The value
# key breaks ties, so a page never repeats or skips a group.
SORTS: dict[str, tuple[str, str, str]] = {
    # sort: (ORDER BY, rows after the cursor, the cursor key's SQL type)
    "count_desc": ("n DESC, value_key", "n < %(k)s OR (n = %(k)s AND value_key > %(key)s)", "int"),
    "count_asc": ("n, value_key", "n > %(k)s OR (n = %(k)s AND value_key > %(key)s)", "int"),
    "last_scanned_desc": (
        "last_scanned_at DESC, value_key",
        "last_scanned_at < %(k)s OR (last_scanned_at = %(k)s AND value_key > %(key)s)",
        "timestamptz",
    ),
    "last_scanned_asc": (
        "last_scanned_at, value_key",
        "last_scanned_at > %(k)s OR (last_scanned_at = %(k)s AND value_key > %(key)s)",
        "timestamptz",
    ),
    "value_asc": ("value_key", "value_key > %(key)s", "text"),
    "value_desc": ("value_key DESC", "value_key < %(key)s", "text"),
}


def sort_key(sort: str, row: dict[str, Any]) -> Any:
    """The value a cursor keeps for a row under this sort."""
    if sort.startswith("count"):
        return row["n"]
    if sort.startswith("last_scanned"):
        return row["last_scanned_at"].isoformat()
    return row["value_key"]


async def groups(
    conn: Conn,
    kind: dict[str, Any],
    bu_id: UUID,
    *,
    columns: list[str],
    place: str | None,
    since: date | None,
    until: date | None,
    q: str | None,
    sort: str,
    after: tuple[str, str] | None,
    limit: int,
) -> tuple[int, int, list[dict[str, Any]]]:
    """(values found, scans found, one page of values) in the sort's order. The other
    fields come from the latest scan that has each; varies marks the ones its scans disagree on."""
    scans, params = _scans(kind, bu_id, place=place, since=since, until=until)
    differs, latest = [], []
    for i, key in enumerate(columns):
        params[f"col{i}"] = key
        plain = f"nullif(lower(btrim(vals ->> %(col{i})s)), '')"
        differs.append(f"CASE WHEN count(DISTINCT {plain}) > 1 THEN %(col{i})s::text END")
        # A label the phone read less of must not blank what the other scans know.
        latest.append(
            f"%(col{i})s::text, (array_agg(btrim(vals ->> %(col{i})s)"
            f" ORDER BY captured_at DESC, id DESC) FILTER (WHERE {plain} IS NOT NULL))[1]"
        )
    varies = f"array_remove(ARRAY[{', '.join(differs)}]::text[], NULL)"
    having = ""
    if q:
        params["q"] = q
        found = [f"strpos(value_key, {_norm('%(q)s::text')}) > 0"] + [
            f"strpos(lower(vals ->> %(col{i})s), lower(%(q)s::text)) > 0"
            for i in range(len(columns))
        ]
        having = f" HAVING bool_or({' OR '.join(found)})"
    order, later, kind_of_key = SORTS[sort]
    page = "true"
    if after:
        params |= {"k": after[0], "key": after[1]}
        page = "(" + later.replace("%(k)s", f"%(k)s::{kind_of_key}") + ")"
    params["limit"] = limit + 1
    cur = await conn.execute(
        f"WITH v AS ({scans}), g AS (SELECT value_key, count(*) AS n,"
        f" {_USUAL} AS value,"
        " array_agg(DISTINCT written) AS spellings, max(captured_at) AS last_scanned_at,"
        f" jsonb_build_object({', '.join(latest)}) AS latest,"
        f" {varies} AS varies FROM v GROUP BY value_key{having}),"
        f" p AS (SELECT * FROM g WHERE {page} ORDER BY {order} LIMIT %(limit)s)"
        " SELECT t.values_total, t.scans_total, p.*,"
        " (SELECT jsonb_agg(jsonb_build_object('location_path', w.place, 'count', w.n)"
        "    ORDER BY w.n DESC, w.place) FROM (SELECT v.place, count(*) AS n FROM v"
        "    WHERE v.value_key = p.value_key GROUP BY v.place) w) AS places"
        " FROM (SELECT count(*) AS values_total, coalesce(sum(n), 0)::int AS scans_total FROM g) t"
        f" LEFT JOIN p ON true ORDER BY {_prefixed(order)}",
        params,
    )
    rows = await cur.fetchall()
    # The totals always give one row; without any value its other columns are null.
    return (
        rows[0]["values_total"],
        rows[0]["scans_total"],
        [r for r in rows if r["value_key"] is not None],
    )


def _prefixed(order: str) -> str:
    """The same order on the page's columns (p.n, p.value_key ...)."""
    return ", ".join(f"p.{part.strip()}" for part in order.split(","))


async def not_submitted(
    conn: Conn,
    kind: dict[str, Any],
    bu_id: UUID,
    *,
    place: str | None,
    since: date | None,
    until: date | None,
) -> int:
    """Scans of the type still with the technician: they don't count yet."""
    where, params = _filters(kind, bu_id, place=place, since=since, until=until)
    cur = await conn.execute(
        "SELECT count(*) AS n FROM scan s JOIN location_node n ON n.id = s.location_node_id"
        f" WHERE s.review_status IS NULL AND {where}",
        params,
    )
    row = await cur.fetchone()
    return int(row["n"]) if row else 0


async def scans_of(
    conn: Conn,
    kind: dict[str, Any],
    bu_id: UUID,
    *,
    value: str,
    place: str | None,
    since: date | None,
    until: date | None,
    after: list[str] | None,
    limit: int,
) -> list[dict[str, Any]]:
    """The scans behind one count, newest first. value: in any spelling."""
    scans, params = _scans(kind, bu_id, place=place, since=since, until=until)
    params |= {"value": value, "limit": limit + 1}
    page = ""
    if after:
        params |= {"after_at": after[0], "after_id": after[1]}
        page = " AND (v.captured_at, v.id) < (%(after_at)s::timestamptz, %(after_id)s::uuid)"
    cur = await conn.execute(
        f"WITH v AS ({scans}) SELECT v.id AS scan_id, v.record_no, v.written AS value,"
        " v.place AS location_path, u.full_name AS captured_by_name, v.captured_at"
        " FROM v JOIN app_user u ON u.id = v.technician_id"
        f" WHERE v.value_key = {_norm('%(value)s::text')}{page}"
        " ORDER BY v.captured_at DESC, v.id DESC LIMIT %(limit)s",
        params,
    )
    return await cur.fetchall()


async def used_values(
    conn: Conn, kind: dict[str, Any], bu_id: UUID, *, q: str | None, limit: int
) -> list[dict[str, Any]]:
    """The values already counted for the type, most used first."""
    scans, params = _scans(kind, bu_id)
    params |= {"q": q or "", "limit": limit}
    cur = await conn.execute(
        f"WITH v AS ({scans}) SELECT {_USUAL} AS value,"
        " count(*) AS count FROM v"
        f" WHERE strpos(value_key, {_norm('%(q)s::text')}) > 0"
        " GROUP BY value_key ORDER BY count(*) DESC, value_key LIMIT %(limit)s",
        params,
    )
    return await cur.fetchall()
