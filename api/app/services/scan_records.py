"""The admins' view of scans (contracts 3.4, 3.5, 3.18; change request of 14 Dec 2026).

There is no approval step: a submitted scan counts at once. A BU Admin (their own units) or
the Enterprise Admin (every unit) can correct a submitted scan's values from its photos. Each
edit is a new revision, never a change of an old one, so every earlier value stays visible."""

from datetime import date, datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, Field

from app.auth import signed_urls
from app.auth.context import Session
from app.core.paging import PageInfo, decode_cursor, encode_cursor
from app.core.problems import ProblemError
from app.core.storage import StorageConfig
from app.repositories import audit
from app.repositories import scan_records as repo
from app.repositories import scans as scans_repo

StatusFilter = Literal["not_submitted", "submitted", "closed", "discarded"]
ReviewStatus = Literal["submitted", "closed", "discarded"]


class ScanRow(BaseModel):
    scan_id: UUID
    record_no: str
    bu_id: UUID
    bu_name: str
    equipment_type_name: str | None
    captured_by_name: str
    location_path: str
    processing_status: str
    review_status: ReviewStatus | None  # null until the technician submits it
    captured_at: datetime
    submitted_at: datetime | None
    edited_by_name: str | None  # the admin whose values are the current ones
    edited_at: datetime | None


class ScanPage(BaseModel):
    items: list[ScanRow]
    page: PageInfo


class RecordField(BaseModel):
    field_key: str
    label: str
    data_type: Literal["text", "number", "date", "dropdown", "boolean"]
    options: list[str] | None
    is_required: bool
    is_primary_key: bool
    ai_value: str | None
    confidence: float | None
    flag_reasons: list[str]
    value: str | None  # the current value; null before the first submit
    verification_state: str | None
    unreadable_reason: str | None
    note: str | None


class ScanRecord(BaseModel):
    scan_id: UUID
    record_no: str
    bu_id: UUID
    equipment_type_id: UUID | None
    equipment_type_name: str | None
    location_path: str
    captured_by_name: str
    captured_at: datetime
    processing_status: str
    review_status: ReviewStatus | None
    revision_no: int | None  # send it back with an edit
    # Each photo carries a 15-minute signed MinIO URL (A0 draft, BC-09). Without storage
    # configured, photos come without "url" and the screen shows none.
    photos: list[dict[str, Any]]
    fields: list[RecordField]


class FieldEdit(BaseModel):
    field_key: str
    value: str | None = Field(max_length=2000)  # null or blank clears the field


class EditInput(BaseModel):
    revision_no: int  # the revision the admin was looking at
    fields: list[FieldEdit] = Field(min_length=1)


class Edited(BaseModel):
    revision_id: UUID
    revision_no: int
    origin: Literal["admin_edit"]
    empty_required_fields: list[str]
    review_status: ReviewStatus


async def list_scans(
    session: Session,
    *,
    bu_id: UUID | None,
    statuses: list[StatusFilter] | None,
    type_ids: list[UUID] | None,
    captured_by: list[UUID] | None,
    q: str | None,
    since: date | None,
    until: date | None,
    newest_first: bool,
    cursor: str | None,
    limit: int,
) -> ScanPage:
    """The EA sees every unit; a BU Admin the units they run (not the ones where they are only
    a technician, which RLS alone would also show)."""
    caller = session.caller
    units = None
    if not caller.is_ea:
        caller.require_admin()
        units = sorted(caller.units("bu_admin"))
        if bu_id is not None and bu_id not in units:
            raise ProblemError(403, "forbidden")
    if since and until and since > until:
        raise ProblemError(400, "validation", "'from' must not be after 'to'.")
    rows = await repo.page(
        session.conn,
        units=units,
        bu_id=bu_id,
        statuses=list(statuses) if statuses else None,
        type_ids=type_ids,
        captured_by=captured_by,
        q=(q or "").strip() or None,
        since=since,
        until=until,
        newest_first=newest_first,
        after=decode_cursor(cursor, 2),
        limit=limit,
    )
    more = len(rows) > limit
    rows = rows[:limit]
    return ScanPage(
        items=[ScanRow(**r) for r in rows],
        page=PageInfo(
            next_cursor=encode_cursor(rows[-1]["captured_at"].isoformat(), rows[-1]["scan_id"])
            if more
            else None
        ),
    )


