"""Inventory (contracts 3.29-3.31; change request of 14 Dec 2026): how many scans there are of
each value of a type's count field, for example Batch B-1023: 12 cans.

Every submitted scan counts. Admins see it (the EA any unit, a BU Admin the units they run);
the list of values already used also helps a technician fill the count field on the phone."""

from dataclasses import dataclass
from datetime import date, datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel

from app.auth.context import Session
from app.core.paging import PageInfo, decode_cursor, encode_cursor
from app.core.problems import ProblemError
from app.repositories import business_units as units_repo
from app.repositories import equipment_types as types_repo
from app.repositories import inventory as repo
from app.repositories import locations as locations_repo


class CountedType(BaseModel):
    equipment_type_id: UUID
    name: str
    count_field_label: str  # what its scans are counted by


class Column(BaseModel):
    field_key: str
    label: str


class PlaceCount(BaseModel):
    location_path: str
    count: int


class InventoryRow(BaseModel):
    value: str  # the spelling most of its scans use
    also_written: list[str]
    count: int
    details: dict[str, str | None]  # columns[].field_key: its value on the latest scan that has one
    varies: list[str]  # the columns on which its scans disagree
    places: list[PlaceCount]
    last_scanned_at: datetime


class Inventory(BaseModel):
    types: list[CountedType]
    equipment_type_id: UUID | None  # the type counted here; null when no type has a count field
    columns: list[Column]
    values_total: int
    scans_total: int
    not_submitted: int  # scans in view that the technician has not submitted: not counted
    items: list[InventoryRow]
    page: PageInfo


class CountedScan(BaseModel):
    scan_id: UUID
    record_no: str
    value: str  # as written on this scan
    location_path: str
    captured_by_name: str
    captured_at: datetime


class CountedScanPage(BaseModel):
    items: list[CountedScan]
    page: PageInfo


class CountValue(BaseModel):
    value: str
    count: int


class CountValues(BaseModel):
    items: list[CountValue]


@dataclass(frozen=True)
class View:
    """The page's filters, the same for the counts and for the scans behind one."""

    equipment_type_id: UUID | None = None
    location_node_id: UUID | None = None
    since: date | None = None
    until: date | None = None


async def _unit_types(session: Session, bu_id: UUID, view: View) -> list[dict[str, Any]]:
    """The admin check, the date check, and the unit's types that can be counted."""
    if not session.caller.is_ea:
        session.caller.require_bu_admin_of(bu_id)
    if await units_repo.one(session.conn, bu_id) is None:
        raise ProblemError(404, "not-found")
    if view.since and view.until and view.since > view.until:
        raise ProblemError(400, "validation", "'from' must not be after 'to'.")
    return await repo.counted_types(session.conn, bu_id)


def _picked(types: list[dict[str, Any]], type_id: UUID | None) -> dict[str, Any] | None:
    if type_id is None:
        return types[0] if types else None
    for t in types:
        if t["equipment_type_id"] == type_id:
            return t
    raise ProblemError(404, "not-found", "This type isn't counted in Inventory.")


async def _place(session: Session, bu_id: UUID, node_id: UUID | None) -> str | None:
    if node_id is None:
        return None
    node = await locations_repo.node(session.conn, node_id)
    if node is None or node["bu_id"] != bu_id:
        raise ProblemError(404, "not-found", "This location isn't in the unit.")
    path: str = node["path"]
    return path


