"""contracts/domain-4-delivery-notes.yaml: delivery notes from the ERP, assigning flagged notes, the
PDF, the tablet's notes to check in, and the intake. The check-in itself arrives as a sync event
(routers/tablets_sync.py)."""

import hashlib
import logging
from datetime import UTC, date, datetime
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, File, Form, Query, Request, UploadFile
from psycopg.types.json import Jsonb

from ..auth import Intake, PpgAdmin, Tablet, User, act_as_api
from ..core import (Conn, Cursor, Limit, Problem, Where, article_ref, csv_response, device_ref, if_set, one, paged, scope,
                    user_ref, vessel_ref, wants_csv)
from ..schemas import Assign
from ..services.extraction import Extractor, Reading, provide_extractor
from ..services.mailer import Mailer, provide_mailer
from ..services.storage import DocumentStore, provide_storage
from ..services.uploads import read_upload

router = APIRouter()
log = logging.getLogger("seastock")

Storage = Annotated[DocumentStore, Depends(provide_storage)]
Extraction = Annotated[Extractor, Depends(provide_extractor)]

# SD-23: PDF for now. Another file type is added here (media type -> the bytes it starts with, and
# its file extension) with no change to the intake request or response.
ACCEPTED = {"application/pdf": (b"%PDF-", ".pdf")}

STATUS = "case when n.vessel_id is null then 'unassigned' when k.id is null then 'assigned' else 'checked_in' end"

NOTE_FROM = """from delivery_note n
    left join vessel v on v.id = n.vessel_id left join customer c on c.id = v.customer_id
    left join app_user au on au.id = n.assigned_by left join delivery_note_checkin k on k.delivery_note_id = n.id"""

NOTE_SELECT = f"""
  select n.id, n.dn_number, n.dn_date, n.customer_reference, n.imo_on_note, n.vessel_name_on_note, {STATUS} as status,
         {if_set('v.id', vessel_ref())} as vessel, {if_set('au.id', user_ref('au'))} as assigned_by, n.assigned_at,
         n.created_at, jsonb_array_length(n.note_lines) as note_lines_count,
         case when k.id is null then null
              else (select count(*) from delivery_note_checkin_line dl where dl.checkin_id = k.id and dl.result <> 'matched')
         end as differences
    {NOTE_FROM}"""

# The number as scanned or counted: the known article's, else the held scan's, else the note line's
# (a line not received has no scan). delivery_note_checkin_line keeps the article, not the text.
LINE_NUMBER = """coalesce(a.article_number, s.raw_article_number,
    (select nl ->> 'article_number' from jsonb_array_elements(n.note_lines) nl
      where (nl ->> 'line_no') = l.line_no::text limit 1))"""

LINE_FROM = """from delivery_note_checkin_line l
    join delivery_note_checkin k on k.id = l.checkin_id join delivery_note n on n.id = k.delivery_note_id
    left join article a on a.id = l.article_id
    left join unrecognised_scan s on s.checkin_id = l.checkin_id and s.line_no = l.line_no
    left join article ma on ma.id = s.matched_article_id"""

LINE_JSON = f"""jsonb_build_object('line_no', l.line_no, 'article_number', {LINE_NUMBER},
    'article', {if_set('a.id', article_ref('a'))},
    'unrecognised_scan', {if_set('s.id', f"jsonb_build_object('id', s.id, 'status', s.status, 'matched_article', {if_set('ma.id', article_ref('ma'))})")},
    'note_qty', l.note_qty, 'received_qty', l.received_qty, 'result', l.result, 'reason', l.reason,
    'batch_number', l.batch_number)"""

CHECKIN = f"""(select jsonb_build_object('id', ck.id, 'device', {device_ref('kd')}, 'started_at', ck.started_at,
                 'completed_at', ck.completed_at, 'created_at', ck.created_at,
                 'lines', coalesce((select jsonb_agg({LINE_JSON} order by l.line_no) {LINE_FROM} where l.checkin_id = ck.id), '[]'))
               from delivery_note_checkin ck join device kd on kd.id = ck.device_id where ck.delivery_note_id = n.id)"""

NOTE_CSV = [("dn_number", "dn_number"), ("dn_date", "dn_date"), ("customer_reference", "customer_reference"),
            ("imo_on_note", "imo_on_note"), ("vessel_name_on_note", "vessel_name_on_note"), ("status", "status"),
            ("vessel_imo_number", "vessel.imo_number"), ("vessel_name", "vessel.name"),
            ("customer_code", "vessel.customer.customer_code"), ("assigned_at", "assigned_at"), ("created_at", "created_at"),
            ("note_lines_count", "note_lines_count"), ("differences", "differences")]
