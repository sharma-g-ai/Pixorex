"""contracts/domain-2-tablets-enrolment-sync.yaml: the tablet list, enrolment codes, enrolling, sync
and the held (quarantined) events.

Each uploaded event is handled on its own inside a savepoint. Anything that cannot be applied is
held in quarantined_event with one of the seven codes; a single event is never rejected, so one bad
event never fails a sync.
"""

import json
import logging
import uuid
from datetime import datetime
from typing import Annotated
from uuid import UUID

import psycopg
from fastapi import APIRouter, Depends, Header, Query, Response
from psycopg.types.json import Jsonb

from ..auth import PpgAdmin, Tablet, User, act_as_api, act_as_tablet
from ..config import settings
from ..core import (DEVICE_STATUS, Conn, Cursor, Limit, Problem, Where, device_ref, if_set, one, paged, scope, user_ref,
                    vessel_in_scope, vessel_ref)
from ..errors import TooManyAttempts
from ..schemas import CloseHeldEvent, CodeCheck, Enrol, Events, Revoke, SyncComplete, SyncStart
from ..services import codes, signatures

router = APIRouter()
log = logging.getLogger("seastock")

Secret = Annotated[str, Depends(codes.provide_secret)]

DEVICE_SELECT = f"""
  select {device_ref()} || jsonb_build_object(
           'status', {DEVICE_STATUS.format('d')}, 'model_supported', d.model_supported, 'os_version', d.os_version,
           'app_version', d.app_version, 'vessel', {vessel_ref()}, 'enrolled_at', d.enrolled_at,
           'first_synced_at', d.first_synced_at, 'retire_requested_at', d.retire_requested_at,
           'retired_at', d.retired_at, 'revoked_at', d.revoked_at, 'revoke_reason', d.revoke_reason) as row
    from device d join vessel v on v.id = d.vessel_id join customer c on c.id = v.customer_id"""

SESSION_SELECT = f"""
  select s.id, s.status, s.started_at, s.completed_at, s.events_received, s.events_applied, s.events_duplicate,
         s.events_quarantined, s.events_rejected, v.last_synced_at as vessel_last_synced_at,
         {DEVICE_STATUS.format('d')} as device_status
    from sync_session s join vessel v on v.id = s.vessel_id join device d on d.id = s.device_id"""

HELD_SELECT = f"""
  select q.id, q.event_type, {vessel_ref()} as vessel, {device_ref()} as device, q.payload, q.error_code,
         q.error_detail, q.created_at, q.status, {if_set('u.id', user_ref())} as resolved_by, q.resolved_at,
         q.resolution_note, n.dn_number
    from quarantined_event q join vessel v on v.id = q.vessel_id join customer c on c.id = v.customer_id
    join device d on d.id = q.device_id left join app_user u on u.id = q.resolved_by
    left join delivery_note n on n.id::text = q.payload ->> 'delivery_note_id'"""

COUNTER = {"applied": "events_applied", "duplicate": "events_duplicate", "quarantined": "events_quarantined",
           "rejected": "events_rejected"}
EVENT_TYPES = {"checkin", "item", "adjustment"}
# Derives an ID for an event sent without a usable client_event_id, so a re-send is still a duplicate.
EVENT_NAMESPACE = uuid.UUID("5e1d8a0c-2f4b-4c6e-9a3d-7b1c0e2f4a60")


# Tablets (portal)
def get_device(conn, device_id: UUID) -> dict:
    return one(conn, f"{DEVICE_SELECT} where d.id = %s", device_id)["row"]


def device_in_scope(conn, user: dict, device_id: UUID) -> None:
    """404 for a tablet of a vessel outside the caller's customer."""
    vessel_in_scope(conn, user, one(conn, "select vessel_id from device where id = %s", device_id)["vessel_id"])


@router.get("/devices", operation_id="listDevices")
def list_devices(conn: Conn, user: User,
                 status: Annotated[str | None, Query(pattern="^(active|retiring|retired|revoked)$")] = None,
                 vessel_id: UUID | None = None, cursor: Cursor = None, limit: Limit = 25):
    where = Where()
    scope(where, conn, user, vessel_id=vessel_id)
    where.when(status, f"{DEVICE_STATUS.format('d')} = %s")
    found, page = paged(conn, f"{DEVICE_SELECT} where {where} order by d.enrolled_at desc, d.id", where.params, cursor, limit)
    return {"items": [r["row"] for r in found], "page": page}


