"""Auto schema selection (experiment build) against PostgreSQL: createScanAutoType, the
worker's select-then-extract path, and getScanTypeSelection. The local model is faked."""

import json
import uuid
from typing import Any

import pytest

from app.core import storage
from app.services import ai_proxy
from tests.integration.capture_setup import JPEG, TENANT_A, _body, _create, _id, _problem, _put
from tests.integration.conftest import Api
from tests.integration.helpers import ERIN, TARA
from tests.integration.test_extraction import _run


def _publish_type(
    owner_sql: Any, bu: str, name: str, fields: list[tuple[str, str, str, str]]
) -> str:
    """A published type with fields (key, label, data_type, description) and its contract."""
    type_id, version, contract = _id(), _id(), _id()
    process = owner_sql("SELECT id FROM business_process WHERE bu_id = %s", (bu,))[0][0]
    owner_sql(
        "INSERT INTO equipment_type (id, tenant_id, bu_id, process_id, name, created_via)"
        " VALUES (%s, %s, %s, %s, %s, 'blank')",
        (type_id, TENANT_A, bu, process, name),
    )
    owner_sql(
        "INSERT INTO equipment_type_version (id, tenant_id, equipment_type_id) VALUES (%s, %s, %s)",
        (version, TENANT_A, type_id),
    )
    for n, (key, label, kind, description) in enumerate(fields, start=1):
        owner_sql(
            "INSERT INTO field_definition (tenant_id, type_version_id, field_key, label, data_type,"
            " is_required, sort_order, description) VALUES (%s, %s, %s, %s, %s, true, %s, %s)",
            (TENANT_A, version, key, label, kind, n, description),
        )
    owner_sql(
        "UPDATE equipment_type_version SET published_by = %s, published_at = now() WHERE id = %s",
        (ERIN, version),
    )
    owner_sql("UPDATE equipment_type SET status = 'published' WHERE id = %s", (type_id,))
    prompt = owner_sql("SELECT id FROM prompt_version ORDER BY created_at DESC LIMIT 1")[0][0]
    owner_sql(
        "INSERT INTO extraction_contract (id, tenant_id, type_version_id, prompt_version_id)"
        " VALUES (%s, %s, %s, %s)",
        (contract, TENANT_A, version, prompt),
    )
    return type_id


@pytest.fixture
def auto_unit(unit: dict[str, str], owner_sql: Any) -> dict[str, str]:
    """The capture unit (it has "Motor") plus "Other equipment" and "Centrifugal Pump"."""
    other = _publish_type(
        owner_sql,
        unit["bu"],
        "Other equipment",
        [
            ("manufacturer", "Manufacturer", "text", "The maker's name."),
            ("equipment_description", "Equipment description", "text", "What the item is."),
        ],
    )
    pump = _publish_type(
        owner_sql,
        unit["bu"],
        "Centrifugal Pump",
        [
            ("flow", "Flow (m3/h)", "number", "The rated flow, after a caption such as Q or FLOW."),
            ("head", "Head (m)", "number", "The rated head, after a caption such as H or HEAD."),
        ],
    )
    return {**unit, "other": other, "pump": pump}


