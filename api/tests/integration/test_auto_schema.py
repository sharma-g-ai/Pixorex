"""Auto schema selection (change request of 27 Nov 2026) against PostgreSQL: a scan created
without a type; one AI call in the worker picks a published type, or creates one, and fills
its fields. The AI proxy is faked."""

from typing import Any

import pytest

from app.services import ai_proxy
from tests.integration.capture_setup import _body, _create, _key, _put
from tests.integration.conftest import Api
from tests.integration.helpers import TARA
from tests.integration.test_extraction import _run

OCR = ["SER. NO. A12", "SHADE Ivory 20 L"]


def _answer(**kwargs: Any) -> ai_proxy.AutoExtraction:
    base: dict[str, Any] = {
        "matched_type": None,
        "confidence": None,
        "fields": {},
        "new_type_name": None,
        "new_fields": [],
        "detected_label": "A label",
        "tokens_in": 900,
        "tokens_out": 70,
    }
    return ai_proxy.AutoExtraction(**{**base, **kwargs})


@pytest.fixture
def auto(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """The AI's one auto-selection answer, faked; records what it was asked."""
    fake: dict[str, Any] = {"asked": []}

    async def no_photo(config: Any, key: str) -> bytes:
        raise AssertionError("the photos are not read when the OCR text came")

    async def extract_auto(http: Any, config: Any, **kwargs: Any) -> ai_proxy.AutoExtraction:
        fake["asked"].append(kwargs)
        answer: ai_proxy.AutoExtraction = fake["answer"]
        return answer

    async def extract(http: Any, config: Any, **kwargs: Any) -> Any:
        raise AssertionError("a scan without a type takes the one auto call")

    monkeypatch.setattr("app.core.storage.get", no_photo)
    monkeypatch.setattr(ai_proxy, "extract_auto", extract_auto)
    monkeypatch.setattr(ai_proxy, "extract", extract)
    return fake


def _sent_without_type(api: Api, unit: dict[str, str]) -> str:
    body = _body(unit, photo_count=1)
    del body["equipment_type_id"]
    created = _create(api, unit, body)
    assert created.status_code == 201, created.text
    scan = created.json()
    assert (scan["equipment_type_id"], scan["equipment_type_name"], scan["contract_id"]) == (
        None,
        None,
        None,
    )
    sid: str = scan["scan_id"]
    assert _put(api, sid, 1).status_code == 204
    done = api.post(f"/scans/{sid}/upload-complete", TARA, json={"ocr_texts": OCR})
    assert done.status_code == 202, done.text
    return sid


async def test_a_label_of_a_published_type_takes_that_type_and_its_values_in_one_call(
    api: Api,
    owner_sql: Any,
    unit: dict[str, str],
    uploads: dict[str, bytes],
    pool: Any,
    database: dict[str, str],
    auto: dict[str, Any],
) -> None:
    """GIVEN a scan with no type WHEN the AI matches Motor at 0.75 or more THEN the scan and its
    attempt take Motor's contract and its fields are filled from the one call."""
    auto["answer"] = _answer(
        matched_type="Motor",
        confidence=0.8,
        fields={"serial": {"value": "A12", "confidence": 0.95}},
    )
    sid = _sent_without_type(api, unit)
    listed = api.get("/me/scans", TARA)  # a draft with no type yet lists fine
    assert listed.status_code == 200, listed.text

    await _run(pool, owner_sql, database)
    assert len(auto["asked"]) == 1
    asked = auto["asked"][0]
    assert asked["label_texts"] == OCR and asked["photos"] == []
    assert [t["name"] for t in asked["types"]] == ["Motor"]
    assert [f["field_key"] for f in asked["types"][0]["fields"]] == ["serial", "voltage"]

    scan = api.get(f"/scans/{sid}", TARA).json()
    assert scan["processing_status"] == "ready_to_review"
    assert (scan["equipment_type_id"], scan["equipment_type_name"]) == (unit["type"], "Motor")
    assert scan["contract_id"] == unit["c"]
    assert scan["latest_attempt"]["suggested_type_id"] == unit["type"]
    by_key = {f["field_key"]: f for f in scan["fields"]}
    assert (by_key["serial"]["ai_value"], by_key["serial"]["confidence"]) == ("A12", 0.95)
    assert by_key["voltage"]["ai_value"] is None
    attempt = owner_sql(
        "SELECT contract_id::text FROM extraction_attempt WHERE scan_id = %s", (sid,)
    )
    assert attempt == [(unit["c"],)]


async def test_a_new_kind_of_label_becomes_a_published_type_with_its_values(
    api: Api,
    owner_sql: Any,
    unit: dict[str, str],
    uploads: dict[str, bytes],
    pool: Any,
    database: dict[str, str],
    auto: dict[str, Any],
) -> None:
    """GIVEN a label no type fits (here Motor below 0.75) WHEN extracted THEN the AI's new type
    is created and published, audited as the technician, and the scan holds its values."""
    auto["answer"] = _answer(
        matched_type="Motor",
        confidence=0.6,
        new_type_name="Paint can",
        new_fields=[
            {
                "label": "Shade name",
                "data_type": "text",
                "description": "The colour's name.",
                "value": "Ivory",
                "confidence": 0.9,
            },
            {
                "label": "Net volume (L)",
                "data_type": "number",
                "description": "Litres.",
                "value": "20",
                "confidence": 0.7,
            },
        ],
    )
    sid = _sent_without_type(api, unit)
    await _run(pool, owner_sql, database)

    scan = api.get(f"/scans/{sid}", TARA).json()
    assert scan["processing_status"] == "ready_to_review"
    assert scan["equipment_type_name"] == "Paint can"
    assert [(f["label"], f["ai_value"], f["confidence"]) for f in scan["fields"]] == [
        ("Shade name", "Ivory", 0.9),
        ("Net volume (L)", "20", 0.7),
    ]
    made = owner_sql(
        "SELECT status, created_via FROM equipment_type WHERE id = %s",
        (scan["equipment_type_id"],),
    )
    assert made == [("published", "ai_assist")]
    audit = owner_sql(
        "SELECT actor_user_id::text, action FROM audit_log WHERE object_id = %s",
        (scan["equipment_type_id"],),
    )
    assert audit == [(TARA, "equipment_type.created")]

    # The next label of that kind: the AI names "Paint can" again, no clash.
    auto["answer"] = _answer(
        new_type_name="Paint can",
        new_fields=[
            {
                "label": "Shade name",
                "data_type": "text",
                "description": None,
                "value": "Red",
                "confidence": 0.9,
            }
        ],
    )
    second = _sent_without_type(api, unit)
    await _run(pool, owner_sql, database)
    assert api.get(f"/scans/{second}", TARA).json()["equipment_type_name"] == "Paint can 2"


async def test_nothing_read_fails_the_attempt_and_a_retry_asks_again(
    api: Api,
    owner_sql: Any,
    unit: dict[str, str],
    uploads: dict[str, bytes],
    pool: Any,
    database: dict[str, str],
    auto: dict[str, Any],
) -> None:
    """GIVEN the AI can't tell what the label is WHEN extracted THEN the attempt fails, no type
    is made, the scan keeps no type; a retry sends the same text to the one call again."""
    auto["answer"] = _answer()
    sid = _sent_without_type(api, unit)
    await _run(pool, owner_sql, database)
    scan = api.get(f"/scans/{sid}", TARA).json()
    assert (scan["processing_status"], scan["equipment_type_id"]) == ("failed", None)
    assert owner_sql("SELECT count(*) FROM equipment_type WHERE bu_id = %s", (unit["bu"],)) == [
        (1,)
    ]

    assert api.post(f"/scans/{sid}/retry-extraction", TARA, headers=_key()).status_code == 202
    auto["answer"] = _answer(
        matched_type="Motor", confidence=0.9, fields={"serial": {"value": "A12", "confidence": 1}}
    )
    await _run(pool, owner_sql, database)
    assert auto["asked"][1]["label_texts"] == OCR
    assert api.get(f"/scans/{sid}", TARA).json()["equipment_type_name"] == "Motor"


def test_a_scan_without_a_type_cannot_be_sent_for_review(
    api: Api, owner_sql: Any, unit: dict[str, str]
) -> None:
    """The database refuses a scan out of draft with no type (ck_scan_type_set_before_review)."""
    body = _body(unit)
    del body["equipment_type_id"]
    sid = _create(api, unit, body).json()["scan_id"]
    with pytest.raises(Exception, match="ck_scan_type_set_before_review"):
        owner_sql("UPDATE scan SET review_status = 'waiting_for_approval' WHERE id = %s", (sid,))
