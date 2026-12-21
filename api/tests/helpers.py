"""Small builders the domain tests share."""

import io
from uuid import uuid4

from openpyxl import Workbook

PDF = b"%PDF-1.7\n% a delivery note\n"


def problem(response, status: int, code: str):
    assert response.status_code == status, response.text
    assert response.headers["content-type"].startswith("application/problem+json")
    assert response.json()["type"] == f"/problems/{code}", response.text
    return response.json()


def item(kind="consumption", number="179061", cans=2, **extra) -> dict:
    return {"event_type": "item", "client_event_id": str(uuid4()), "client_txn_id": str(uuid4()), "kind": kind,
            "source": "label_scan", "article_number": number, "quantity_cans": cans, "recorded_at": "2026-11-09T07:55:00Z"} | extra


def adjustment(number="179061", cans=-1, reason="Can found damaged", **extra) -> dict:
    return {"event_type": "adjustment", "client_event_id": str(uuid4()), "client_txn_id": str(uuid4()),
            "article_number": number, "quantity_cans": cans, "reason": reason, "recorded_at": "2026-11-09T08:00:00Z"} | extra


def checkin(note_id: str, lines: list[dict], **extra) -> dict:
    return {"event_type": "checkin", "client_event_id": str(uuid4()), "delivery_note_id": note_id,
            "started_at": "2026-11-08T10:02:00Z", "completed_at": "2026-11-08T10:40:00Z", "lines": lines} | extra


def upload(tablet, session: str, *events) -> list[dict]:
    done = tablet.post(f"/tablet/sync-sessions/{session}/events", {"events": list(events)})
    assert done.status_code == 200, done.text
    return done.json()["results"]


def finish(tablet, session: str, sent: int) -> dict:
    done = tablet.post(f"/tablet/sync-sessions/{session}/complete", {"events_sent": sent})
    assert done.status_code == 200, done.text
    return done.json()


def xlsx(rows: list[list]) -> bytes:
    book = Workbook()
    for row in rows:
        book.active.append(row)
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


XLSX_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def reading(dn="5324641215", imo="9074729", lines=None, **extra) -> dict:
    """What the extraction service answers for one pass."""
    return {"dn_number": dn, "dn_date": "2026-11-06", "customer_reference": "PO 4500912273", "imo_number": imo,
            "vessel_name": "MV ALPHA ONE",
            "lines": lines if lines is not None else [{"line_no": 1, "article_number": "179061", "qty_cans": 8},
                                                      {"line_no": 2, "article_number": "184520", "qty_cans": 4}]} | extra


def intake(client, services, *answers, data=PDF, content_type="application/pdf", key="test-intake-key", source=None):
    services.extractor.answers.extend(answers)
    form = {"source": source} if source is not None else {}
    return client.post("/api/v1/delivery-notes/intake", headers={"X-Intake-Key": key} if key else {},
                       files={"file": ("note.pdf", data, content_type)}, data=form)