LINE_CSV = [("dn_number", "dn_number"), ("vessel_imo_number", "vessel.imo_number"), ("vessel_name", "vessel.name"),
            ("customer_code", "vessel.customer.customer_code"), ("line_no", "line.line_no"),
            ("article_number", "line.article_number"), ("product_name", "line.article.product_name"),
            ("note_qty", "line.note_qty"), ("received_qty", "line.received_qty"), ("result", "line.result"),
            ("reason", "line.reason"), ("batch_number", "line.batch_number")]


def note_detail(conn, note_id: UUID) -> dict:
    row = one(conn, f"{NOTE_SELECT} where n.id = %s", note_id)
    extra = one(conn, f"select n.note_lines, {CHECKIN} as checkin from delivery_note n where n.id = %s", note_id)
    return row | extra


def note_in_scope(conn, user: dict, note_id: UUID) -> None:
    """An unassigned note has no customer, so only a PPG Admin sees it; otherwise 404 outside scope."""
    own = user["customer_id"]
    one(conn, """select 1 from delivery_note n left join vessel v on v.id = n.vessel_id
                  where n.id = %s and (%s::uuid is null or v.customer_id = %s)""", note_id, own, own)


@router.get("/delivery-notes", operation_id="listDeliveryNotes")
def list_notes(request: Request, conn: Conn, user: User,
               status: Annotated[str | None, Query(pattern="^(unassigned|assigned|checked_in)$")] = None,
               customer_id: UUID | None = None, vessel_id: UUID | None = None,
               from_: Annotated[date | None, Query(alias="from")] = None, to: date | None = None,
               tally: Annotated[str | None, Query(pattern="^(matched|differences)$")] = None,
               article_id: UUID | None = None, rows: Annotated[str, Query(pattern="^(notes|lines)$")] = "notes",
               q: str | None = None, cursor: Cursor = None, limit: Limit = 25):
    where = Where()
    scope(where, conn, user, customer_id, vessel_id)
    where.dates("n.created_at", from_, to)
    if status == "unassigned":
        where.add("n.vessel_id is null")
    elif status == "assigned":
        where.add("n.vessel_id is not null and k.id is null")
    elif status == "checked_in":
        where.add("k.id is not null")
    differs = "exists (select from delivery_note_checkin_line tl where tl.checkin_id = k.id and tl.result <> 'matched')"
    if tally == "matched":
        where.add(f"k.id is not null and not {differs}")
    elif tally == "differences":
        where.add(f"k.id is not null and {differs}")
    where.when(article_id, "exists (select from delivery_note_checkin_line al where al.checkin_id = k.id and al.article_id = %s)")
    where.search(q, "n.dn_number", "n.customer_reference")
    order = "order by n.created_at desc, n.id"
    if wants_csv(request):
        if rows == "lines":
            found = conn.execute(
                f"""select n.dn_number, {if_set('v.id', vessel_ref())} as vessel, {LINE_JSON} as line
                      {LINE_FROM} left join vessel v on v.id = n.vessel_id left join customer c on c.id = v.customer_id
                     where k.id in (select k.id {NOTE_FROM} where {where})
                     order by n.created_at desc, n.id, l.line_no""", where.params).fetchall()
            return csv_response(found, LINE_CSV, "delivery-note-lines")
        return csv_response(conn.execute(f"{NOTE_SELECT} where {where} {order}", where.params).fetchall(), NOTE_CSV, "delivery-notes")
    found, page = paged(conn, f"{NOTE_SELECT} where {where} {order}", where.params, cursor, limit)
    return {"items": found, "page": page}


@router.get("/delivery-notes/{note_id}", operation_id="getDeliveryNote")
def get_note(note_id: UUID, conn: Conn, user: User):
    note_in_scope(conn, user, note_id)
    return note_detail(conn, note_id)


@router.post("/delivery-notes/{note_id}/assign", operation_id="assignDeliveryNote")
def assign_note(note_id: UUID, body: Assign, conn: Conn, user: PpgAdmin):
    one(conn, "select 1 from delivery_note where id = %s", note_id)
    one(conn, "select 1 from vessel where id = %s", body.vessel_id)
    conn.execute("select assign_delivery_note(%s, %s, %s)", (note_id, body.vessel_id, user["id"]))
    return note_detail(conn, note_id)


@router.get("/delivery-notes/{note_id}/document", operation_id="getDeliveryNoteDocument")
def get_document(note_id: UUID, conn: Conn, user: User, storage: Storage):
    note_in_scope(conn, user, note_id)
    return storage.link(one(conn, "select document_key from delivery_note where id = %s", note_id)["document_key"])


