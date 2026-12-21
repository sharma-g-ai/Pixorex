"""contracts/domain-5-stock-ledger.yaml: Sea Stock and consumption roll-ups, one vessel's stock, the
transaction history, portal adjustments, unrecognised scans, and the tablet's own stock and history.
The item and adjustment sync events are handled in routers/tablets_sync.py."""

from datetime import date
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Header, Query, Request

from ..auth import PpgAdmin, Tablet, User, act_as_api
from ..core import (ACTIVE_DEVICE, Conn, Cursor, Limit, Problem, Where, article_ref, csv_response, customer_ref, device_ref,
                    forbidden, if_set, one, paged, scope, user_ref, vessel_in_scope, vessel_ref, wants_csv)
from ..schemas import ComponentType, Match, PortalAdjustment

router = APIRouter()

TxnType = Annotated[str | None, Query(pattern="^(receipt|baseline|consumption|adjustment)$")]
ARTICLE_ORDER = "a.product_name, a.component_type nulls last, a.shade nulls last, a.article_number"

TXN_SELECT = f"""
  select t.id, t.txn_type, t.source, t.origin, {vessel_ref()} as vessel, {article_ref()} as article, t.quantity_cans,
         t.unit_volume_liters, t.volume_liters, t.recorded_at, t.created_at, {if_set('d.id', device_ref())} as device,
         {if_set('u.id', user_ref())} as recorded_by,
         case when t.checkin_id is null then null else jsonb_build_object('delivery_note_id', k.delivery_note_id,
              'dn_number', n.dn_number, 'line_no', t.checkin_line_no) end as checkin_line,
         t.reason, t.batch_number, t.client_batch_id, t.unrecognised_scan_id
    from inventory_transaction t
    join vessel v on v.id = t.vessel_id join customer c on c.id = v.customer_id join article a on a.id = t.article_id
    left join device d on d.id = t.device_id left join app_user u on u.id = t.recorded_by
    left join delivery_note_checkin k on k.id = t.checkin_id left join delivery_note n on n.id = k.delivery_note_id"""
TXN_ORDER = "order by t.recorded_at desc, t.created_at desc, t.id"
TXN_CSV = [("recorded_at", "recorded_at"), ("txn_type", "txn_type"), ("source", "source"), ("origin", "origin"),
           ("vessel_imo_number", "vessel.imo_number"), ("vessel_name", "vessel.name"), ("customer_code", "vessel.customer.customer_code"),
           ("article_number", "article.article_number"), ("product_name", "article.product_name"), ("shade", "article.shade"),
           ("component_type", "article.component_type"), ("quantity_cans", "quantity_cans"),
           ("unit_volume_liters", "unit_volume_liters"), ("volume_liters", "volume_liters"), ("tablet_code", "device.tablet_code"),
           ("recorded_by", "recorded_by.full_name"), ("dn_number", "checkin_line.dn_number"), ("line_no", "checkin_line.line_no"),
           ("reason", "reason"), ("batch_number", "batch_number"), ("created_at", "created_at")]

STOCK_FROM = """from vessel_stock s join vessel v on v.id = s.vessel_id join customer c on c.id = v.customer_id
    join article a on a.id = s.article_id"""

# Per group_by: the row's columns, its GROUP BY, its order, and its CSV columns.
VESSEL_CSV = [("vessel_imo_number", "vessel.imo_number"), ("vessel_name", "vessel.name"), ("customer_code", "vessel.customer.customer_code")]
ARTICLE_CSV = [("article_number", "article.article_number"), ("product_name", "article.product_name"), ("shade", "article.shade"),
               ("component_type", "article.component_type"), ("unit_volume_liters", "article.unit_volume_liters")]
