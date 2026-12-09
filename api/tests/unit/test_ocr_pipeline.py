"""Offline capture pilot, pure parts: sealed text, the text-only payload, the stub, answer
parsing, citation validation and backoff. No database."""

import json
import uuid
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import SecretStr, ValidationError

from app.services import ai_text_proxy, gs1, ocr_sidecar
from app.workers import ocr_pipeline
from app.workers.settings import WorkerSettings

SHA = "a" * 64
CONTRACT = str(uuid.uuid4())


def _sealed(**photo: Any) -> dict[str, Any]:
    base = {
        "photo_no": 1,
        "jpeg_sha256": SHA,
        "blocks": [
            {
                "id": "p1b1",
                "lines": [
                    {"id": "p1l1", "text": "Serial: SN-4471", "box": [0.1, 0.1, 0.5, 0.15]},
                    {"id": "p1l2", "text": "Batch No.", "box": [0.1, 0.2, 0.3, 0.25]},
                    {"id": "p1l3", "text": "SF6610", "box": [0.1, 0.26, 0.3, 0.3]},
                ],
            }
        ],
        "barcodes": [{"id": "p1c1", "symbology": "ean13", "raw": "8901860810018"}],
    }
    base.update(photo)
    return {"format_version": 1, "contract_id": CONTRACT, "photos": [base]}