async def counts(
    session: Session,
    bu_id: UUID,
    view: View,
    *,
    q: str | None,
    sort: str = "count_desc",
    cursor: str | None,
    limit: int,
) -> Inventory:
    types = await _unit_types(session, bu_id, view)
    kind = _picked(types, view.equipment_type_id)
    place = await _place(session, bu_id, view.location_node_id)
    listed = [CountedType(**{k: t[k] for k in CountedType.model_fields}) for t in types]
    if kind is None:
        return Inventory(
            types=listed,
            equipment_type_id=None,
            columns=[],
            values_total=0,
            scans_total=0,
            not_submitted=0,
            items=[],
            page=PageInfo(next_cursor=None),
        )
    columns = await repo.detail_fields(session.conn, kind["version_id"])
    keys = [c["field_key"] for c in columns]
    after = _after(cursor, sort)
    values_total, scans_total, rows = await repo.groups(
        session.conn,
        kind,
        bu_id,
        columns=keys,
        place=place,
        since=view.since,
        until=view.until,
        q=(q or "").strip() or None,
        sort=sort,
        after=after,
        limit=limit,
    )
    more = len(rows) > limit
    rows = rows[:limit]
    return Inventory(
        types=listed,
        equipment_type_id=kind["equipment_type_id"],
        columns=[Column(**c) for c in columns],
        values_total=values_total,
        scans_total=scans_total,
        not_submitted=await repo.not_submitted(
            session.conn, kind, bu_id, place=place, since=view.since, until=view.until
        ),
        items=[
            InventoryRow(
                value=r["value"],
                also_written=[s for s in r["spellings"] if s != r["value"]],
                count=r["n"],
                details={k: r["latest"].get(k) or None for k in keys},
                varies=r["varies"],
                places=r["places"],
                last_scanned_at=r["last_scanned_at"],
            )
            for r in rows
        ],
        page=PageInfo(
            next_cursor=encode_cursor(sort, repo.sort_key(sort, rows[-1]), rows[-1]["value_key"])
            if more
            else None
        ),
    )


def _after(cursor: str | None, sort: str) -> tuple[str, str] | None:
    """The cursor's (key, value key). It must come from a page of the same sort, and its key
    must be what that sort keeps: a whole number, a time, or a value."""
    parts = decode_cursor(cursor, 3)
    if parts is None:
        return None
    made_for, key, value_key = parts
    ok = made_for == sort
    if ok and sort.startswith("count"):
        ok = key.isdecimal()
    elif ok and sort.startswith("last_scanned"):
        try:
            datetime.fromisoformat(key)
        except ValueError:
            ok = False
    if not ok:
        raise ProblemError(400, "bad-request", "The cursor is not valid.")
    return key, value_key


async def scans(
    session: Session, bu_id: UUID, view: View, *, value: str, cursor: str | None, limit: int
) -> CountedScanPage:
    """The scans behind one count, under the same filters."""
    kind = _picked(await _unit_types(session, bu_id, view), view.equipment_type_id)
    if kind is None:
        raise ProblemError(404, "not-found", "No type of this unit is counted in Inventory.")
    rows = await repo.scans_of(
        session.conn,
        kind,
        bu_id,
        value=value,
        place=await _place(session, bu_id, view.location_node_id),
        since=view.since,
        until=view.until,
        after=decode_cursor(cursor, 2),
        limit=limit,
    )
    more = len(rows) > limit
    rows = rows[:limit]
    return CountedScanPage(
        items=[CountedScan(**r) for r in rows],
        page=PageInfo(
            next_cursor=encode_cursor(rows[-1]["captured_at"].isoformat(), rows[-1]["scan_id"])
            if more
            else None
        ),
    )


async def count_values(
    session: Session, type_id: UUID, *, q: str | None, limit: int
) -> CountValues:
    """Anyone with a role in the type's unit, and the EA. A type without a count field has none."""
    row = await types_repo.one(session.conn, type_id)
    caller = session.caller
    if row is None or (not caller.is_ea and row["bu_id"] not in caller.bu_ids):
        raise ProblemError(404, "not-found")
    for kind in await repo.counted_types(session.conn, row["bu_id"]):
        if kind["equipment_type_id"] == type_id:
            found = await repo.used_values(session.conn, kind, row["bu_id"], q=q, limit=limit)
            return CountValues(items=[CountValue(**f) for f in found])
    return CountValues(items=[])