@router.get("/tablet/delivery-notes", operation_id="listTabletDeliveryNotes")
def list_tablet_notes(conn: Conn, device: Tablet, cursor: Cursor = None, limit: Limit = 25):
    act_as_api(conn)
    found, page = paged(conn, """
        select n.id, n.dn_number, n.dn_date, n.customer_reference, n.vessel_name_on_note, n.assigned_at, n.note_lines
          from delivery_note n
         where n.vessel_id = %s and not exists (select from delivery_note_checkin k where k.delivery_note_id = n.id)
         order by n.assigned_at, n.id""", [device["vessel_id"]], cursor, limit)
    return {"items": found, "page": page}


@router.get("/tablet/delivery-notes/{note_id}/document", operation_id="getTabletDeliveryNoteDocument")
def get_tablet_document(note_id: UUID, conn: Conn, device: Tablet, storage: Storage):
    act_as_api(conn)
    key = one(conn, "select document_key from delivery_note where id = %s and vessel_id = %s", note_id, device["vessel_id"])
    return storage.link(key["document_key"])


# Intake (server to server)
def clean_number(value: str | None) -> str:
    """The DN number's one clean form: upper case, every space removed (as receive_delivery_note())."""
    return "".join((value or "").upper().split())


def matches_vessel(conn, reading: Reading) -> bool:
    return bool(reading.imo_number) and conn.execute(
        "select 1 from vessel where imo_number = nullif(clean_imo(%s), '') and status = 'active'",
        (reading.imo_number,)).fetchone() is not None


def optional_mailer() -> Mailer | None:
    """Notifying admins of a flagged note is a courtesy: the audit row and the Overview list carry it,
    so a missing mail setup never refuses a delivery note."""
    try:
        return provide_mailer()
    except Problem:
        return None


def notify_flagged(conn, mailer: Mailer | None, number: str, imo: str | None) -> None:
    if mailer is None:
        log.warning("Delivery note %s is flagged; mail is not configured, so no admin was e-mailed", number)
        return
    admins = [r["email"] for r in conn.execute("select email from app_user where role = 'ppg_admin' and status = 'active'")]
    if not admins:
        return
    try:
        mailer.send(admins, f"Delivery note {number} needs a vessel",
                    f"Delivery note {number} arrived with IMO {imo or '(not read)'}, which matches no active vessel.\n"
                    f"Assign it on the Overview: {mailer.portal_url}/overview\n")
    except Problem:
        log.warning("Delivery note %s is flagged; the admin e-mail could not be sent", number)


@router.post("/delivery-notes/intake", operation_id="intakeDeliveryNote", status_code=201)
def intake_note(conn: Conn, _: Intake, extractor: Extraction, storage: Storage,
                mailer: Annotated[Mailer | None, Depends(optional_mailer)],
                file: Annotated[UploadFile, File()], source: Annotated[str, Form(min_length=1)] = "erp_upload"):
    upload = read_upload(file)
    accepted = ACCEPTED.get(upload.content_type)
    if accepted is None or not upload.data.startswith(accepted[0]):
        raise Problem(415, "unsupported-file-type", "This file type is not accepted",
                      f"Accepted: {', '.join(sorted(ACCEPTED))}.")
    source = source.strip()
    if not source:
        raise Problem(400, "validation", "Some fields are not valid", errors=[{"field": "source", "message": "Must not be blank."}])

    passes = [extractor.read(upload.data, upload.filename or "note", upload.content_type, 1)]
    number = clean_number(passes[0].dn_number)
    if not number:
        raise Problem(422, "dn-not-read", "The DN number could not be read, so nothing was stored")
    if conn.execute("select 1 from delivery_note where dn_number = %s", (number,)).fetchone():
        raise Problem(409, "dn-number-in-use", "A note with this DN number is already stored")
    used = passes[0]
    if not matches_vessel(conn, used):  # Geet, 9 Nov: a second pass before flagging
        passes.append(extractor.read(upload.data, upload.filename or "note", upload.content_type, 2))
        second = passes[1]
        if matches_vessel(conn, second) and clean_number(second.dn_number) in ("", number):
            used = second

    digest = hashlib.sha256(upload.data).hexdigest()
    key = f"delivery-notes/{datetime.now(UTC):%Y/%m}/{uuid4()}{accepted[1]}"
    storage.put(key, upload.data, upload.content_type)
    note_id = conn.execute(
        "select receive_delivery_note(%s, %s, %s, %s, %s, %s, %s, %s, %s, %s) as id",
        (number, used.dn_date, used.customer_reference, used.imo_number, used.vessel_name,
         Jsonb({"passes": [p.raw for p in passes], "used_pass": passes.index(used) + 1}), Jsonb(used.lines),
         key, digest, source)).fetchone()["id"]
    note = note_detail(conn, note_id)
    if note["status"] == "unassigned":
        notify_flagged(conn, mailer, number, note["imo_on_note"])
    return note