@router.post("/devices/{device_id}/request-retirement", operation_id="requestDeviceRetirement")
def request_retirement(device_id: UUID, conn: Conn, user: User):
    device_in_scope(conn, user, device_id)
    conn.execute("select request_device_retirement(%s, %s)", (device_id, user["id"]))
    return get_device(conn, device_id)


@router.post("/devices/{device_id}/retire", operation_id="retireDevice")
def retire(device_id: UUID, conn: Conn, user: User):
    device_in_scope(conn, user, device_id)
    conn.execute("select retire_device(%s, %s)", (device_id, user["id"]))
    return get_device(conn, device_id)


@router.post("/devices/{device_id}/revoke", operation_id="revokeDevice")
def revoke(device_id: UUID, body: Revoke, conn: Conn, user: User):
    if not body.reason.strip():
        raise Problem(400, "validation", "Some fields are not valid", errors=[{"field": "reason", "message": "Must not be blank."}])
    device_in_scope(conn, user, device_id)
    conn.execute("select revoke_device(%s, %s, %s)", (device_id, body.reason.strip(), user["id"]))
    return get_device(conn, device_id)


# Enrolment codes (portal)
CODE_TRIES = 3  # a clash with any stored keyed hash draws again, at most 3 times (domain-2)


@router.post("/vessels/{vessel_id}/enrolment-codes", operation_id="issueEnrolmentCode", status_code=201)
def issue_code(vessel_id: UUID, conn: Conn, user: User, secret: Secret, idempotency_key: Annotated[UUID, Header()]):
    vessel_in_scope(conn, user, vessel_id)
    for attempt in range(1, CODE_TRIES + 1):
        code = codes.new_enrolment_code()
        try:
            with conn.transaction():
                code_id = conn.execute("select issue_enrolment_code(%s, %s, %s) as id",
                                       (vessel_id, user["id"], codes.keyed_hash(secret, code))).fetchone()["id"]
            break
        except psycopg.errors.UniqueViolation as error:
            if error.diag.constraint_name != "enrolment_code_hash_unique" or attempt == CODE_TRIES:
                raise
    row = one(conn, f"""select e.id, {user_ref()} as issued_by, e.issued_at, e.expires_at
                          from device_enrolment_code e join app_user u on u.id = e.issued_by where e.id = %s""", code_id)
    return row | {"code": code}


@router.post("/enrolment-codes/{code_id}/cancel", operation_id="cancelEnrolmentCode", status_code=204)
def cancel_code(code_id: UUID, conn: Conn, user: User):
    vessel_in_scope(conn, user, one(conn, "select vessel_id from device_enrolment_code where id = %s", code_id)["vessel_id"])
    conn.execute("select cancel_enrolment_code(%s, %s)", (code_id, user["id"]))
    return Response(status_code=204)


# Enrolling (tablet, before it has a key on record)
def count_attempt(install_id: str) -> None:
    wait = codes.enrolment_attempts.hit(install_id)
    if wait is not None:
        raise TooManyAttempts(wait)


@router.post("/tablet/enrolment/check", operation_id="checkEnrolmentCode")
def check_code(body: CodeCheck, conn: Conn, secret: Secret):
    count_attempt(body.install_id)
    found = conn.execute("select result, vessel_id from check_enrolment_code(%s)", (codes.keyed_hash(secret, body.code),)).fetchone()
    vessel = None
    if found["result"] == "ok":
        vessel = one(conn, f"select {vessel_ref()} as ref from vessel v join customer c on c.id = v.customer_id where v.id = %s",
                     found["vessel_id"])["ref"]
    return {"result": found["result"], "vessel": vessel}