@pytest.fixture
def model(
    monkeypatch: pytest.MonkeyPatch, uploads: dict[str, bytes], owner_sql: Any
) -> dict[str, Any]:
    """The local model and OCR, faked. Records the calls; storage reads come from `uploads`
    (selection records) or are the test photo."""
    seen: dict[str, Any] = {
        "ocr": ["CENTRIFUGAL PUMP", "Q 40 M3/H", "H 32 M", "S/N 991"],
        "classify": {
            "title": "CENTRIFUGAL PUMP",
            "captions_seen": ["Q", "H"],
            "type_id": "T01",
            "confidence": 0.95,
        },
        "calls": [],
    }

    async def get(config: Any, key: str) -> bytes:
        if key.endswith(".json"):
            return uploads[key]  # KeyError: no record, as from MinIO
        return JPEG

    async def read_text(http: Any, config: Any, *, photos: list[bytes]) -> list[dict[str, Any]]:
        seen["calls"].append("ocr")
        return [{"lines": seen["ocr"], "scores": [0.95] * len(seen["ocr"])}]

    async def classify(http: Any, config: Any, *, prompt: str, photos: Any) -> str:
        seen["calls"].append("classify")
        seen["prompt"] = prompt
        return json.dumps(seen["classify"])

    async def extract(http: Any, config: Any, **kwargs: Any) -> ai_proxy.Extraction:
        seen["calls"].append(f"extract:{kwargs['type_name']}")
        fields = {f["field_key"]: {"value": "40", "confidence": 0.9} for f in kwargs["fields"]}
        return ai_proxy.Extraction(fields, "nameplate", None, None, 100, 20)

    # Extractions other test files queued and never ran would reach these fakes too.
    owner_sql(
        "UPDATE outbox_event SET status = 'done'"
        " WHERE status = 'pending' AND event_type = 'extraction.run'"
    )
    monkeypatch.setattr(storage, "get", get)
    monkeypatch.setattr(ai_proxy, "read_text", read_text)
    monkeypatch.setattr(ai_proxy, "classify", classify)
    monkeypatch.setattr(ai_proxy, "extract", extract)
    return seen


def _auto_body(unit: dict[str, str]) -> dict[str, Any]:
    body = _body(unit)
    del body["equipment_type_id"]
    return body


def _auto_scan(api: Api, unit: dict[str, str]) -> dict[str, Any]:
    body = _auto_body(unit)
    made = api.post(
        f"/business-units/{unit['bu']}/scans/auto-type",
        TARA,
        headers={"Idempotency-Key": body["client_capture_id"]},
        json=body,
    )
    assert made.status_code == 201, made.text
    scan = made.json()
    assert _put(api, scan["scan_id"], 1).status_code == 204
    assert api.post(f"/scans/{scan['scan_id']}/upload-complete", TARA).status_code == 202
    return scan


def test_without_an_other_equipment_type_the_scan_is_refused(
    api: Api, unit: dict[str, str]
) -> None:
    body = _auto_body(unit)
    made = api.post(
        f"/business-units/{unit['bu']}/scans/auto-type",
        TARA,
        headers={"Idempotency-Key": body["client_capture_id"]},
        json=body,
    )
    _problem(made, 409, "type-not-published")


def test_a_scan_without_a_type_starts_as_other_equipment(
    api: Api, auto_unit: dict[str, str], uploads: dict[str, bytes]
) -> None:
    # Created only (no upload confirmed): no extraction is left queued for the next test.
    body = _auto_body(auto_unit)
    made = api.post(
        f"/business-units/{auto_unit['bu']}/scans/auto-type",
        TARA,
        headers={"Idempotency-Key": body["client_capture_id"]},
        json=body,
    )
    assert made.status_code == 201, made.text
    scan = made.json()
    assert (scan["equipment_type_id"], scan["equipment_type_name"]) == (
        auto_unit["other"],
        "Other equipment",
    )


async def test_a_clear_plate_is_picked_automatically_and_extracted_as_that_type(
    api: Api,
    owner_sql: Any,
    auto_unit: dict[str, str],
    model: dict[str, Any],
    pool: Any,
    database: dict[str, str],
) -> None:
    """GIVEN a plate the model and the OCR both read as a pump WHEN the worker runs THEN the scan
    becomes a Centrifugal Pump, read with the pump's fields in the same attempt."""
    sid = _auto_scan(api, auto_unit)["scan_id"]
    await _run(pool, owner_sql, database)
    assert model["calls"] == ["ocr", "classify", "extract:Centrifugal Pump"]
    assert "Other equipment" not in model["prompt"]  # the catch-all is never an answer
    scan = api.get(f"/scans/{sid}", TARA).json()
    assert (scan["equipment_type_name"], scan["processing_status"]) == (
        "Centrifugal Pump",
        "ready_to_review",
    )
    assert scan["latest_attempt"]["suggested_type_id"] == auto_unit["pump"]
    assert {f["field_key"] for f in scan["fields"]} == {"flow", "head"}
    used = owner_sql(
        "SELECT et.name FROM extraction_attempt a"
        " JOIN extraction_contract c ON c.id = a.contract_id"
        " JOIN equipment_type_version v ON v.id = c.type_version_id"
        " JOIN equipment_type et ON et.id = v.equipment_type_id WHERE a.scan_id = %s",
        (sid,),
    )
    assert used == [("Centrifugal Pump",)]
    sel = api.get(f"/scans/{sid}/type-selection", TARA)
    assert sel.status_code == 200, sel.text
    assert (sel.json()["action"], sel.json()["chosen_type_id"]) == ("auto", auto_unit["pump"])


