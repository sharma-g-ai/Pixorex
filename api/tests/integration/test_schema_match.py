"""Auto schema selection (contract 2.28) and OCR text through upload-complete (2.23) to the
worker, against PostgreSQL. OpenAI is faked."""

import json
from collections.abc import Iterator
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from app.services import ai_proxy
from app.services.ai_proxy import AiConfig
from tests.integration.capture_setup import _body, _create, _key, _problem, _put
from tests.integration.conftest import Api
from tests.integration.helpers import BO, TARA
from tests.integration.test_extraction import _run

PAINT = {
    "matched_schema": None,
    "match_confidence": None,
    "detected_label": "Paint can label",
    "new_schema_name": "Paint can",
    "new_fields": [
        {"label": "Shade name", "data_type": "text", "description": "The colour's name."},
        {"label": "Net volume (L)", "data_type": "number", "description": "Volume in litres."},
    ],
}


@pytest.fixture
def openai(api: Api) -> Iterator[dict[str, Any]]:
    """The AI proxy's OpenAI, faked: answers with fake["answer"], records each request."""
    fake: dict[str, Any] = {"answer": PAINT, "sent": []}

    def answer(request: httpx.Request) -> httpx.Response:
        fake["sent"].append(json.loads(request.content))
        content = json.dumps(fake["answer"])
        return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})

    app: Any = api.client.app
    real_http = app.state.http
    app.state.ai = AiConfig(
        url="https://openai.test/v1", api_key=SecretStr("k"), model="gpt-test", timeout_s=5
    )
    app.state.http = httpx.AsyncClient(transport=httpx.MockTransport(answer))
    try:
        yield fake
    finally:
        app.state.http = real_http
        app.state.ai = None


def _match(api: Api, unit: dict[str, str], texts: list[str], user: str = TARA) -> Any:
    return api.post(f"/business-units/{unit['bu']}/schema-matches", user, json={"ocr_texts": texts})


def _types(owner_sql: Any, bu: str) -> list[tuple[str, str, str]]:
    return owner_sql(
        "SELECT name, status, created_via FROM equipment_type WHERE bu_id = %s ORDER BY name",
        (bu,),
    )


def test_a_label_that_fits_a_published_type_gets_that_type(
    api: Api, owner_sql: Any, unit: dict[str, str], openai: dict[str, Any]
) -> None:
    """GIVEN the unit's Motor type WHEN the AI matches it at 0.75 or more THEN the scan's type
    is Motor and no type is created; the AI got the text and Motor's fields, no photo."""
    openai["answer"] = {"matched_schema": "Motor", "match_confidence": 0.8, "detected_label": "x"}
    answer = _match(api, unit, ["SERIAL A12", "460V"])
    assert answer.status_code == 200, answer.text
    assert answer.json() == {
        "equipment_type_id": unit["type"],
        "equipment_type_name": "Motor",
        "outcome": "matched",
        "match_confidence": 0.8,
        "detected_label": "x",
    }
    user = openai["sent"][0]["messages"][1]["content"]
    assert isinstance(user, str) and "SERIAL A12" in user and '"label": "Serial"' in user
    assert _types(owner_sql, unit["bu"]) == [("Motor", "published", "blank")]