CUSTOMER_CSV = [("customer_code", "customer.customer_code"), ("customer_name", "customer.name")]
STOCK_GROUPS = {
    "article": (f"{article_ref()} as article, count(distinct s.vessel_id) as vessels", "group by a.id", f"order by {ARTICLE_ORDER}",
                ARTICLE_CSV + [("vessels", "vessels")]),
    "vessel": (f"{vessel_ref()} as vessel, count(distinct s.article_id) as products, v.last_synced_at", "group by v.id, c.id",
               "order by v.name, v.id", VESSEL_CSV + [("products", "products")]),
    "customer": (f"{customer_ref()} as customer, count(distinct s.vessel_id) as vessels, count(distinct s.article_id) as products, "
                 "min(v.last_synced_at) as last_synced_at", "group by c.id", "order by c.name, c.id",
                 CUSTOMER_CSV + [("vessels", "vessels"), ("products", "products")]),
    "vessel_article": (f"{vessel_ref()} as vessel, {article_ref()} as article, v.last_synced_at, s.last_txn_at", "",
                       f"order by v.name, v.id, {ARTICLE_ORDER}", VESSEL_CSV + ARTICLE_CSV),
}
SUMS = {"vessel_article": "s.cans, s.liters"}
TOTALS_CSV = [("cans", "cans"), ("liters", "liters")]
SYNC_CSV = {"vessel": [("last_synced_at", "last_synced_at")], "customer": [("last_synced_at", "last_synced_at")],
            "vessel_article": [("last_synced_at", "last_synced_at"), ("last_txn_at", "last_txn_at")]}


def rollup_scope(conn, user: dict, group_by: str, customer_id: UUID | None, vessel_id: UUID | None) -> Where:
    if group_by == "customer" and user["role"] != "ppg_admin":
        raise forbidden()
    where = Where()
    scope(where, conn, user, customer_id, vessel_id)
    return where


@router.get("/stock", operation_id="getStockRollup")
def stock_rollup(request: Request, conn: Conn, user: User,
                 group_by: Annotated[str, Query(pattern="^(article|vessel|customer|vessel_article)$")],
                 customer_id: UUID | None = None, vessel_id: UUID | None = None, component_type: ComponentType | None = None,
                 q: str | None = None, negative_only: bool = False, cursor: Cursor = None, limit: Limit = 25):
    where = rollup_scope(conn, user, group_by, customer_id, vessel_id)
    where.add("s.cans <> 0")  # articles with stock; a misc item with 0 cans has nothing on board
    where.when(component_type, "a.component_type = %s")
    where.search(q, "a.article_number", "a.product_name", "a.shade")
    if negative_only:
        where.add("s.cans < 0")
    columns, group, order, csv_columns = STOCK_GROUPS[group_by]
    sums = SUMS.get(group_by, "sum(s.cans) as cans, sum(s.liters) as liters")
    sql = f"select {columns}, {sums} {STOCK_FROM} where {where} {group} {order}"
    if wants_csv(request):
        return csv_response(conn.execute(sql, where.params).fetchall(), csv_columns + TOTALS_CSV + SYNC_CSV.get(group_by, []),
                            f"sea-stock-by-{group_by.replace('_', '-')}")
    rows, page = paged(conn, sql, where.params, cursor, limit)
    totals = conn.execute(f"""select count(distinct s.vessel_id) as vessels, coalesce(sum(s.cans), 0) as cans,
                                     coalesce(sum(s.liters), 0) as liters {STOCK_FROM} where {where}""", where.params).fetchone()
    return {"group_by": group_by, "totals": totals, "rows": rows, "page": page}


def vessel_stock(conn, vessel_id: UUID, component_type: str | None) -> dict:
    head = one(conn, f"""select {vessel_ref()} as vessel, v.baseline_captured_at, v.last_synced_at, {ACTIVE_DEVICE} as active_device
                           from vessel v join customer c on c.id = v.customer_id where v.id = %s""", vessel_id)
    where = Where()
    where.add("s.vessel_id = %s and s.cans <> 0", vessel_id)
    where.when(component_type, "a.component_type = %s")
    lines = conn.execute(f"""select {article_ref()} as article, s.cans, s.liters, s.last_txn_at
                               from vessel_stock s join article a on a.id = s.article_id
                              where {where} order by {ARTICLE_ORDER}""", where.params).fetchall()
    totals = {"cans": sum(line["cans"] for line in lines),
              "liters": sum(line["liters"] for line in lines if line["liters"] is not None)}
    return head | {"lines": lines, "totals": totals}


@router.get("/vessels/{vessel_id}/stock", operation_id="getVesselStock")
def get_vessel_stock(vessel_id: UUID, conn: Conn, user: User, component_type: ComponentType | None = None):
    vessel_in_scope(conn, user, vessel_id)
    return vessel_stock(conn, vessel_id, component_type)


