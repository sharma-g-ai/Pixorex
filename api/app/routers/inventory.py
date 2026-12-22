"""Contracts 3.29-3.31: scans counted by their type's count field."""

from datetime import date
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Query

from app.auth.context import SignedIn
from app.core.paging import Cursor, Limit
from app.services import inventory

router = APIRouter(tags=["Inventory"])

InventorySort = Literal[
    "count_desc", "count_asc", "last_scanned_desc", "last_scanned_asc", "value_asc", "value_desc"
]


@router.get("/business-units/{bu_id}/inventory", operation_id="getInventory")
async def get_inventory(
    bu_id: UUID,
    session: SignedIn,
    equipment_type_id: UUID | None = None,
    location_node_id: UUID | None = None,
    since: Annotated[date | None, Query(alias="from")] = None,
    until: Annotated[date | None, Query(alias="to")] = None,
    q: Annotated[str | None, Query(max_length=200)] = None,
    sort: InventorySort = "count_desc",
    cursor: Cursor = None,
    limit: Limit = 25,
) -> inventory.Inventory:
    view = inventory.View(equipment_type_id, location_node_id, since, until)
    return await inventory.counts(session, bu_id, view, q=q, sort=sort, cursor=cursor, limit=limit)


@router.get("/business-units/{bu_id}/inventory/scans", operation_id="listInventoryScans")
async def list_inventory_scans(
    bu_id: UUID,
    session: SignedIn,
    value: Annotated[str, Query(min_length=1, max_length=2000)],
    equipment_type_id: UUID | None = None,
    location_node_id: UUID | None = None,
    since: Annotated[date | None, Query(alias="from")] = None,
    until: Annotated[date | None, Query(alias="to")] = None,
    cursor: Cursor = None,
    limit: Limit = 25,
) -> inventory.CountedScanPage:
    view = inventory.View(equipment_type_id, location_node_id, since, until)
    return await inventory.scans(session, bu_id, view, value=value, cursor=cursor, limit=limit)


@router.get("/equipment-types/{type_id}/count-values", operation_id="listCountValues")
async def list_count_values(
    type_id: UUID,
    session: SignedIn,
    q: Annotated[str | None, Query(max_length=200)] = None,
    limit: Annotated[int, Query(ge=1, le=20)] = 5,
) -> inventory.CountValues:
    return await inventory.count_values(session, type_id, q=q, limit=limit)
