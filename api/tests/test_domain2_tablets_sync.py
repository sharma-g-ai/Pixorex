"""contracts/domain-2-tablets-enrolment-sync.yaml"""

from uuid import uuid4

from .conftest import VESSEL_A, VESSEL_B, TabletCaller, enrol, new_key, new_session
from .helpers import adjustment, finish, item, problem, upload


# Enrolment
def test_issue_check_and_enrol(ppg, alpha, anyone):
    problem(alpha.post(f"/vessels/{VESSEL_B}/enrolment-codes"), 404, "not-found")
    issued = alpha.post(f"/vessels/{VESSEL_A}/enrolment-codes").json()
    assert len(issued["code"]) == 6 and issued["issued_by"]["full_name"] == "Ingrid Solberg"
    assert ppg.get(f"/vessels/{VESSEL_A}").json()["open_enrolment_code"]["id"] == issued["id"]
    install = uuid4().hex
    checked = anyone.post("/tablet/enrolment/check", json={"code": issued["code"], "install_id": install}).json()
    assert checked["result"] == "ok" and checked["vessel"]["imo_number"] == "9074729"
    unknown = "000000" if issued["code"] != "000000" else "000001"
    assert anyone.post("/tablet/enrolment/check", json={"code": unknown, "install_id": install}).json() == \
        {"result": "code_unknown", "vessel": None}
    key, public = new_key()
    body = {"code": issued["code"], "install_id": install, "public_key": public, "platform": "android",
            "model": "Samsung Galaxy Tab Active5", "os_version": "14", "app_version": "1.0.3"}
    done = anyone.post("/tablet/enrolment", json=body)
    assert done.status_code == 201, done.text
    device = done.json()["device"]
    assert device["tablet_code"].startswith("TAB-") and device["status"] == "active" and device["model_supported"] is True
    assert anyone.post("/tablet/enrolment", json=body).json()["device"]["id"] == device["id"]  # retry-safe
    vessel = ppg.get(f"/vessels/{VESSEL_A}").json()
    assert vessel["active_device"]["id"] == device["id"] and vessel["open_enrolment_code"] is None
    second = alpha.post(f"/vessels/{VESSEL_A}/enrolment-codes").json()["code"]
    assert anyone.post("/tablet/enrolment/check", json={"code": second, "install_id": uuid4().hex}).json()["result"] == \
        "vessel_has_active_tablet"


def test_enrol_checks_the_key_and_the_code(ppg, anyone):
    code = ppg.post(f"/vessels/{VESSEL_A}/enrolment-codes").json()["code"]
    body = {"code": code, "install_id": uuid4().hex, "public_key": "bm90LWEta2V5", "platform": "android", "model": "X",
            "os_version": "14", "app_version": "1.0.3"}
    problem(anyone.post("/tablet/enrolment", json=body), 400, "validation")
    problem(anyone.post("/tablet/enrolment/check", json={"code": "12345", "install_id": "x"}), 400, "validation")
    issued = ppg.post(f"/vessels/{VESSEL_A}/enrolment-codes").json()
    assert ppg.post(f"/enrolment-codes/{issued['id']}/cancel").status_code == 204
    problem(ppg.post(f"/enrolment-codes/{issued['id']}/cancel"), 409, "code-not-open")
    _, public = new_key()
    problem(anyone.post("/tablet/enrolment", json=body | {"code": issued["code"], "public_key": public}), 409, "code-cancelled")


def test_unlisted_model_is_only_a_warning(ppg, anyone):
    code = ppg.post(f"/vessels/{VESSEL_A}/enrolment-codes").json()["code"]
    _, public = new_key()
    done = anyone.post("/tablet/enrolment", json={"code": code, "install_id": uuid4().hex, "public_key": public,
                                                  "platform": "ios", "model": "iPad mini", "os_version": "18", "app_version": "1.0.3"})
    assert done.status_code == 201 and done.json()["device"]["model_supported"] is False


