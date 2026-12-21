"""contracts/domain-4-delivery-notes.yaml"""

from .conftest import ARTICLE, VESSEL_A, VESSEL_B, enrol, new_session
from .helpers import checkin, finish, intake, problem, reading, upload


def test_intake_matches_the_vessel_by_clean_imo(client, services, ppg):
    done = intake(client, services, reading(dn="53246 41215", imo="IMO 9074729"), source="erp_upload")
    assert done.status_code == 201, done.text
    note = done.json()
    assert note["dn_number"] == "5324641215" and note["status"] == "assigned" and note["vessel"]["id"] == VESSEL_A
    assert note["imo_on_note"] == "9074729" and note["assigned_by"] is None and note["note_lines_count"] == 2
    assert note["checkin"] is None and services.extractor.passes == [1]
    assert len(services.store.files) == 1
    received = ppg.get("/audit-log?category=delivery_notes").json()["items"][0]
    assert received["action"] == "dn_received" and received["actor_type"] == "system" and received["details"] == {"source": "erp_upload"}
    problem(intake(client, services, reading()), 409, "dn-number-in-use")


def test_intake_refusals(client, services):
    problem(intake(client, services, key=None), 401, "unauthorized")
    problem(intake(client, services, key="wrong"), 401, "unauthorized")
    problem(intake(client, services, data=b"PK zip", content_type="application/zip"), 415, "unsupported-file-type")
    problem(intake(client, services, data=b"not a pdf"), 415, "unsupported-file-type")
    problem(intake(client, services, reading(dn="  ")), 422, "dn-not-read")
    assert services.store.files == {}  # nothing kept


def test_unmatched_note_is_flagged_after_a_second_pass(client, services, ppg, alpha):
    note = intake(client, services, reading(imo="9512345"), reading(imo="9512345")).json()
    assert note["status"] == "unassigned" and note["vessel"] is None and services.extractor.passes == [1, 2]
    assert services.mailer.sent[-1]["to"] == ["dana@ppg.example"] and "5324641215" in services.mailer.sent[-1]["subject"]
    flagged = ppg.get("/delivery-notes?status=unassigned").json()["items"]
    assert [n["id"] for n in flagged] == [note["id"]]
    assert alpha.get("/delivery-notes").json()["items"] == []  # an unassigned note has no customer
    problem(alpha.get(f"/delivery-notes/{note['id']}"), 404, "not-found")
    entry = ppg.get("/audit-log?category=delivery_notes").json()["items"]
    assert "dn_not_on_vessel_list" in [e["action"] for e in entry]
    problem(alpha.post(f"/delivery-notes/{note['id']}/assign", json={"vessel_id": VESSEL_A}), 403, "forbidden")
    assigned = ppg.post(f"/delivery-notes/{note['id']}/assign", json={"vessel_id": VESSEL_A}).json()
    assert assigned["status"] == "assigned" and assigned["assigned_by"]["full_name"] == "Dana Whitfield"
    assert alpha.get(f"/delivery-notes/{note['id']}").status_code == 200


def test_second_pass_can_match(client, services):
    note = intake(client, services, reading(imo=None), reading(imo="9176187")).json()
    assert note["status"] == "assigned" and note["vessel"]["id"] == VESSEL_B


def test_assign_rules(client, services, ppg):
    note = intake(client, services, reading()).json()
    ppg.patch(f"/vessels/{VESSEL_B}", json={"status": "inactive"})
    problem(ppg.post(f"/delivery-notes/{note['id']}/assign", json={"vessel_id": VESSEL_B}), 409, "vessel-inactive")
    problem(ppg.post(f"/delivery-notes/{note['id']}/assign", json={"vessel_id": ARTICLE}), 404, "not-found")