async def test_equipment_no_type_covers_stays_other_equipment_and_offers_types(
    api: Api,
    owner_sql: Any,
    auto_unit: dict[str, str],
    model: dict[str, Any],
    pool: Any,
    database: dict[str, str],
) -> None:
    model["ocr"] = ["HALDEN", "GENERATOR", "936 KVA", "COS PHI 0.8", "417 V", "1500 RPM"]
    model["classify"] = {
        "title": "HALDEN GENERATOR",
        "captions_seen": ["KVA"],
        "type_id": "none",
        "confidence": 0.1,
    }
    sid = _auto_scan(api, auto_unit)["scan_id"]
    await _run(pool, owner_sql, database)
    assert model["calls"][-1] == "extract:Other equipment"
    scan = api.get(f"/scans/{sid}", TARA).json()
    assert scan["equipment_type_name"] == "Other equipment"
    assert scan["latest_attempt"]["suggested_type_id"] is None  # no type-mismatch screen
    sel = api.get(f"/scans/{sid}/type-selection", TARA).json()
    assert sel["action"] == "not_listed"
    assert sel["probabilities"][0]["type_id"] is None
    assert {o["name"] for o in sel["options"]} == {"Centrifugal Pump", "Motor"}


async def test_an_unreadable_photo_asks_for_a_retake_before_any_model_call(
    api: Api,
    owner_sql: Any,
    auto_unit: dict[str, str],
    model: dict[str, Any],
    pool: Any,
    database: dict[str, str],
) -> None:
    model["ocr"] = ["AB"]
    sid = _auto_scan(api, auto_unit)["scan_id"]
    await _run(pool, owner_sql, database)
    assert model["calls"] == ["ocr"]
    scan = api.get(f"/scans/{sid}", TARA).json()
    assert (scan["processing_status"], scan["latest_attempt"]["status"]) == (
        "retake_required",
        "failed",
    )
    assert api.get(f"/scans/{sid}/type-selection", TARA).json()["action"] == "retake"


async def test_the_technicians_choice_is_extracted_without_a_new_selection(
    api: Api,
    owner_sql: Any,
    auto_unit: dict[str, str],
    model: dict[str, Any],
    pool: Any,
    database: dict[str, str],
) -> None:
    """GIVEN a scan left on Other equipment WHEN the technician re-extracts it as Motor THEN the
    worker reads it as Motor directly (the old path), and the selection stays as history."""
    model["ocr"] = ["HALDEN", "GENERATOR", "936 KVA", "417 V"]
    model["classify"] = {"type_id": "none", "confidence": 0.1}
    sid = _auto_scan(api, auto_unit)["scan_id"]
    await _run(pool, owner_sql, database)
    model["calls"].clear()
    again = api.post(
        f"/scans/{sid}/re-extract",
        TARA,
        headers={"Idempotency-Key": str(uuid.uuid4())},
        json={"equipment_type_id": auto_unit["type"]},
    )
    assert again.status_code in (200, 202), again.text
    await _run(pool, owner_sql, database)
    assert model["calls"] == ["extract:Motor"]
    assert api.get(f"/scans/{sid}", TARA).json()["equipment_type_name"] == "Motor"
    assert api.get(f"/scans/{sid}/type-selection", TARA).json()["attempt_no"] == 1