@router.post("/tablet/enrolment", operation_id="enrolDevice", status_code=201)
def enrol(body: Enrol, conn: Conn, secret: Secret):
    try:
        signatures.load_public_key(body.public_key)
    except ValueError as error:
        raise Problem(400, "validation", "Some fields are not valid",
                      errors=[{"field": "public_key", "message": str(error)}]) from error
    count_attempt(body.install_id)
    device_id = conn.execute(
        "select enrol_device(%s, %s, %s, %s, %s, %s, %s, %s) as id",
        (codes.keyed_hash(secret, body.code), body.install_id, body.public_key, body.platform, body.model,
         body.model in settings().supported_models, body.os_version, body.app_version),
    ).fetchone()["id"]
    device = get_device(conn, device_id)
    return {"device": device, "vessel": device["vessel"]}


# Sync (tablet)
def session_view(conn, session_id: UUID) -> dict:
    act_as_api(conn)
    return one(conn, f"{SESSION_SELECT} where s.id = %s", session_id)


@router.post("/tablet/sync-sessions", operation_id="startSyncSession", status_code=201)
def start_session(body: SyncStart, conn: Conn, device: Tablet, response: Response):
    lookup = "select id from sync_session where device_id = %s and client_sync_id = %s"
    existing = conn.execute(lookup, (device["id"], body.client_sync_id)).fetchone()
    if existing is None:
        # sync_admit() fails any session this tablet left open; a parallel start of the same ID inserts nothing.
        existing = conn.execute(
            """insert into sync_session (device_id, vessel_id, client_sync_id, client_clock_at)
               values (%s, %s, %s, %s) returning id""",
            (device["id"], device["vessel_id"], body.client_sync_id, body.client_clock_at)).fetchone()
        if existing is not None:
            act_as_api(conn)
            conn.execute("update device set app_version = %s where id = %s and app_version <> %s",
                         (body.app_version, device["id"], body.app_version))
            return session_view(conn, existing["id"])
        existing = conn.execute(lookup, (device["id"], body.client_sync_id)).fetchone()
    response.status_code = 200
    return session_view(conn, existing["id"])


def open_session(conn, session_id: UUID, device: dict) -> dict:
    session = conn.execute("select id, status from sync_session where id = %s and device_id = %s",
                           (session_id, device["id"])).fetchone()
    if session is None:
        raise Problem(404, "not-found", "Not found")
    return session


class Hold(Exception):
    """The event cannot be applied: held in quarantined_event with this code."""

    def __init__(self, code: str, detail: dict | None = None):
        super().__init__(code)
        self.code, self.detail = code, detail


def bad(field: str, message: str) -> Hold:
    return Hold("invalid_payload", {"field": field, "message": message})


def need_uuid(raw: dict, key: str, required: bool = True) -> UUID | None:
    value = raw.get(key)
    if value is None and not required:
        return None
    try:
        return UUID(value) if isinstance(value, str) else _raise()
    except ValueError as error:
        raise bad(key, "Must be a UUID.") from error


def need_time(raw: dict, key: str) -> datetime:
    value = raw.get(key)
    try:
        parsed = datetime.fromisoformat(value) if isinstance(value, str) else _raise()
    except ValueError as error:
        raise bad(key, "Must be an RFC 3339 time.") from error
    if parsed.tzinfo is None:
        raise bad(key, "Must carry a time zone (UTC).")
    return parsed


def need_int(raw: dict, key: str) -> int:
    value = raw.get(key)
    if isinstance(value, bool) or not isinstance(value, int):
        raise bad(key, "Must be a whole number.")
    return value


def need_text(raw: dict, key: str, required: bool = True) -> str | None:
    value = raw.get(key)
    if value is None and not required:
        return None
    if not isinstance(value, str) or (required and not value.strip()):
        raise bad(key, "Must be text, not blank." if required else "Must be text.")
    return value


def _raise():
    raise ValueError


def event_id(raw) -> UUID:
    """The event's client_event_id, or one derived from its content when it has none that is usable."""
    if isinstance(raw, dict) and isinstance(raw.get("client_event_id"), str):
        try:
            return UUID(raw["client_event_id"])
        except ValueError:
            pass
    return uuid.uuid5(EVENT_NAMESPACE, json.dumps(raw, sort_keys=True, separators=(",", ":"), default=str))