def test_attempt_limit(anyone):
    install = uuid4().hex
    for _ in range(5):
        assert anyone.post("/tablet/enrolment/check", json={"code": "111111", "install_id": install}).status_code == 200
    limited = problem(anyone.post("/tablet/enrolment/check", json={"code": "111111", "install_id": install}), 429, "too-many-attempts")
    assert limited["status"] == 429
    assert anyone.post("/tablet/enrolment/check", json={"code": "111111", "install_id": "other"}).status_code == 200


def test_inactive_vessel_cannot_issue_a_code(ppg):
    ppg.patch(f"/vessels/{VESSEL_A}", json={"status": "inactive"})
    problem(ppg.post(f"/vessels/{VESSEL_A}/enrolment-codes"), 409, "vessel-inactive")


# Signatures
def test_signature_is_checked(ppg, anyone, client):
    tablet, _ = enrol(ppg, anyone)
    assert tablet.get("/tablet/stock").status_code == 200
    problem(tablet.get("/tablet/stock", sign_path="/api/v1/tablet/transactions"), 401, "unauthorized")
    other, _ = new_key()
    problem(tablet.get("/tablet/stock", key=other), 401, "unauthorized")
    problem(TabletCaller(client, str(uuid4()), tablet.key).get("/tablet/stock"), 401, "unauthorized")
    problem(client.get("/api/v1/tablet/stock"), 401, "unauthorized")
    assert tablet.get("/tablet/transactions?txn_type=receipt").status_code == 200  # the query string is signed too


def test_retired_or_revoked_tablet_cannot_sync(ppg, alpha, anyone):
    tablet, enrolled = enrol(ppg, anyone)
    revoked = alpha.post(f"/devices/{enrolled['device']['id']}/revoke", json={"reason": "Lost overboard"}).json()
    assert revoked["status"] == "revoked" and revoked["revoke_reason"] == "Lost overboard"
    problem(tablet.get("/tablet/stock"), 401, "device-not-active")
    problem(alpha.post(f"/devices/{enrolled['device']['id']}/retire"), 409, "device-not-active")
    problem(ppg.post(f"/devices/{enrolled['device']['id']}/revoke", json={"reason": " "}), 400, "validation")


# Sync
def test_sync_session_and_events(ppg, anyone):
    tablet, enrolled = enrol(ppg, anyone)
    sync_id = str(uuid4())
    start = {"client_sync_id": sync_id, "client_clock_at": "2026-11-10T09:15:00Z", "app_version": "1.0.4"}
    first = tablet.post("/tablet/sync-sessions", start)
    assert first.status_code == 201 and first.json()["device_status"] == "active"
    assert tablet.post("/tablet/sync-sessions", start).status_code == 200
    assert ppg.get(f"/devices?vessel_id={VESSEL_A}").json()["items"][0]["app_version"] == "1.0.4"
    session = first.json()["id"]
    used, unreasoned = item(), adjustment(reason=" ")
    results = upload(tablet, session, used, item(number="17906l"), unreasoned, item(cans=0),
                     {"event_type": "move", "client_event_id": str(uuid4())}, "not an object", item(recorded_at="yesterday"))
    assert [r["outcome"] for r in results] == ["applied", "applied", "quarantined", "quarantined", "quarantined", "quarantined", "quarantined"]
    assert results[0]["posted"] == {"transactions": 1, "unrecognised_scans": 0}
    assert results[1]["posted"] == {"transactions": 0, "unrecognised_scans": 1}
    assert [r["error_code"] for r in results[2:]] == ["reason_required", "invalid_quantity", "invalid_payload", "invalid_payload",
                                                     "invalid_payload"]
    again = upload(tablet, session, used, unreasoned)  # re-sent events change nothing
    assert [r["outcome"] for r in again] == ["duplicate", "duplicate"]
    done = finish(tablet, session, 9)
    assert done["status"] == "succeeded" and done["events_received"] == 9 and done["vessel_last_synced_at"] is not None
    problem(tablet.post(f"/tablet/sync-sessions/{session}/events", {"events": [item()]}), 409, "session-finished")
    assert finish(tablet, session, 9)["status"] == "succeeded"  # completing again returns it unchanged
    stock = tablet.get("/tablet/stock").json()
    assert stock["lines"][0]["cans"] == -2 and stock["lines"][0]["liters"] == -40
    assert ppg.get(f"/devices?vessel_id={VESSEL_A}").json()["items"][0]["first_synced_at"] is not None
    assert len(ppg.get("/unrecognised-scans").json()["items"]) == 1