def test_a_new_kind_of_label_becomes_a_published_type_the_scan_can_use(
    api: Api, owner_sql: Any, unit: dict[str, str], openai: dict[str, Any]
) -> None:
    """GIVEN a label no type fits (or fits below 0.75) WHEN matched THEN a new type is created
    and published with the AI's fields, audited, and a scan can be created with it at once."""
    openai["answer"] = {**PAINT, "matched_schema": "Motor", "match_confidence": 0.6}
    answer = _match(api, unit, ["SHADE Ivory 20 L MRP 4500"])
    assert answer.status_code == 200, answer.text
    made = answer.json()
    assert (made["equipment_type_name"], made["outcome"]) == ("Paint can", "created")
    assert _types(owner_sql, unit["bu"]) == [
        ("Motor", "published", "blank"),
        ("Paint can", "published", "ai_assist"),
    ]
    fields = owner_sql(
        "SELECT fd.label, fd.data_type, fd.origin FROM field_definition fd"
        " JOIN equipment_type_version v ON v.id = fd.type_version_id"
        " WHERE v.equipment_type_id = %s ORDER BY fd.sort_order",
        (made["equipment_type_id"],),
    )
    assert fields == [
        ("Shade name", "text", "ai_suggested"),
        ("Net volume (L)", "number", "ai_suggested"),
    ]
    audit = owner_sql(
        "SELECT actor_user_id::text, action FROM audit_log WHERE object_id = %s",
        (made["equipment_type_id"],),
    )
    assert audit == [(TARA, "equipment_type.created")]
    scan = _create(api, unit, _body(unit, equipment_type_id=made["equipment_type_id"]))
    assert scan.status_code == 201, scan.text

    again = _match(api, unit, ["SHADE Ivory"])  # the AI names "Paint can" again: no clash
    assert again.json()["equipment_type_name"] == "Paint can 2"


def test_schema_match_refusals(api: Api, unit: dict[str, str], openai: dict[str, Any]) -> None:
    _problem(_match(api, unit, ["SERIAL A12"], user=BO), 403, "forbidden")  # not a technician
    _problem(_match(api, unit, ["  ", "\n"]), 422, "label-not-read")  # nothing read
    _problem(_match(api, unit, ["a"] * 5), 400, "validation")  # more than 4 photos
    assert openai["sent"] == []  # refused requests never reach the provider
    openai["answer"] = {"matched_schema": None, "new_schema_name": None, "new_fields": []}
    _problem(_match(api, unit, ["????"]), 422, "label-not-read")  # the AI couldn't tell


def test_without_ai_configured_schema_match_is_unavailable(api: Api, unit: dict[str, str]) -> None:
    _problem(_match(api, unit, ["SERIAL A12"]), 503, "ai-unavailable")


async def test_ocr_text_from_upload_complete_is_what_the_worker_extracts_from(
    api: Api,
    owner_sql: Any,
    unit: dict[str, str],
    uploads: dict[str, bytes],
    pool: Any,
    database: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """GIVEN upload-complete with OCR text WHEN the worker extracts THEN the AI gets the text
    and no photo is read; a retry sends the same text again."""
    asked: list[dict[str, Any]] = []

    async def no_photo(config: Any, key: str) -> bytes:
        raise AssertionError("the photos are not read when the OCR text came")

    async def extract(http: Any, config: Any, **kwargs: Any) -> ai_proxy.Extraction:
        asked.append(kwargs)
        return ai_proxy.Extraction(
            fields={},
            detected_label=None,
            suggested_type=None,
            type_confidence=None,
            tokens_in=1,
            tokens_out=1,
        )  # nothing read: the attempt fails, so Retry is allowed

    monkeypatch.setattr("app.core.storage.get", no_photo)
    monkeypatch.setattr(ai_proxy, "extract", extract)
    scan = _create(api, unit, _body(unit, photo_count=1)).json()
    sid = scan["scan_id"]
    assert _put(api, sid, 1).status_code == 204
    done = api.post(
        f"/scans/{sid}/upload-complete", TARA, json={"ocr_texts": ["SER. NO. A12", "460 V"]}
    )
    assert done.status_code == 202, done.text
    await _run(pool, owner_sql, database)
    assert asked[0]["label_texts"] == ["SER. NO. A12", "460 V"]
    assert asked[0]["photos"] == []
    assert api.get(f"/scans/{sid}", TARA).json()["processing_status"] == "failed"

    assert api.post(f"/scans/{sid}/retry-extraction", TARA, headers=_key()).status_code == 202
    await _run(pool, owner_sql, database)
    assert asked[1]["label_texts"] == ["SER. NO. A12", "460 V"]