def test_checkin_posts_receipts(client, services, ppg, alpha, anyone):
    note = intake(client, services, reading(lines=[{"line_no": 1, "article_number": "179061", "qty_cans": 8},
                                                   {"line_no": 2, "article_number": "184520", "qty_cans": 4},
                                                   {"line_no": 3, "article_number": "184520", "qty_cans": 1}])).json()
    tablet, _ = enrol(ppg, anyone)
    assert [n["id"] for n in tablet.get("/tablet/delivery-notes").json()["items"]] == [note["id"]]
    assert tablet.get(f"/tablet/delivery-notes/{note['id']}/document").json()["url"].startswith("https://files.example/")
    session = new_session(tablet)
    lines = [{"line_no": 1, "article_number": "179061", "received_qty": 8, "batch_number": "B789201"},
             {"line_no": 2, "article_number": "184520", "received_qty": 3, "reason": "One can dented"},
             {"line_no": 3, "article_number": "184520", "received_qty": 0, "reason": "Not delivered"},
             {"line_no": 4, "article_number": "999999", "received_qty": 2, "reason": "Not on the note"}]
    sent = checkin(note["id"], lines)
    result = upload(tablet, session, sent)[0]
    assert result["outcome"] == "applied" and result["posted"] == {"transactions": 2, "unrecognised_scans": 1}
    assert upload(tablet, session, sent | {"client_event_id": "6a1d2c8e-0f4b-4f7e-9a3d-2b7c9e1f0a55"})[0]["outcome"] == "duplicate"
    finish(tablet, session, 2)
    detail = alpha.get(f"/delivery-notes/{note['id']}").json()
    assert detail["status"] == "checked_in" and detail["differences"] == 3
    tally = {line["line_no"]: line for line in detail["checkin"]["lines"]}
    assert tally[1]["result"] == "matched" and tally[2]["result"] == "short" and tally[3]["result"] == "not_received"
    assert tally[3]["article_number"] == "184520"
    assert tally[4]["result"] == "not_on_note" and tally[4]["article"] is None
    assert tally[4]["article_number"] == "999999" and tally[4]["unrecognised_scan"]["status"] == "open"
    assert tablet.get("/tablet/delivery-notes").json()["items"] == []
    receipts = alpha.get("/transactions?txn_type=receipt").json()["items"]
    assert sorted(t["quantity_cans"] for t in receipts) == [3, 8]
    assert receipts[0]["checkin_line"]["dn_number"] == "5324641215"
    problem(ppg.post(f"/delivery-notes/{note['id']}/assign", json={"vessel_id": VESSEL_B}), 409, "note-checked-in")
    assert [n["id"] for n in alpha.get("/delivery-notes?tally=differences").json()["items"]] == [note["id"]]
    assert alpha.get("/delivery-notes?tally=matched").json()["items"] == []
    assert [n["id"] for n in alpha.get(f"/delivery-notes?article_id={ARTICLE}").json()["items"]] == [note["id"]]
    csv_lines = alpha.get("/delivery-notes?rows=lines", headers={"Accept": "text/csv"})
    assert csv_lines.headers["content-type"].startswith("text/csv")
    assert csv_lines.text.splitlines()[0].startswith("dn_number,vessel_imo_number") and len(csv_lines.text.splitlines()) == 5
    assert alpha.get(f"/delivery-notes/{note['id']}/document").json()["url"]


def test_checkin_rules(client, services, ppg, anyone):
    note = intake(client, services, reading()).json()
    other = intake(client, services, reading(dn="5324641216", imo="9176187")).json()
    tablet, _ = enrol(ppg, anyone)
    session = new_session(tablet)
    good = [{"line_no": 1, "article_number": "179061", "received_qty": 8}, {"line_no": 2, "article_number": "184520", "received_qty": 4}]
    results = upload(tablet, session,
                     checkin(other["id"], good),
                     checkin(note["id"], [good[0] | {"received_qty": 7}, good[1]]),
                     checkin(note["id"], [good[0], good[0]]),
                     checkin(note["id"], [good[0], {"line_no": 9, "article_number": "1", "received_qty": 0, "reason": "x"}]),
                     checkin(note["id"], good, started_at="2026-11-09T00:00:00Z"))
    assert [r["error_code"] for r in results] == ["dn_not_assigned_to_vessel", "reason_required", "invalid_line_no",
                                                 "invalid_quantity", "invalid_payload"]
    problem(tablet.get(f"/tablet/delivery-notes/{other['id']}/document"), 404, "not-found")
    assert upload(tablet, session, checkin(note["id"], good))[0]["outcome"] == "applied"
    # SD-22: the same note checked in again from another tablet of the vessel is held, not posted twice.
    ppg.post(f"/devices/{tablet.device_id}/retire")
    replacement, _ = enrol(ppg, anyone)
    held = upload(replacement, new_session(replacement), checkin(note["id"], good))[0]
    assert held["outcome"] == "quarantined" and held["error_code"] == "checkin_exists"