async def _admins_scan(session: Session, scan_id: UUID, *, lock: bool = False) -> dict[str, Any]:
    row = await repo.scan(session.conn, scan_id, lock=lock)
    if row is None:
        raise ProblemError(404, "not-found")
    if not session.caller.is_ea and row["bu_id"] not in session.caller.units("bu_admin"):
        raise ProblemError(403, "forbidden")
    return row


async def record(
    session: Session, scan_id: UUID, storage: StorageConfig | None = None
) -> ScanRecord:
    """Photo links are signed only after the admin check above (BC-09)."""
    scan = await _admins_scan(session, scan_id)
    photos: list[dict[str, Any]] = []
    for p in await scans_repo.photos(session.conn, scan_id):
        photo = {"photo_no": p["photo_no"]}
        if storage is not None:
            photo["url"] = signed_urls.photo_url(storage, p["object_key"])
        photos.append(photo)
    found = (
        await repo.fields(session.conn, scan_id, scan["contract_id"], scan["revision_id"])
        if scan["contract_id"]
        else []
    )
    return ScanRecord(
        **{k: scan[k] for k in ScanRecord.model_fields if k in scan},
        photos=photos,
        fields=[RecordField(**f) for f in found],
    )


async def edit(session: Session, scan_id: UUID, body: EditInput) -> Edited:
    """Contract 3.5: the admin's values become the current ones, as a new revision, with an
    audit row in the same transaction. Only the fields sent change; the rest are carried over."""
    caller = session.caller
    scan = await _admins_scan(session, scan_id, lock=True)
    if scan["review_status"] != "submitted" or scan["revision_id"] is None:
        raise ProblemError(409, "invalid-state", "Only a submitted scan can be edited.")
    if scan["revision_no"] != body.revision_no:
        raise ProblemError(
            409, "invalid-state", "Someone changed this scan since you opened it. Reload it first."
        )
    known = {
        f["field_key"]: f
        for f in await repo.fields(session.conn, scan_id, scan["contract_id"], scan["revision_id"])
    }
    given: dict[str, str | None] = {}
    for f in body.fields:
        if f.field_key not in known:
            raise ProblemError(400, "validation", f"{f.field_key} isn't a field of this scan.")
        if f.field_key in given:
            raise ProblemError(400, "validation", f"{f.field_key} is sent twice.")
        given[f.field_key] = (f.value or "").strip() or None
    changed = {k: v for k, v in given.items() if v != known[k]["value"]}
    if not changed:
        raise ProblemError(400, "validation", "Nothing was changed.")

    rows: list[dict[str, Any]] = []
    values: dict[str, str | None] = {}
    empty: list[str] = []
    for key, old in known.items():
        row = {
            "ai_field_value_id": old["ai_field_value_id"],
            "field_key": key,
            "value": old["value"],
            "verification_state": old["verification_state"] or "left_empty",
            "unreadable_reason": old["unreadable_reason"],
            "note": old["note"],
        }
        if key in changed:
            value = changed[key]
            row |= {"value": value, "unreadable_reason": None, "note": None}
            if value is None:
                row["verification_state"] = "left_empty"
            else:
                same = value == old["ai_value"]
                row["verification_state"] = "accepted" if same else "corrected"
        if old["is_primary_key"] and not row["value"]:
            # Inventory counts scans by this field, so it always has a value.
            raise ProblemError(
                409,
                "count-field-empty",
                f"Enter {old['label']} first: scans are counted by it.",
                fields=[old["label"]],
            )
        if old["is_required"] and row["verification_state"] == "left_empty":
            empty.append(key)
        values[key] = row["value"]
        rows.append(row)

    revision = await scans_repo.add_revision(
        session.conn,
        tenant_id=caller.tenant_id,
        scan_id=scan_id,
        origin="admin_edit",
        values=values,
        empty_required=empty,
        submitted_by=caller.user_id,
        fields=rows,
    )
    labels = ", ".join(known[k]["label"] for k in changed)
    await audit.record(
        session.conn,
        tenant_id=caller.tenant_id,
        actor_user_id=caller.user_id,
        bu_id=scan["bu_id"],
        category="review",
        action="scan.edited",
        summary=f"Edited {scan['record_no']}: {labels}",
        object_type="scan",
        object_id=scan_id,
    )
    return Edited(**revision, review_status="submitted")