def article_id(conn, number: str) -> UUID | None:
    """Exact article number match; a retired article still matches."""
    row = conn.execute("select id from article where article_number = btrim(%s)", (number,)).fetchone()
    return row["id"] if row else None


def applied(transactions: int, unrecognised: int) -> dict:
    return {"outcome": "applied", "posted": {"transactions": transactions, "unrecognised_scans": unrecognised}}


def apply_checkin(conn, session: dict, device: dict, raw: dict, client_event: UUID) -> dict:
    note = need_uuid(raw, "delivery_note_id")
    started, completed = need_time(raw, "started_at"), need_time(raw, "completed_at")
    if not isinstance(raw.get("lines"), list):
        raise bad("lines", "Must be a list.")
    act_as_api(conn)  # record_checkin() is the API's action; it checks the note against the session's vessel
    result = conn.execute("select record_checkin(%s, %s, %s, %s, %s, %s) as r",
                          (session["id"], client_event, note, started, completed, Jsonb(raw["lines"]))).fetchone()["r"]
    act_as_tablet(conn, device["id"])
    if result["outcome"] == "quarantined":
        raise Hold(result["error_code"], result.get("error_detail"))
    if result["outcome"] == "duplicate":
        return {"outcome": "duplicate"}
    return applied(result["transactions"], result["unrecognised_scans"])