def test_a_scan_with_a_chosen_type_has_no_selection(
    api: Api, auto_unit: dict[str, str], uploads: dict[str, bytes], model: dict[str, Any]
) -> None:
    sid = _create(api, auto_unit, _body(auto_unit)).json()["scan_id"]
    _problem(api.get(f"/scans/{sid}/type-selection", TARA), 404, "not-found")


async def test_a_plate_that_fits_two_types_is_asked_and_read_only_after_the_choice(
    api: Api,
    owner_sql: Any,
    auto_unit: dict[str, str],
    model: dict[str, Any],
    pool: Any,
    database: dict[str, str],
) -> None:
    """GIVEN the model says Motor but the plate prints a pump's captions WHEN the worker runs
    THEN the technician is asked and nothing is extracted yet (speed-up: one read, after the
    choice); WHEN they choose the pump THEN it is read once, as the pump."""
    model["ocr"] = ["ACME INDUSTRIES", "Q 40 M3/H", "H 32 M", "S/N 77812"]
    model["classify"] = {"type_id": "T02", "confidence": 0.6}  # T02 = Motor (types by name)
    sid = _auto_scan(api, auto_unit)["scan_id"]
    await _run(pool, owner_sql, database)
    assert model["calls"] == ["ocr", "classify"]  # no extraction on "ask"
    scan = api.get(f"/scans/{sid}", TARA).json()
    assert (scan["processing_status"], scan["equipment_type_name"]) == (
        "ready_to_review",
        "Other equipment",
    )
    assert scan["latest_attempt"]["status"] == "succeeded"
    assert all(f["ai_value"] is None for f in scan["fields"])  # nothing read yet
    sel = api.get(f"/scans/{sid}/type-selection", TARA).json()
    assert sel["action"] == "ask"
    assert {o["name"] for o in sel["options"]} >= {"Centrifugal Pump", "Motor"}
    model["calls"].clear()
    again = api.post(
        f"/scans/{sid}/re-extract",
        TARA,
        headers={"Idempotency-Key": str(uuid.uuid4())},
        json={"equipment_type_id": auto_unit["pump"]},
    )
    assert again.status_code in (200, 202), again.text
    await _run(pool, owner_sql, database)
    assert model["calls"] == ["extract:Centrifugal Pump"]
    scan = api.get(f"/scans/{sid}", TARA).json()
    assert scan["equipment_type_name"] == "Centrifugal Pump"
    assert {f["field_key"] for f in scan["fields"]} == {"flow", "head"}


# GAPS FIX (1 Dec 2026): audit of the automatic type change; the choice after "ask" reuses the
# asked attempt (chooseScanType).


def _audit(owner_sql: Any, sid: str) -> list[tuple[Any, ...]]:
    return owner_sql(
        "SELECT action, actor_type, category, summary FROM audit_log"
        " WHERE object_id = %s ORDER BY occurred_at",
        (sid,),
    )


def _choose(api: Api, sid: str, type_id: str) -> Any:
    return api.post(
        f"/scans/{sid}/type-selection/choice",
        TARA,
        headers={"Idempotency-Key": str(uuid.uuid4())},
        json={"equipment_type_id": type_id},
    )


async def test_an_automatic_type_change_is_audited_as_a_system_action(
    api: Api,
    owner_sql: Any,
    auto_unit: dict[str, str],
    model: dict[str, Any],
    pool: Any,
    database: dict[str, str],
) -> None:
    """GIVEN a clear pump plate WHEN the worker picks the pump automatically THEN an audit row
    (review, scan.type_selected, system) records the change with its probability."""
    sid = _auto_scan(api, auto_unit)["scan_id"]
    await _run(pool, owner_sql, database)
    rows = [r for r in _audit(owner_sql, sid) if r[0] == "scan.type_selected"]
    assert len(rows) == 1
    _action, actor, category, summary = rows[0]
    assert (actor, category) == ("system", "review")
    assert "set to Centrifugal Pump from the photos (probability 0." in summary