def _fields() -> list[dict[str, Any]]:
    def f(key: str, label: str, sources: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        return {
            "id": uuid.uuid4(),
            "field_key": key,
            "label": label,
            "data_type": "text",
            "options": None,
            "is_required": key == "serial",
            "description": None,
            "flag_below": 0.85,
            "barcode_sources": sources or [],
        }

    return [
        f("serial", "Serial"),
        f("batch_number", "Batch No"),
        f("upc_barcode", "UPC", [{"ai": "01", "symbologies": ["ean13", "upca"]}]),
    ]


def _settings(**extra: Any) -> WorkerSettings:
    return WorkerSettings(  # type: ignore[call-arg]
        worker_database_url="postgresql://pixorex_worker:x@localhost/pixorex", **extra
    )


# ---- sealed text ---------------------------------------------------------------------------


def test_sealed_text_parses_and_counts() -> None:
    sealed = ocr_sidecar.SealedText.model_validate(_sealed())
    assert len(sealed.photos[0].lines()) == 3
    assert not ocr_sidecar.is_blank(sealed)


def test_sealed_text_refuses_duplicate_ids_and_gaps() -> None:
    bad = _sealed()
    bad["photos"][0]["barcodes"][0]["id"] = "p1l1"  # same id as a line
    with pytest.raises(ValidationError):
        ocr_sidecar.SealedText.model_validate(bad)
    gap = _sealed(photo_no=2)
    with pytest.raises(ValidationError):
        ocr_sidecar.SealedText.model_validate(gap)


def test_unreadable_needs_its_reason_and_only_with_it() -> None:
    # GIVEN a scan kept as unreadable on the phone (proposal 0.3, step 4)
    kept = {**_sealed(blocks=[], barcodes=[]), "unreadable": True}
    with pytest.raises(ValidationError):
        ocr_sidecar.SealedText.model_validate(kept)  # no reason
    ok = ocr_sidecar.SealedText.model_validate({**kept, "unreadable_reason": "label_damaged"})
    assert ok.unreadable and ocr_sidecar.is_blank(ok)
    with pytest.raises(ValidationError):  # a reason without the flag
        ocr_sidecar.SealedText.model_validate({**_sealed(), "unreadable_reason": "other"})


def test_sealed_text_limits_are_settings() -> None:
    sealed = ocr_sidecar.SealedText.model_validate(_sealed())
    tight = ocr_sidecar.OcrLimits(sidecar_max_lines=2, sidecar_max_scan_bytes=10)
    problems = ocr_sidecar.limit_problems(sealed, raw_size=500, cap=tight)
    assert any("lines" in p for p in problems)
    assert any("bytes" in p for p in problems)


# ---- payload and stub --------------------------------------------------------------------


def _payload(fmt: str = "layout") -> tuple[dict[str, Any], dict[str, gs1.Parsed], set[str]]:
    photos = [{"photo_no": 1, "sidecar": _sealed()["photos"][0]}]
    parsed = ocr_pipeline.barcode_evidence(photos)
    payload = ai_text_proxy.build_payload(
        type_name="Paint can",
        type_names=["Paint can"],
        fields=_fields(),
        photos=[{"photo_no": 1, **photos[0]["sidecar"]}],
        barcodes=ocr_pipeline.barcodes_for_prompt(photos, parsed),
        text_format=fmt,
        include_barcodes=True,
    )
    return payload, parsed, ocr_pipeline.line_ids(photos)


def test_payload_carries_text_and_barcodes_never_images() -> None:
    payload, _, _ = _payload()
    text = json.dumps(payload)
    assert "SN-4471" in text and "8901860810018" in text
    assert "image_url" not in text and "base64" not in text


def test_flat_format_drops_layout() -> None:
    payload, _, _ = _payload("flat")
    assert "box" not in json.dumps(payload["photos"])


async def test_stub_reads_fields_and_logs_the_request(tmp_path: Path) -> None:
    payload, _, _ = _payload()
    log = tmp_path / "requests.jsonl"
    config = ai_text_proxy.TextAiConfig(provider="stub", model="stub-v1", timeout_s=5, stub_log=log)
    result = await ai_text_proxy.extract_text(None, config, payload, instructions=None)  # type: ignore[arg-type]
    assert result.legible_text
    assert result.fields["serial"]["value"] == "SN-4471"
    assert result.fields["batch_number"] == {
        "value": "SF6610",
        "confidence": 0.9,
        "sources": ["p1l3"],
    }
    assert result.fields["upc_barcode"]["sources"] == ["p1c1"]
    entry = json.loads(log.read_text().splitlines()[0])
    assert entry["has_image"] is False


async def test_stub_faults_are_one_shot(tmp_path: Path) -> None:
    payload, _, _ = _payload()
    faults = tmp_path / "faults"
    faults.write_text("429:12\nmalformed\n")
    config = ai_text_proxy.TextAiConfig(
        provider="stub", model="stub-v1", timeout_s=5, stub_faults=faults
    )
    with pytest.raises(ai_text_proxy.ProviderError) as first:
        await ai_text_proxy.extract_text(None, config, payload, instructions=None)  # type: ignore[arg-type]
    assert first.value.kind == "transient" and first.value.retry_after_s == 12
    with pytest.raises(ai_text_proxy.ProviderError) as second:
        await ai_text_proxy.extract_text(None, config, payload, instructions=None)  # type: ignore[arg-type]
    assert second.value.kind == "malformed"
    ok = await ai_text_proxy.extract_text(None, config, payload, instructions=None)  # type: ignore[arg-type]
    assert ok.legible_text


def test_answer_without_legible_flag_is_malformed() -> None:
    with pytest.raises(ai_text_proxy.ProviderError) as err:
        ai_text_proxy.parse_answer('{"fields": {}}', {"serial"})
    assert err.value.kind == "malformed"


# ---- validation ----------------------------------------------------------------------------


def _answer(fields: dict[str, Any]) -> ai_text_proxy.TextExtraction:
    return ai_text_proxy.TextExtraction(
        fields=fields,
        legible_text=True,
        detected_label=None,
        suggested_type=None,
        type_confidence=None,
    )


def test_cited_values_are_kept_with_their_evidence() -> None:
    _, parsed, lines = _payload()
    readings = ocr_pipeline.validate(
        _fields(),
        _answer(
            {
                "serial": {"value": "SN-4471", "confidence": 0.95, "sources": ["p1l1"]},
                "upc_barcode": {"value": "8901860810018", "confidence": 0.99, "sources": ["p1c1"]},
            }
        ),
        lines,
        parsed,
    )
    by_key = {r.field["field_key"]: r for r in readings}
    assert by_key["serial"].value == "SN-4471" and by_key["serial"].flags == []
    assert by_key["serial"].evidence == {"lines": ["p1l1"], "barcodes": []}
    assert by_key["upc_barcode"].value == "8901860810018"
    assert by_key["batch_number"].value is None


def test_uncited_or_unknown_sources_are_not_saved() -> None:
    _, parsed, lines = _payload()
    readings = ocr_pipeline.validate(
        _fields(),
        _answer(
            {
                "serial": {"value": "SN-9999", "confidence": 0.95, "sources": []},
                "batch_number": {"value": "SF6610", "confidence": 0.9, "sources": ["p9l9"]},
            }
        ),
        lines,
        parsed,
    )
    by_key = {r.field["field_key"]: r for r in readings}
    assert by_key["serial"].value is None
    assert by_key["serial"].flags == ["source_invalid", "missing_required"]
    assert by_key["batch_number"].value is None and by_key["batch_number"].flags == [
        "source_invalid"
    ]


def test_a_barcode_fills_only_a_field_that_lists_it() -> None:
    # GIVEN the EAN-13 WHEN the model puts it into batch_number THEN it is refused
    _, parsed, lines = _payload()
    readings = ocr_pipeline.validate(
        _fields(),
        _answer(
            {"batch_number": {"value": "8901860810018", "confidence": 0.9, "sources": ["p1c1"]}}
        ),
        lines,
        parsed,
    )
    batch = next(r for r in readings if r.field["field_key"] == "batch_number")
    assert batch.value is None and batch.flags == ["source_invalid"]


def test_a_barcode_value_must_match_exactly() -> None:
    _, parsed, lines = _payload()
    readings = ocr_pipeline.validate(
        _fields(),
        _answer(
            {"upc_barcode": {"value": "8901860810019", "confidence": 0.9, "sources": ["p1c1"]}}
        ),
        lines,
        parsed,
    )
    upc = next(r for r in readings if r.field["field_key"] == "upc_barcode")
    assert upc.value is None


# ---- retry timing --------------------------------------------------------------------------


def test_backoff_doubles_to_the_cap_and_retry_after_wins() -> None:
    s = _settings()
    assert 1.5 <= ocr_pipeline.backoff_s(s, 1, None) <= 2.0
    assert 22.5 <= ocr_pipeline.backoff_s(s, 10, None) <= 30.0
    assert ocr_pipeline.backoff_s(s, 1, 45.0) == 45.0


def test_the_pilot_never_uses_the_v1_openai_key() -> None:
    s = _settings(openai_api_key="sk-v1-key")
    config = ocr_pipeline.text_config(s)
    assert config.provider == "stub" and config.api_key is None


# ---- provider answers ------------------------------------------------------------------------


async def _http_error(status: int, body: dict[str, Any]) -> ai_text_proxy.ProviderError:
    transport = httpx.MockTransport(lambda request: httpx.Response(status, json=body))
    config = ai_text_proxy.TextAiConfig(
        provider="openai_compatible",
        model="m",
        timeout_s=5,
        url="https://provider.test/v1",
        api_key=SecretStr("test-key"),
    )
    payload, _, _ = _payload()
    async with httpx.AsyncClient(transport=transport) as http:
        with pytest.raises(ai_text_proxy.ProviderError) as err:
            await ai_text_proxy.extract_text(http, config, payload, instructions=None)
    return err.value


async def test_no_credit_is_a_configuration_problem_not_load() -> None:
    # GIVEN a key with no credit (OpenAI answers 429 insufficient_quota) THEN the configuration
    # pauses instead of retrying every scan for hours
    err = await _http_error(
        429, {"error": {"code": "credit_balance_exhausted", "type": "insufficient_quota"}}
    )
    assert err.kind == "config"


async def test_a_plain_429_is_a_rate_limit() -> None:
    err = await _http_error(429, {"error": {"code": "rate_limit_exceeded"}})
    assert err.kind == "transient"