def test_session_counts_must_match(ppg, anyone):
    tablet, _ = enrol(ppg, anyone)
    session = new_session(tablet)
    upload(tablet, session, item())
    failed = finish(tablet, session, 2)
    assert failed["status"] == "failed" and failed["vessel_last_synced_at"] is None
    problem(tablet.post("/tablet/sync-sessions/" + str(uuid4()) + "/complete", {"events_sent": 0}), 404, "not-found")
    problem(tablet.post(f"/tablet/sync-sessions/{session}/events", {"events": []}), 400, "validation")


def test_baseline_closes_after_the_first_batch(ppg, anyone):
    tablet, _ = enrol(ppg, anyone)
    session = new_session(tablet)
    batch = str(uuid4())
    results = upload(tablet, session, item("baseline", cans=10, client_batch_id=batch), item("baseline", cans=1),
                     item("baseline", number="184520", cans=4, client_batch_id=batch),
                     item("baseline", cans=3, client_batch_id=str(uuid4())))
    assert [r["outcome"] for r in results] == ["applied", "quarantined", "applied", "quarantined"]
    assert results[1]["error_code"] == "invalid_payload" and results[3]["error_code"] == "baseline_closed"
    assert ppg.get(f"/vessels/{VESSEL_A}").json()["baseline_captured_at"] is not None


def test_prepared_tablet_retires_after_its_next_sync(ppg, alpha, anyone):
    tablet, enrolled = enrol(ppg, anyone)
    device = enrolled["device"]["id"]
    assert alpha.post(f"/devices/{device}/request-retirement").json()["status"] == "retiring"
    problem(alpha.post(f"/devices/{device}/request-retirement"), 409, "device-already-retiring")
    code = alpha.post(f"/vessels/{VESSEL_A}/enrolment-codes").json()["code"]
    assert anyone.post("/tablet/enrolment/check", json={"code": code, "install_id": "new"}).json()["result"] == "vessel_tablet_retiring"
    session = new_session(tablet)
    upload(tablet, session, item())
    assert finish(tablet, session, 1)["device_status"] == "retired"
    assert anyone.post("/tablet/enrolment/check", json={"code": code, "install_id": "new"}).json()["result"] == "ok"
    assert [d["status"] for d in ppg.get("/devices?status=retired").json()["items"]] == ["retired"]


# Held events
def test_held_events_list_and_close(ppg, alpha, beta, anyone):
    tablet, _ = enrol(ppg, anyone)
    session = new_session(tablet)
    upload(tablet, session, adjustment(cans=0))
    held = alpha.get("/quarantined-events").json()["items"]
    assert len(held) == 1 and held[0]["summary"] == "Adjustment of +0 cans of article 179061"
    assert held[0]["error_code"] == "invalid_quantity" and held[0]["vessel"]["id"] == VESSEL_A
    assert beta.get("/quarantined-events").json()["items"] == []
    problem(alpha.post(f"/quarantined-events/{held[0]['id']}/close", json={"outcome": "dismissed", "resolution_note": "x"}),
            403, "forbidden")
    closed = ppg.post(f"/quarantined-events/{held[0]['id']}/close", json={"outcome": "dismissed", "resolution_note": "Sent by mistake"})
    assert closed.json()["status"] == "dismissed" and closed.json()["resolved_by"]["full_name"] == "Dana Whitfield"
    problem(ppg.post(f"/quarantined-events/{held[0]['id']}/close", json={"outcome": "resolved", "resolution_note": "Again"}),
            409, "already-closed")
    assert ppg.get("/quarantined-events?status=dismissed").json()["items"][0]["id"] == held[0]["id"]
