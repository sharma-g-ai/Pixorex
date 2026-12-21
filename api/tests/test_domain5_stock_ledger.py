"""contracts/domain-5-stock-ledger.yaml"""

from uuid import uuid4

from .conftest import ARTICLE, CUSTOMER_A, MISC, THINNER, VESSEL_A, VESSEL_B, enrol, new_session
from .helpers import finish, item, problem, upload


def adjust(caller, vessel, article, cans, reason="Locker check", key=None):
    return caller.post(f"/vessels/{vessel}/adjustments", json={"article_id": article, "quantity_cans": cans, "reason": reason},
                       headers={"Idempotency-Key": key or str(uuid4())})


def test_portal_adjustment_rules(ppg, alpha, beta):
    key = str(uuid4())
    first = adjust(alpha, VESSEL_A, ARTICLE, 5, key=key)
    assert first.status_code == 201, first.text
    txn = first.json()
    assert txn["origin"] == "portal" and txn["source"] == "manual_adjustment" and txn["recorded_by"]["full_name"] == "Ingrid Solberg"
    assert txn["volume_liters"] == 100 and txn["device"] is None
    assert adjust(alpha, VESSEL_A, ARTICLE, 5, key=key).json()["id"] == txn["id"]  # a retry posts once
    problem(adjust(alpha, VESSEL_A, ARTICLE, 6, key=key), 409, "idempotency-conflict")
    problem(adjust(alpha, VESSEL_A, ARTICLE, 1, reason="   "), 400, "reason-required")
    problem(adjust(alpha, VESSEL_A, ARTICLE, 0), 400, "validation")
    problem(adjust(alpha, VESSEL_B, ARTICLE, 1), 404, "not-found")
    problem(adjust(alpha, VESSEL_A, str(uuid4()), 1), 404, "not-found")
    future = alpha.post(f"/vessels/{VESSEL_A}/adjustments",
                        json={"article_id": ARTICLE, "quantity_cans": 1, "reason": "x", "recorded_at": "2999-01-01T00:00:00Z"})
    problem(future, 400, "validation")
    assert ppg.get(f"/transactions/{txn['id']}").json()["id"] == txn["id"]
    problem(beta.get(f"/transactions/{txn['id']}"), 404, "not-found")


def test_stock_rollups(ppg, alpha):
    adjust(ppg, VESSEL_A, ARTICLE, 5)
    adjust(ppg, VESSEL_A, THINNER, -2)
    adjust(ppg, VESSEL_A, MISC, 3)
    adjust(ppg, VESSEL_B, ARTICLE, 1)
    by_article = ppg.get("/stock?group_by=article").json()
    assert by_article["totals"] == {"vessels": 2, "cans": 7, "liters": 110}
    rows = {r["article"]["article_number"]: r for r in by_article["rows"]}
    assert rows["179061"]["vessels"] == 2 and rows["179061"]["liters"] == 120 and rows["6001234"]["liters"] is None
    assert alpha.get("/stock?group_by=vessel").json()["rows"][0]["products"] == 3
    problem(alpha.get("/stock?group_by=customer"), 403, "forbidden")
    customers = ppg.get("/stock?group_by=customer").json()["rows"]
    assert [c["customer"]["customer_code"] for c in customers] == ["C-1001", "C-1002"]
    negative = alpha.get("/stock?group_by=vessel_article&negative_only=true").json()["rows"]
    assert [r["article"]["article_number"] for r in negative] == ["184520"] and negative[0]["cans"] == -2
    csv = ppg.get(f"/stock?group_by=article&customer_id={CUSTOMER_A}", headers={"Accept": "text/csv"}).text.splitlines()
    assert csv[0] == "article_number,product_name,shade,component_type,unit_volume_liters,vessels,cans,liters"
    assert "6001234,SCRAPER,,,,1,3," in csv
    vessel = alpha.get(f"/vessels/{VESSEL_A}/stock").json()
    assert vessel["totals"] == {"cans": 6, "liters": 90} and len(vessel["lines"]) == 3
    assert len(alpha.get(f"/vessels/{VESSEL_A}/stock?component_type=base").json()["lines"]) == 1


def test_consumption_rollup(ppg, alpha, anyone):
    tablet, _ = enrol(ppg, anyone)
    session = new_session(tablet)
    upload(tablet, session, item(cans=2), item(cans=1), item(number="184520", cans=4))
    finish(tablet, session, 3)
    rollup = alpha.get("/consumption?group_by=article&from=2026-11-01&to=2026-11-30").json()
    assert rollup["totals"] == {"scans": 3, "cans": 7, "liters": 80} and rollup["oldest_synced_at"] is not None
    assert [r["article"]["article_number"] for r in rollup["rows"]] == ["179061", "184520"]  # most liters first
    assert rollup["rows"][0] | {"article": None} == {"article": None, "scans": 2, "cans": 3, "liters": 60}
    by_vessel = alpha.get("/consumption?group_by=vessel&from=2026-11-01&to=2026-11-30").json()["rows"]
    assert by_vessel[0]["last_synced_at"] is not None
    assert alpha.get("/consumption?group_by=article&from=2026-10-01&to=2026-10-31").json()["rows"] == []
    problem(alpha.get("/consumption?group_by=article&from=2026-11-30&to=2026-11-01"), 400, "validation")
    problem(alpha.get("/consumption?group_by=customer&from=2026-11-01&to=2026-11-30"), 403, "forbidden")
    detail = alpha.get("/transactions?txn_type=consumption", headers={"Accept": "text/csv"}).text.splitlines()
    assert len(detail) == 4 and detail[0].startswith("recorded_at,txn_type")
    tablet_rows = tablet.get("/tablet/transactions?txn_type=consumption").json()["items"]
    assert len(tablet_rows) == 3 and tablet_rows[0]["device"]["id"] == tablet.device_id


def test_match_unrecognised_scan(ppg, alpha, anyone):
    tablet, _ = enrol(ppg, anyone)
    session = new_session(tablet)
    upload(tablet, session, item(number="17906l", cans=2))
    scan = alpha.get("/unrecognised-scans").json()["items"][0]
    assert scan["raw_article_number"] == "17906l" and scan["scan_kind"] == "consumption" and scan["status"] == "open"
    problem(alpha.post(f"/unrecognised-scans/{scan['id']}/match", json={"article_id": ARTICLE}), 403, "forbidden")
    posted = ppg.post(f"/unrecognised-scans/{scan['id']}/match", json={"article_id": ARTICLE}).json()
    assert posted["source"] == "review_match" and posted["quantity_cans"] == -2 and posted["unrecognised_scan_id"] == scan["id"]
    problem(ppg.post(f"/unrecognised-scans/{scan['id']}/match", json={"article_id": ARTICLE}), 409, "already-matched")
    matched = alpha.get("/unrecognised-scans?status=matched").json()["items"][0]
    assert matched["matched_article"]["id"] == ARTICLE and matched["matched_by"]["full_name"] == "Dana Whitfield"
    problem(ppg.post(f"/unrecognised-scans/{uuid4()}/match", json={"article_id": ARTICLE}), 404, "not-found")