def apply_item(conn, session: dict, device: dict, raw: dict, client_event: UUID) -> dict:
    txn = need_uuid(raw, "client_txn_id")
    kind, source = raw.get("kind"), raw.get("source")
    if kind not in ("consumption", "baseline"):
        raise bad("kind", "Must be consumption or baseline.")
    if source not in ("label_scan", "manual_entry"):
        raise bad("source", "Must be label_scan or manual_entry.")
    number = need_text(raw, "article_number")
    cans = need_int(raw, "quantity_cans")
    recorded = need_time(raw, "recorded_at")
    batch = need_uuid(raw, "client_batch_id", required=False)
    batch_number = need_text(raw, "batch_number", required=False)
    label = raw.get("raw_label_json", {})
    if not isinstance(label, dict):
        raise bad("raw_label_json", "Must be an object.")
    if conn.execute("""select 1 from inventory_transaction where device_id = %s and client_txn_id = %s
                       union all select 1 from unrecognised_scan where device_id = %s and client_scan_id = %s""",
                    (device["id"], txn, device["id"], txn)).fetchone():
        return {"outcome": "duplicate"}
    if cans < 1:
        raise Hold("invalid_quantity", {"field": "quantity_cans", "message": "Must be at least 1."})
    if kind == "baseline":
        if batch is None:
            raise bad("client_batch_id", "Required for a baseline line.")
        closed = conn.execute("select baseline_batch_id from vessel where id = %s", (device["vessel_id"],)).fetchone()
        if closed and closed["baseline_batch_id"] and closed["baseline_batch_id"] != batch:
            raise Hold("baseline_closed", {"baseline_batch_id": str(closed["baseline_batch_id"])})
    article = article_id(conn, number)
    if article is None:
        conn.execute(
            """insert into unrecognised_scan (vessel_id, device_id, sync_session_id, client_scan_id, scan_kind,
                 raw_article_number, raw_label_json, quantity_cans, client_batch_id, batch_number, recorded_at)
               values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
            (device["vessel_id"], device["id"], session["id"], txn, kind, number.strip(), Jsonb(label), cans, batch,
             batch_number, recorded))
        return applied(0, 1)
    conn.execute(
        """insert into inventory_transaction (vessel_id, article_id, txn_type, source, origin, sync_session_id, device_id,
             quantity_cans, client_txn_id, client_batch_id, batch_number, recorded_at)
           values (%s, %s, %s, %s, 'device', %s, %s, %s, %s, %s, %s, %s)""",
        (device["vessel_id"], article, kind, source, session["id"], device["id"], -cans if kind == "consumption" else cans,
         txn, batch, batch_number, recorded))
    return applied(1, 0)


def apply_adjustment(conn, session: dict, device: dict, raw: dict, client_event: UUID) -> dict:
    txn = need_uuid(raw, "client_txn_id")
    number = need_text(raw, "article_number")
    cans = need_int(raw, "quantity_cans")
    recorded = need_time(raw, "recorded_at")
    reason = need_text(raw, "reason", required=False)
    if not number.strip().isdigit() or not 5 <= len(number.strip()) <= 8:
        raise bad("article_number", "Must be 5 to 8 digits.")
    if conn.execute("select 1 from inventory_transaction where device_id = %s and client_txn_id = %s",
                    (device["id"], txn)).fetchone():
        return {"outcome": "duplicate"}
    if cans == 0:
        raise Hold("invalid_quantity", {"field": "quantity_cans", "message": "Must not be 0."})
    if not (reason or "").strip():
        raise Hold("reason_required", {"field": "reason", "message": "An adjustment needs a reason."})
    article = article_id(conn, number)
    if article is None:
        # unrecognised_scan takes receipts, consumption and baseline only, so this is the catch-all.
        raise bad("article_number", f"Article {number.strip()} is not in the master list.")
    conn.execute(
        """insert into inventory_transaction (vessel_id, article_id, txn_type, source, origin, sync_session_id, device_id,
             quantity_cans, client_txn_id, reason, recorded_at)
           values (%s, %s, 'adjustment', 'manual_adjustment', 'device', %s, %s, %s, %s, %s, %s)""",
        (device["vessel_id"], article, session["id"], device["id"], cans, txn, reason.strip(), recorded))
    return applied(1, 0)


APPLY = {"checkin": apply_checkin, "item": apply_item, "adjustment": apply_adjustment}


def handle(conn, session: dict, device: dict, raw) -> dict:
    """One event's outcome. Its writes roll back alone if it is held."""
    client_event = event_id(raw)
    kind = raw.get("event_type") if isinstance(raw, dict) else None
    if conn.execute("select 1 from quarantined_event where device_id = %s and client_event_id = %s",
                    (device["id"], client_event)).fetchone():
        return {"client_event_id": client_event, "outcome": "duplicate"}
    try:
        with conn.transaction():
            if kind not in EVENT_TYPES:
                raise bad("event_type", "Must be checkin, item or adjustment.")
            result = APPLY[kind](conn, session, device, raw, client_event)
    except Hold as hold:
        result = hold_event(conn, session, device, raw, client_event, kind, hold.code, hold.detail)
    except (psycopg.errors.RaiseException, psycopg.errors.IntegrityError, psycopg.errors.DataError) as error:
        # A database rule refused it. baseline_closed comes from a baseline batch closed by a parallel
        # upload; anything else is the catch-all, so one bad event never fails the sync.
        rule = error.diag.constraint_name or error.diag.message_primary
        if rule == "baseline_closed":
            result = hold_event(conn, session, device, raw, client_event, kind, "baseline_closed", None)
        else:
            log.warning("Sync event %s held after database rule %s", client_event, rule)
            result = hold_event(conn, session, device, raw, client_event, kind, "invalid_payload", {"rule": rule})
    return {"client_event_id": client_event} | result


def hold_event(conn, session, device, raw, client_event, kind, code: str, detail) -> dict:
    conn.execute(
        """insert into quarantined_event (vessel_id, device_id, sync_session_id, client_event_id, event_type, payload,
             error_code, error_detail) values (%s, %s, %s, %s, %s, %s, %s, %s)""",
        (device["vessel_id"], device["id"], session["id"], client_event, kind if kind in EVENT_TYPES else "unknown",
         Jsonb(raw), code, Jsonb(detail) if detail is not None else None))
    return {"outcome": "quarantined", "error_code": code, "error_detail": detail}


@router.post("/tablet/sync-sessions/{session_id}/events", operation_id="uploadSyncEvents")
def upload_events(session_id: UUID, body: Events, conn: Conn, device: Tablet):
    session = open_session(conn, session_id, device)
    if session["status"] != "in_progress":
        raise Problem(409, "session-finished", "This session has already finished")
    results = [handle(conn, session, device, raw) for raw in body.events]
    added = {field: 0 for field in COUNTER.values()}
    for result in results:
        added[COUNTER[result["outcome"]]] += 1
    assignments = ", ".join(f"{field} = {field} + %s" for field in added)
    conn.execute(f"update sync_session set events_received = events_received + %s, {assignments} where id = %s",
                 [len(results), *added.values(), session_id])
    return {"results": results}


@router.post("/tablet/sync-sessions/{session_id}/complete", operation_id="completeSyncSession")
def complete_session(session_id: UUID, body: SyncComplete, conn: Conn, device: Tablet):
    open_session(conn, session_id, device)
    counts = conn.execute("""select status, events_received, events_applied, events_duplicate, events_quarantined,
                                    events_rejected from sync_session where id = %s for update""", (session_id,)).fetchone()
    if counts["status"] == "in_progress":
        counted = counts["events_applied"] + counts["events_duplicate"] + counts["events_quarantined"]
        succeeded = (body.events_sent == counts["events_received"] and counts["events_rejected"] == 0
                     and counted == counts["events_received"])
        detail = None if succeeded else {"events_sent": body.events_sent, "events_received": counts["events_received"]}
        # sync_finished() then moves last_synced_at and retires a tablet prepared to retire.
        conn.execute("update sync_session set status = %s, completed_at = now(), error_detail = %s where id = %s",
                     ("succeeded" if succeeded else "failed", Jsonb(detail) if detail else None, session_id))
    return session_view(conn, session_id)


# Held events (portal)
def summary(row: dict) -> str:
    """One readable line made from the payload, which may be malformed."""
    raw = row["payload"] if isinstance(row["payload"], dict) else {}
    number = raw.get("article_number") if isinstance(raw.get("article_number"), str) else "?"
    cans = raw.get("quantity_cans") if isinstance(raw.get("quantity_cans"), int) else "?"
    if row["event_type"] == "checkin":
        lines = raw.get("lines") if isinstance(raw.get("lines"), list) else []
        total = sum(line["received_qty"] for line in lines if isinstance(line, dict)
                    and isinstance(line.get("received_qty"), int) and not isinstance(line.get("received_qty"), bool))
        return f"Check-in of delivery note {row['dn_number'] or '(unknown note)'}, {len(lines)} lines, {total} cans"
    if row["event_type"] == "item":
        what = "Baseline count" if raw.get("kind") == "baseline" else "Consumption"
        return f"{what} of {cans} cans of article {number}"
    if row["event_type"] == "adjustment":
        return f"Adjustment of {cans:+} cans of article {number}" if isinstance(cans, int) else f"Adjustment of article {number}"
    return "An event of an unknown type"


def held(row: dict) -> dict:
    dn = row.pop("dn_number")
    return row | {"summary": summary(row | {"dn_number": dn})}


@router.get("/quarantined-events", operation_id="listQuarantinedEvents")
def list_held(conn: Conn, user: User, status: Annotated[str, Query(pattern="^(open|resolved|dismissed)$")] = "open",
              customer_id: UUID | None = None, vessel_id: UUID | None = None, cursor: Cursor = None, limit: Limit = 25):
    where = Where()
    scope(where, conn, user, customer_id, vessel_id)
    where.add("q.status = %s", status)
    found, page = paged(conn, f"{HELD_SELECT} where {where} order by q.created_at desc, q.id", where.params, cursor, limit)
    return {"items": [held(r) for r in found], "page": page}


@router.post("/quarantined-events/{event_id}/close", operation_id="closeQuarantinedEvent")
def close_held(event_id: UUID, body: CloseHeldEvent, conn: Conn, user: PpgAdmin):
    one(conn, "select 1 from quarantined_event where id = %s", event_id)
    if not body.resolution_note.strip():
        raise Problem(400, "validation", "Some fields are not valid",
                      errors=[{"field": "resolution_note", "message": "Must not be blank."}])
    conn.execute("select close_quarantined_event(%s, %s, %s, %s)", (event_id, body.outcome, body.resolution_note.strip(), user["id"]))
    return held(one(conn, f"{HELD_SELECT} where q.id = %s", event_id))
