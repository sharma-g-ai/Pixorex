"""Auto schema selection (experiment build, Nov 2026): the two capture calls of the new flow.
Contract: contracts/slice-s3-auto-schema-selection.yaml (a new file; the existing contracts and
their endpoints are unchanged, so the old flow still works as documented).

- createScanAutoType: create a scan without choosing a type. It is the existing createScan
  with the unit's "Other equipment" type; the extraction worker then selects the type from the
  photos first (app/workers/extraction.py).
- getScanTypeSelection: how the type was selected (type_selection.json next to the photos).
"""

import json
from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, Field

from app.auth.context import Session
from app.core import storage as object_storage
from app.core.problems import ProblemError
from app.core.storage import StorageConfig
from app.repositories import audit
from app.repositories import scans as scan_repo
from app.repositories import type_selection as repo
from app.services import scans
from app.services.schema_select import selection_key
from app.services.schema_select.catalog import CATCH_ALL_NAME


class AutoScanCreate(BaseModel):
    """createScan's body without equipment_type_id."""

    client_capture_id: UUID
    location_node_id: UUID
    photo_count: int = Field(ge=1, le=4)
    captured_at: AwareDatetime
    retake_of_scan_id: UUID | None = None


async def create(
    session: Session,
    bu_id: UUID,
    body: AutoScanCreate,
    idempotency_key: UUID,
    storage: StorageConfig | None,
) -> tuple[scans.Scan, bool]:
    """The scan starts as the unit's "Other equipment" type, then createScan's rules apply."""
    kind = await repo.catch_all_type(session.conn, bu_id, CATCH_ALL_NAME)
    if kind is None:
        raise ProblemError(
            409,
            "type-not-published",
            f'Publish an "{CATCH_ALL_NAME}" equipment type in this unit first: scans start as it'
            " until their type is selected from the photos.",
        )
    full = scans.ScanCreate(**body.model_dump(), equipment_type_id=kind["id"])
    return await scans.create(session, bu_id, full, idempotency_key, storage)


class TypeOption(BaseModel):
    type_id: UUID
    name: str


class TypeProbability(BaseModel):
    type_id: UUID | None  # null = not listed (no type fits)
    name: str
    p: float


class CheckType(BaseModel):
    raised: bool
    reason: str


class TypeSelection(BaseModel):
    scan_id: UUID
    attempt_no: int
    action: Literal["auto", "ask", "not_listed", "retake"]
    reason: str | None
    p_top: float | None
    chosen_type_id: UUID | None
    chosen_type_name: str | None
    title: str | None  # wording on the plate that names the item, as the model read it
    options: list[TypeOption]
    probabilities: list[TypeProbability]
    check_type: CheckType | None
    saved_at: datetime


async def get(session: Session, scan_id: UUID, storage: StorageConfig | None) -> TypeSelection:
    """Who may see the scan may see this; 404 when the type was not selected from the photos."""
    row = await scans.visible_scan(session, scan_id)
    if storage is None:
        raise ProblemError(503, "service-unavailable", "Photo storage isn't available.")
    key = selection_key(row["tenant_id"], row["bu_id"], row["scan_id"])
    try:
        record: dict[str, Any] = json.loads(await object_storage.get(storage, key))
    except Exception as exc:  # no record: the technician chose the type, or not read yet
        raise ProblemError(404, "not-found") from exc
    quality = record.get("quality") or {}
    return TypeSelection(
        scan_id=scan_id,
        attempt_no=record.get("attempt_no") or 1,
        action=record["action"],
        reason=record.get("reason") or quality.get("reason"),
        p_top=record.get("p_top"),
        chosen_type_id=record.get("chosen_type_id"),
        chosen_type_name=record.get("chosen_type_name"),
        title=record.get("title"),
        options=record.get("options") or [],
        probabilities=record.get("probabilities") or [],
        check_type=record.get("check_type"),
        saved_at=record["saved_at"],
    )


# GAPS FIX (1 Dec 2026) ----------------------------------------------------------------------
# After an "ask" nothing has been read yet. The technician's choice used to go through the
# existing re-extract, which starts a new attempt (2 of the scan's 3 used by one choice).
# chooseScanType runs the asked attempt again with the chosen type instead, and audits the
# choice. re-extract is unchanged and still used for not_listed and "check type" (their fields
# were already read, so a new attempt is a real second extraction).


class TypeChoice(BaseModel):
    equipment_type_id: UUID


async def choose(session: Session, scan_id: UUID, body: TypeChoice) -> scans.AttemptSummary:
    """Only the technician's own draft scan, ready to review, whose latest attempt asked."""
    row = await scans._own_scan(session, scan_id)
    if row["review_status"] != "draft" or row["processing_status"] != "ready_to_review":
        raise ProblemError(409, "invalid-state", "The type can't be chosen for this scan now.")
    asked = await repo.asked_attempt(session.conn, scan_id)
    if asked is None:
        raise ProblemError(
            409,
            "invalid-state",
            "This scan's type was not asked for (or its fields are already read): use re-extract.",
        )
    kind = await scan_repo.published_type(session.conn, row["bu_id"], body.equipment_type_id)
    if kind is None:
        raise ProblemError(
            409, "type-not-published", "This equipment type isn't published in this unit."
        )
    await scan_repo.set_type(session.conn, scan_id, body.equipment_type_id, kind["contract_id"])
    await repo.requeue_asked_attempt(
        session.conn,
        tenant_id=row["tenant_id"],
        scan_id=scan_id,
        attempt_id=asked["attempt_id"],
        contract_id=kind["contract_id"],
    )
    name = await repo.type_name(session.conn, body.equipment_type_id)
    await audit.record(
        session.conn,
        tenant_id=row["tenant_id"],
        actor_user_id=session.caller.user_id,
        bu_id=row["bu_id"],
        category="review",
        action="scan.type_chosen",
        summary=f"Chose {name} as the equipment type of {row['record_no']}",
        object_type="scan",
        object_id=scan_id,
    )
    return await scans._queued(session, scan_id, asked["attempt_no"])