async def _asked(
    api: Api, owner_sql: Any, unit: dict[str, str], model: dict[str, Any], pool: Any, db: Any
) -> str:
    model["ocr"] = ["ACME INDUSTRIES", "Q 40 M3/H", "H 32 M", "S/N 77812"]
    model["classify"] = {"type_id": "T02", "confidence": 0.6}  # T02 = Motor: a conflict
    sid: str = _auto_scan(api, unit)["scan_id"]
    await _run(pool, owner_sql, db)
    assert api.get(f"/scans/{sid}/type-selection", TARA).json()["action"] == "ask"
    model["calls"].clear()
    return sid


async def test_the_choice_after_an_ask_reuses_the_attempt_and_is_audited(
    api: Api,
    owner_sql: Any,
    auto_unit: dict[str, str],
    model: dict[str, Any],
    pool: Any,
    database: dict[str, str],
) -> None:
    """GIVEN an asked scan WHEN the technician chooses the pump THEN the same attempt (1) runs
    again with the pump's contract, no attempt is used up, nothing is selected again, and the
    choice is audited as theirs."""
    sid = await _asked(api, owner_sql, auto_unit, model, pool, database)
    chosen = _choose(api, sid, auto_unit["pump"])
    assert chosen.status_code == 202, chosen.text
    assert (chosen.json()["attempt_no"], chosen.json()["status"]) == (1, "queued")
    await _run(pool, owner_sql, database)
    assert model["calls"] == ["extract:Centrifugal Pump"]  # no second selection
    scan = api.get(f"/scans/{sid}", TARA).json()
    assert (scan["equipment_type_name"], scan["processing_status"]) == (
        "Centrifugal Pump",
        "ready_to_review",
    )
    assert scan["latest_attempt"]["attempt_no"] == 1
    assert {f["field_key"]: f["ai_value"] for f in scan["fields"]} == {"flow": "40", "head": "40"}
    attempts = owner_sql("SELECT count(*) FROM extraction_attempt WHERE scan_id = %s", (sid,))
    assert attempts == [(1,)]
    rows = [r for r in _audit(owner_sql, sid) if r[0] == "scan.type_chosen"]
    assert len(rows) == 1
    assert rows[0][1:3] == ("user", "review")
    assert rows[0][3].startswith("Chose Centrifugal Pump as the equipment type of ")


async def test_keeping_other_equipment_after_an_ask_reads_it_without_selecting_again(
    api: Api,
    owner_sql: Any,
    auto_unit: dict[str, str],
    model: dict[str, Any],
    pool: Any,
    database: dict[str, str],
) -> None:
    sid = await _asked(api, owner_sql, auto_unit, model, pool, database)
    assert _choose(api, sid, auto_unit["other"]).status_code == 202
    await _run(pool, owner_sql, database)
    assert model["calls"] == ["extract:Other equipment"]
    scan = api.get(f"/scans/{sid}", TARA).json()
    assert (scan["equipment_type_name"], scan["latest_attempt"]["attempt_no"]) == (
        "Other equipment",
        1,
    )


async def test_a_type_can_only_be_chosen_once_and_only_after_an_ask(
    api: Api,
    owner_sql: Any,
    auto_unit: dict[str, str],
    model: dict[str, Any],
    pool: Any,
    database: dict[str, str],
) -> None:
    """GIVEN a scan picked automatically THEN chooseScanType is refused (its fields are read:
    re-extract is the way); GIVEN an asked scan already chosen and read THEN a second choice is
    refused too."""
    auto = _auto_scan(api, auto_unit)["scan_id"]
    await _run(pool, owner_sql, database)
    _problem(_choose(api, auto, auto_unit["pump"]), 409, "invalid-state")
    sid = await _asked(api, owner_sql, auto_unit, model, pool, database)
    assert _choose(api, sid, auto_unit["pump"]).status_code == 202
    _problem(_choose(api, sid, auto_unit["pump"]), 409, "invalid-state")  # still extracting
    await _run(pool, owner_sql, database)
    _problem(_choose(api, sid, auto_unit["pump"]), 409, "invalid-state")  # read: not asked now
