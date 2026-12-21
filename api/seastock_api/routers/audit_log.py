"""contracts/domain-6-audit.yaml: reading the audit log. Rows are written by the other endpoints, by
sync and by the server; nothing here writes or changes one."""

from datetime import date
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Query, Request

from ..auth import User
from ..core import (Conn, Cursor, Limit, Where, csv_response, customer_ref, device_ref, forbidden, if_set, paged, user_ref,
                    vessel_in_scope, vessel_ref, wants_csv)

router = APIRouter()

AUDIT_SELECT = f"""
  select l.id, l.occurred_at, l.actor_type, {if_set('u.id', user_ref())} as actor, {if_set('d.id', device_ref())} as device,
         {if_set('v.id', vessel_ref('v', 'vc'))} as vessel, {if_set('c.id', customer_ref())} as customer,
         l.category, l.action, l.entity_type, l.entity_id, l.summary, l.details
    from audit_log l
    left join app_user u on u.id = l.actor_user_id left join device d on d.id = l.actor_device_id
    left join vessel v on v.id = l.vessel_id left join customer vc on vc.id = v.customer_id
    left join customer c on c.id = l.customer_id"""
AUDIT_CSV = [("occurred_at", "occurred_at"), ("actor_type", "actor_type"), ("actor", "actor.full_name"),
             ("tablet_code", "device.tablet_code"), ("vessel_imo_number", "vessel.imo_number"), ("vessel_name", "vessel.name"),
             ("customer_code", "customer.customer_code"), ("category", "category"), ("action", "action"),
             ("entity_type", "entity_type"), ("entity_id", "entity_id"), ("summary", "summary")]


@router.get("/audit-log", operation_id="listAuditLog")
def list_audit_log(request: Request, conn: Conn, user: User, customer_id: UUID | None = None, vessel_id: UUID | None = None,
                   from_: Annotated[date | None, Query(alias="from")] = None, to: date | None = None,
                   category: Annotated[str | None, Query(pattern="^(users|customers_vessels|devices|articles|delivery_notes|inventory|sync)$")] = None,
                   actor_type: Annotated[str | None, Query(pattern="^(user|device|system)$")] = None,
                   cursor: Cursor = None, limit: Limit = 25):
    own = user["customer_id"]
    if own and customer_id and customer_id != own:
        raise forbidden()
    where = Where()
    if own:
        # A Customer Admin sees only entries about their own vessels (domain-6, comparison doc row 19).
        where.add("v.customer_id = %s", own)
    where.when(customer_id, "l.customer_id = %s")
    if vessel_id:
        vessel_in_scope(conn, user, vessel_id)
        where.add("l.vessel_id = %s", vessel_id)
    where.dates("l.occurred_at", from_, to)
    where.when(category, "l.category = %s")
    where.when(actor_type, "l.actor_type = %s")
    order = "order by l.occurred_at desc, l.id"
    if wants_csv(request):
        return csv_response(conn.execute(f"{AUDIT_SELECT} where {where} {order}", where.params).fetchall(), AUDIT_CSV, "audit-log")
    found, page = paged(conn, f"{AUDIT_SELECT} where {where} {order}", where.params, cursor, limit)
    return {"items": found, "page": page}