@router.get("/transactions", operation_id="listTransactions")
def list_transactions(request: Request, conn: Conn, user: User, customer_id: UUID | None = None, vessel_id: UUID | None = None,
                      from_: Annotated[date | None, Query(alias="from")] = None, to: date | None = None,
                      txn_type: TxnType = None,
                      source: Annotated[str | None, Query(pattern="^(checkin|label_scan|manual_entry|manual_adjustment|review_match)$")] = None,
                      origin: Annotated[str | None, Query(pattern="^(device|portal)$")] = None,
                      article_id: UUID | None = None, cursor: Cursor = None, limit: Limit = 25):
    where = Where()
    scope(where, conn, user, customer_id, vessel_id)
    where.dates("t.recorded_at", from_, to)
    where.when(txn_type, "t.txn_type = %s")
    where.when(source, "t.source = %s")
    where.when(origin, "t.origin = %s")
    where.when(article_id, "t.article_id = %s")
    if wants_csv(request):
        return csv_response(conn.execute(f"{TXN_SELECT} where {where} {TXN_ORDER}", where.params).fetchall(), TXN_CSV, "transactions")
    found, page = paged(conn, f"{TXN_SELECT} where {where} {TXN_ORDER}", where.params, cursor, limit)
    return {"items": found, "page": page}


def get_txn(conn, txn_id: UUID) -> dict:
    return one(conn, f"{TXN_SELECT} where t.id = %s", txn_id)


@router.get("/transactions/{txn_id}", operation_id="getTransaction")
def get_transaction(txn_id: UUID, conn: Conn, user: User):
    found = get_txn(conn, txn_id)
    vessel_in_scope(conn, user, found["vessel"]["id"])
    return found


@router.post("/vessels/{vessel_id}/adjustments", operation_id="createPortalAdjustment", status_code=201)
def create_adjustment(vessel_id: UUID, body: PortalAdjustment, conn: Conn, user: User,
                      idempotency_key: Annotated[UUID, Header()]):
    vessel_in_scope(conn, user, vessel_id)
    reason = body.reason.strip()
    if not reason:
        raise Problem(400, "reason-required", "A reason is required", errors=[{"field": "reason", "message": "Must not be blank."}])
    earlier = conn.execute("""select id, vessel_id, article_id, quantity_cans, reason from inventory_transaction
                               where origin = 'portal' and client_txn_id = %s""", (idempotency_key,)).fetchone()
    if earlier:
        if (earlier["vessel_id"], earlier["article_id"], earlier["quantity_cans"], earlier["reason"]) != (
                vessel_id, body.article_id, body.quantity_cans, reason):
            raise Problem(409, "idempotency-conflict", "This Idempotency-Key was used with a different request")
        return get_txn(conn, earlier["id"])
    one(conn, "select 1 from article where id = %s", body.article_id)
    posted = conn.execute("select record_portal_adjustment(%s, %s, %s, %s, %s, %s, coalesce(%s, now())) as id",
                          (vessel_id, body.article_id, body.quantity_cans, reason, user["id"], idempotency_key,
                           body.recorded_at)).fetchone()["id"]
    return get_txn(conn, posted)


CONSUMPTION_GROUPS = {
    "article": (f"{article_ref()} as article", "group by a.id", ARTICLE_CSV),
    "vessel": (f"{vessel_ref()} as vessel, v.last_synced_at", "group by v.id, c.id", VESSEL_CSV + [("last_synced_at", "last_synced_at")]),
    "customer": (f"{customer_ref()} as customer, min(v.last_synced_at) as last_synced_at", "group by c.id",
                 CUSTOMER_CSV + [("last_synced_at", "last_synced_at")]),
}
CONSUMPTION_FROM = """from inventory_transaction t join vessel v on v.id = t.vessel_id join customer c on c.id = v.customer_id
    join article a on a.id = t.article_id"""
CONSUMED = "count(*) as scans, -sum(t.quantity_cans) as cans, -sum(t.volume_liters) as liters"


@router.get("/consumption", operation_id="getConsumptionRollup")
def consumption_rollup(request: Request, conn: Conn, user: User,
                       group_by: Annotated[str, Query(pattern="^(article|vessel|customer)$")],
                       from_: Annotated[date, Query(alias="from")], to: date,
                       customer_id: UUID | None = None, vessel_id: UUID | None = None,
                       component_type: ComponentType | None = None, q: str | None = None):
    where = rollup_scope(conn, user, group_by, customer_id, vessel_id)
    where.add("t.txn_type = 'consumption'")
    where.dates("t.recorded_at", from_, to)
    where.when(component_type, "a.component_type = %s")
    where.search(q, "a.article_number", "a.product_name", "a.shade")
    columns, group, csv_columns = CONSUMPTION_GROUPS[group_by]
    rows = conn.execute(f"select {columns}, {CONSUMED} {CONSUMPTION_FROM} where {where} {group} "
                        "order by liters desc nulls last, cans desc", where.params).fetchall()
    if wants_csv(request):
        return csv_response(rows, csv_columns + [("scans", "scans"), ("cans", "cans"), ("liters", "liters")],
                            f"consumption-by-{group_by}-{from_}-to-{to}")
    totals = conn.execute(f"""select count(*) as scans, coalesce(-sum(t.quantity_cans), 0) as cans,
                                     coalesce(-sum(t.volume_liters), 0) as liters,
                                     (select min(sv.last_synced_at) from vessel sv where sv.id in
                                        (select t.vessel_id {CONSUMPTION_FROM} where {where})) as oldest_synced_at
                                {CONSUMPTION_FROM} where {where}""", where.params * 2).fetchone()
    oldest = totals.pop("oldest_synced_at")
    return {"group_by": group_by, "from": from_, "to": to, "oldest_synced_at": oldest, "totals": totals, "rows": rows}


SCAN_SELECT = f"""
  select s.id, s.scan_kind, {vessel_ref()} as vessel, {device_ref()} as device, s.raw_article_number, s.raw_label_json,
         s.quantity_cans,
         case when s.checkin_id is null then null else jsonb_build_object('delivery_note_id', k.delivery_note_id,
              'dn_number', n.dn_number, 'line_no', s.line_no) end as checkin_line,
         s.client_batch_id, s.batch_number, s.recorded_at, s.created_at, s.status,
         {if_set('ma.id', article_ref('ma'))} as matched_article, {if_set('mu.id', user_ref('mu'))} as matched_by, s.matched_at
    from unrecognised_scan s join vessel v on v.id = s.vessel_id join customer c on c.id = v.customer_id
    join device d on d.id = s.device_id
    left join delivery_note_checkin k on k.id = s.checkin_id left join delivery_note n on n.id = k.delivery_note_id
    left join article ma on ma.id = s.matched_article_id left join app_user mu on mu.id = s.matched_by"""


@router.get("/unrecognised-scans", operation_id="listUnrecognisedScans")
def list_scans(conn: Conn, user: User, status: Annotated[str, Query(pattern="^(open|matched)$")] = "open",
               customer_id: UUID | None = None, vessel_id: UUID | None = None, cursor: Cursor = None, limit: Limit = 25):
    where = Where()
    scope(where, conn, user, customer_id, vessel_id)
    where.add("s.status = %s", status)
    found, page = paged(conn, f"{SCAN_SELECT} where {where} order by s.created_at desc, s.id", where.params, cursor, limit)
    return {"items": found, "page": page}


@router.post("/unrecognised-scans/{scan_id}/match", operation_id="matchUnrecognisedScan")
def match_scan(scan_id: UUID, body: Match, conn: Conn, user: PpgAdmin):
    one(conn, "select 1 from unrecognised_scan where id = %s", scan_id)
    one(conn, "select 1 from article where id = %s", body.article_id)
    posted = conn.execute("select match_unrecognised_scan(%s, %s, %s) as id", (scan_id, body.article_id, user["id"])).fetchone()["id"]
    return get_txn(conn, posted)


@router.get("/tablet/stock", operation_id="getTabletStock")
def get_tablet_stock(conn: Conn, device: Tablet):
    act_as_api(conn)
    return vessel_stock(conn, device["vessel_id"], None)


@router.get("/tablet/transactions", operation_id="listTabletTransactions")
def list_tablet_transactions(conn: Conn, device: Tablet, from_: Annotated[date | None, Query(alias="from")] = None,
                             to: date | None = None, txn_type: TxnType = None, cursor: Cursor = None, limit: Limit = 25):
    act_as_api(conn)
    where = Where()
    where.add("t.vessel_id = %s", device["vessel_id"])
    where.dates("t.recorded_at", from_, to)
    where.when(txn_type, "t.txn_type = %s")
    found, page = paged(conn, f"{TXN_SELECT} where {where} {TXN_ORDER}", where.params, cursor, limit)
    return {"items": found, "page": page}
