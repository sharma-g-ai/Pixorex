"""Offline capture pilot against PostgreSQL: the two tracks, the fenced worker, the retry
policy and the isolation of the new tables. The model is always the deterministic stub."""

import asyncio
import base64
import hashlib
import json
import uuid
from pathlib import Path
from typing import Any

import psycopg
import pytest
from botocore.exceptions import EndpointConnectionError

from app.core import storage
from app.workers import ocr_pipeline
from app.workers.settings import WorkerSettings
from tests.integration.capture_setup import _problem
from tests.integration.conftest import Api
from tests.integration.helpers import BO, DANA, TARA, TENANT_A

PHOTO_1 = b"\xff\xd8\xff\xe0" + b"offline-photo-one" * 10
PHOTO_2 = b"\xff\xd8\xff\xe0" + b"offline-photo-two" * 10


def _sha(body: bytes) -> str:
    return hashlib.sha256(body).hexdigest()


def _digest(body: bytes) -> str:
    return "sha-256=:" + base64.b64encode(hashlib.sha256(body).digest()).decode() + ":"


def _create(api: Api, unit: dict[str, str], photos: int = 2, **extra: Any) -> Any:
    body = {
        "client_capture_id": str(uuid.uuid4()),
        "equipment_type_id": unit["type"],
        "contract_id": unit["c"],
        "location_node_id": unit["bin"],
        "expected_photo_count": photos,
        "captured_at": "2026-12-07T09:30:00+05:30",
        **extra,
    }
    return api.post(
        f"/business-units/{unit['bu']}/offline-scans",
        TARA,
        headers={"Idempotency-Key": body["client_capture_id"]},
        json=body,
    ), body


def _sealed(unit: dict[str, str], lines: list[str] | None = None, **extra: Any) -> bytes:
    texts = ["Serial: SN-4471", "Voltage 480"] if lines is None else lines
    doc = {
        "format_version": 1,
        "contract_id": unit["c"],
        "photos": [
            {
                "photo_no": 1,
                "jpeg_sha256": _sha(PHOTO_1),
                "blocks": [
                    {
                        "id": "p1b1",
                        "lines": [{"id": f"p1l{i}", "text": t} for i, t in enumerate(texts)],
                    }
                ]
                if texts
                else [],
            },
            {"photo_no": 2, "jpeg_sha256": _sha(PHOTO_2)},
        ],
        **extra,
    }
    return json.dumps(doc).encode()


def _send_text(api: Api, scan_id: str, raw: bytes, user: str = TARA) -> Any:
    return api.post(
        f"/scans/{scan_id}/ocr-extract",
        user,
        content=raw,
        headers={"Content-Type": "application/json"},
    )


def _put_photo(api: Api, scan_id: str, no: int, body: bytes, user: str = TARA) -> Any:
    return api.put(
        f"/scans/{scan_id}/audit-photos/{no}",
        user,
        content=body,
        headers={"Content-Type": "image/jpeg", "Content-Digest": _digest(body)},
    )


def _settings(database: dict[str, str], tmp: Path, **extra: Any) -> WorkerSettings:
    return WorkerSettings(  # type: ignore[call-arg]
        worker_database_url=database["worker"],
        ocr_ai_stub_log=tmp / "requests.jsonl",
        ocr_ai_stub_faults=tmp / "faults",
        **extra,
    )


async def _run(owner_sql: Any, settings: WorkerSettings, pool: Any) -> int:
    """Makes every pending job due, then runs the OCR jobs once each."""
    await asyncio.to_thread(
        owner_sql,
        "UPDATE outbox_event SET next_run_at = now() - interval '1 second'"
        " WHERE status = 'pending' AND event_type = 'extraction.ocr_run'",
    )
    return await ocr_pipeline.run_due(pool, settings, limit=100)


def _event(owner_sql: Any, scan_id: str) -> dict[str, Any]:
    cols = (
        "id, status, parked_reason, lease_generation, delivery_count, ambiguous_left,"
        " malformed_left, last_error_class"
    )
    row = owner_sql(
        f"SELECT {cols} FROM outbox_event WHERE event_type = 'extraction.ocr_run'"  # noqa: S608
        " AND payload->>'scan_id' = %s",
        (scan_id,),
    )[0]
    return dict(zip([c.strip() for c in cols.split(",")], row, strict=True))


def _attempt(owner_sql: Any, scan_id: str) -> tuple[str, str | None]:
    row = owner_sql(
        "SELECT status, end_reason FROM extraction_attempt WHERE scan_id = %s", (scan_id,)
    )[0]
    return row[0], row[1]


@pytest.fixture(autouse=True)
def _fresh_breaker(owner_sql: Any) -> None:
    """Each test starts with a closed breaker and no stale OCR jobs of earlier tests."""
    owner_sql("DELETE FROM provider_circuit_state")
    owner_sql(
        "UPDATE outbox_event SET status = 'done' WHERE event_type = 'extraction.ocr_run'"
        " AND status IN ('pending', 'parked')"
    )


# ---- capture API ---------------------------------------------------------------------------


def test_text_track_then_photo_track_with_receipts(
    api: Api, unit: dict[str, str], uploads: dict[str, bytes], owner_sql: Any
) -> None:
    # GIVEN a scan created offline with the contract chosen on the phone
    created, body = _create(api, unit)
    assert created.status_code == 201, created.text
    scan = created.json()
    assert scan["processing_status"] == "uploading"
    # a replay with the same request returns the same scan; a changed one is refused
    again = api.post(
        f"/business-units/{unit['bu']}/offline-scans",
        TARA,
        headers={"Idempotency-Key": body["client_capture_id"]},
        json=body,
    )
    assert again.status_code == 200 and again.json()["scan_id"] == scan["scan_id"]
    changed = {**body, "expected_photo_count": 1}
    _problem(
        api.post(
            f"/business-units/{unit['bu']}/offline-scans",
            TARA,
            headers={"Idempotency-Key": body["client_capture_id"]},
            json=changed,
        ),
        409,
        "idempotency-conflict",
    )

    # a photo before the text is refused: the text declares the digests
    _problem(_put_photo(api, scan["scan_id"], 1, PHOTO_1), 409, "text-not-received")

    # WHEN the sealed text arrives THEN 202, attempt 1 and its job are committed together
    raw = _sealed(unit)
    sent = _send_text(api, scan["scan_id"], raw)
    assert sent.status_code == 202, sent.text
    receipt = sent.json()
    assert receipt["attempt_no"] == 1 and receipt["sealed_sha256"] == _sha(raw)
    assert [p["sha256"] for p in receipt["photos"]] == [_sha(PHOTO_1), _sha(PHOTO_2)]
    assert _event(owner_sql, scan["scan_id"])["status"] == "pending"
    assert (
        owner_sql(
            "SELECT count(*) FROM audit_log WHERE object_id = %s AND action = 'scan.text_received'",
            (scan["scan_id"],),
        )[0][0]
        == 1
    )
    # the same bytes again: the same receipt; other bytes: refused
    assert _send_text(api, scan["scan_id"], raw).json() == receipt
    _problem(_send_text(api, scan["scan_id"], _sealed(unit, ["x"])), 409, "sealed-text-conflict")

    # THEN the photo track: wrong photo refused, declared photos stored write-once by digest
    _problem(_put_photo(api, scan["scan_id"], 1, PHOTO_2), 409, "photo-digest-mismatch")
    assert _put_photo(api, scan["scan_id"], 1, PHOTO_1).status_code == 204
    _problem(api.post(f"/scans/{scan['scan_id']}/photos-complete", TARA), 409, "photos-missing")
    assert _put_photo(api, scan["scan_id"], 2, PHOTO_2).status_code == 204
    assert _put_photo(api, scan["scan_id"], 2, PHOTO_2).status_code == 204  # same bytes again
    key = f"{TENANT_A}/{unit['bu']}/{scan['scan_id']}/1/{_sha(PHOTO_1)}.jpg"
    assert uploads[key] == PHOTO_1

    done = api.post(f"/scans/{scan['scan_id']}/photos-complete", TARA)
    assert done.status_code == 200, done.text
    photo_receipt = done.json()
    assert [p["sha256"] for p in photo_receipt["photos"]] == [_sha(PHOTO_1), _sha(PHOTO_2)]
    assert api.post(f"/scans/{scan['scan_id']}/photos-complete", TARA).json() == photo_receipt

    both = api.get(f"/scans/{scan['scan_id']}/receipts", TARA).json()
    assert both["audit_photos_complete"] is True
    assert both["text"] == receipt and both["photos"] == photo_receipt


def test_repair_codes_and_access(api: Api, unit: dict[str, str], owner_sql: Any) -> None:
    # a contract that is no longer active is held for repair, never swapped for a newer one
    owner_sql("UPDATE extraction_contract SET status = 'retired' WHERE id = %s", (unit["c"],))
    held, _ = _create(api, unit)
    _problem(held, 409, "contract-not-authorised")
    owner_sql("UPDATE extraction_contract SET status = 'active' WHERE id = %s", (unit["c"],))

    created, _ = _create(api, unit)
    scan_id = created.json()["scan_id"]
    _problem(_send_text(api, scan_id, _sealed(unit), DANA), 403, "forbidden")  # not hers
    _problem(api.get(f"/scans/{scan_id}/receipts", BO), 404, "not-found")  # another unit
    one_photo, _ = _create(api, unit, photos=1)
    _problem(
        _send_text(api, one_photo.json()["scan_id"], _sealed(unit)), 409, "photo-count-mismatch"
    )


def test_photo_storage_down_is_a_503_and_stalls_only_the_photo_track(
    api: Api,
    unit: dict[str, str],
    uploads: dict[str, bytes],
    monkeypatch: pytest.MonkeyPatch,
    owner_sql: Any,
) -> None:
    # GIVEN a scan whose text is received, and MinIO unreachable
    created, _ = _create(api, unit)
    scan_id = created.json()["scan_id"]
    assert _send_text(api, scan_id, _sealed(unit)).status_code == 202

    async def down(*_: Any) -> None:
        raise EndpointConnectionError(endpoint_url="http://minio:9000")

    monkeypatch.setattr(storage, "put", down)
    # WHEN a photo is uploaded THEN 503 service-unavailable (the phone backs off), nothing bound
    put = _put_photo(api, scan_id, 1, PHOTO_1)
    assert put.status_code == 503, put.text
    assert put.json()["type"].endswith("/service-unavailable")
    assert owner_sql("SELECT count(*) FROM scan_photo WHERE scan_id = %s", (scan_id,))[0][0] == 0
    # AND the text track still has its job: extraction carries on
    assert _attempt(owner_sql, scan_id)[0] == "queued"


def test_unreadable_scan_records_digests_without_a_job(
    api: Api, unit: dict[str, str], uploads: dict[str, bytes], owner_sql: Any
) -> None:
    # GIVEN a scan the technician kept as unreadable
    created, _ = _create(api, unit)
    scan_id = created.json()["scan_id"]
    raw = _sealed(unit, [], unreadable=True, unreadable_reason="label_damaged")
    # WHEN its text call arrives THEN no attempt and no extraction job, digests recorded
    sent = _send_text(api, scan_id, raw)
    assert sent.status_code == 202, sent.text
    assert sent.json()["attempt_no"] is None and sent.json()["unreadable"] is True
    assert (
        owner_sql("SELECT count(*) FROM extraction_attempt WHERE scan_id = %s", (scan_id,))[0][0]
        == 0
    )
    assert (
        owner_sql("SELECT count(*) FROM outbox_event WHERE payload->>'scan_id' = %s", (scan_id,))[
            0
        ][0]
        == 0
    )
    assert api.get(f"/scans/{scan_id}", TARA).json()["processing_status"] == "ready_to_review"
    # AND the photo track still works
    assert _put_photo(api, scan_id, 1, PHOTO_1).status_code == 204
    assert _put_photo(api, scan_id, 2, PHOTO_2).status_code == 204
    assert api.post(f"/scans/{scan_id}/photos-complete", TARA).status_code == 200


# ---- worker --------------------------------------------------------------------------------


async def test_extraction_finishes_while_photos_are_still_uploading(
    api: Api,
    unit: dict[str, str],
    uploads: dict[str, bytes],
    owner_sql: Any,
    pool: Any,
    database: dict[str, str],
    tmp_path: Path,
) -> None:
    created, _ = _create(api, unit)
    scan_id = created.json()["scan_id"]
    assert _send_text(api, scan_id, _sealed(unit)).status_code == 202
    settings = _settings(database, tmp_path)

    # WHEN the worker runs before any photo is uploaded
    assert await _run(owner_sql, settings, pool) >= 1

    # THEN the scan is ready, with cited values, and the model saw text only
    scan = api.get(f"/scans/{scan_id}", TARA).json()
    assert scan["processing_status"] == "ready_to_review"
    values = {f["field_key"]: f["ai_value"] for f in scan["fields"]}
    assert values == {"serial": "SN-4471", "voltage": "480"}
    evidence = owner_sql(
        "SELECT av.evidence FROM ai_field_value av JOIN field_definition fd"
        " ON fd.id = av.field_definition_id WHERE fd.field_key = 'serial' AND av.attempt_id ="
        " (SELECT id FROM extraction_attempt WHERE scan_id = %s)",
        (scan_id,),
    )[0][0]
    assert evidence == {"lines": ["p1l0"], "barcodes": []}
    log = [json.loads(x) for x in (tmp_path / "requests.jsonl").read_text().splitlines()]
    deliveries = owner_sql(
        "SELECT outcome FROM extraction_delivery WHERE attempt_id ="
        " (SELECT id FROM extraction_attempt WHERE scan_id = %s)",
        (scan_id,),
    )
    assert len(log) == len(deliveries) == 1  # the stub's log matches the reservations
    assert deliveries[0][0] == "answered" and log[0]["has_image"] is False
    assert _event(owner_sql, scan_id)["status"] == "done"

    # AND a submission waits for the audit photos
    submit = api.post(
        f"/scans/{scan_id}/revisions",
        TARA,
        headers={"Idempotency-Key": str(uuid.uuid4())},
        json={"fields": []},
    )
    _problem(submit, 409, "audit-photos-pending")


async def test_a_stale_worker_changes_nothing(
    api: Api,
    unit: dict[str, str],
    owner_sql: Any,
    pool: Any,
    database: dict[str, str],
    tmp_path: Path,
) -> None:
    created, _ = _create(api, unit)
    scan_id = created.json()["scan_id"]
    assert _send_text(api, scan_id, _sealed(unit)).status_code == 202
    settings = _settings(database, tmp_path)

    # GIVEN worker A claims the job (generation 1) and its lease runs out mid-call
    took, first = await ocr_pipeline._claim(pool, settings, "worker-a")
    assert took and first is not None and first.generation == 1
    owner_sql(
        "UPDATE outbox_event SET next_run_at = now() - interval '1 second' WHERE id = %s",
        (first.event_id,),
    )
    # WHEN worker B claims it again (generation 2) and finishes
    took, second = await ocr_pipeline._claim(pool, settings, "worker-b")
    assert took and second is not None and second.generation == 2
    # A's call is ambiguous now: its reservation is unknown and the allowance is used
    event = _event(owner_sql, scan_id)
    assert event["ambiguous_left"] == 1
    await ocr_pipeline.finish(pool, settings, second, await ocr_pipeline.call(settings, second))
    # AND worker A returns late
    await ocr_pipeline.finish(pool, settings, first, await ocr_pipeline.call(settings, first))

    # THEN only B's result exists
    assert _attempt(owner_sql, scan_id)[0] == "succeeded"
    assert (
        owner_sql(
            "SELECT count(*) FROM ai_field_value WHERE attempt_id ="
            " (SELECT id FROM extraction_attempt WHERE scan_id = %s)",
            (scan_id,),
        )[0][0]
        == 2
    )
    outcomes = owner_sql(
        "SELECT lease_generation, outcome FROM extraction_delivery WHERE event_id = %s"
        " ORDER BY lease_generation",
        (first.event_id,),
    )
    assert outcomes == [(1, "unknown"), (2, "answered")]


async def test_an_outage_uses_no_attempt_and_opens_the_breaker(
    api: Api,
    unit: dict[str, str],
    owner_sql: Any,
    pool: Any,
    database: dict[str, str],
    tmp_path: Path,
) -> None:
    created, _ = _create(api, unit)
    scan_id = created.json()["scan_id"]
    assert _send_text(api, scan_id, _sealed(unit)).status_code == 202
    settings = _settings(database, tmp_path)
    (tmp_path / "faults").write_text("503\n503\n503\n")

    # WHEN three calls fail THEN the breaker opens and the attempt is still unused
    for _ in range(3):
        await _run(owner_sql, settings, pool)
    state = owner_sql("SELECT state, consecutive_failures FROM provider_circuit_state")[0]
    assert state == ("open", 3)
    assert _attempt(owner_sql, scan_id)[0] == "queued"
    assert api.get(f"/scans/{scan_id}", TARA).json()["processing_status"] == "extracting"

    # WHEN the cool-down ends THEN one probe call closes it and the scan reaches review
    owner_sql("UPDATE provider_circuit_state SET cool_down_until = now() - interval '1 s'")
    await _run(owner_sql, settings, pool)
    assert owner_sql("SELECT state FROM provider_circuit_state")[0][0] == "closed"
    assert _attempt(owner_sql, scan_id) == ("succeeded", None)


async def test_too_little_text_is_the_only_case_that_uses_an_attempt(
    api: Api,
    unit: dict[str, str],
    owner_sql: Any,
    pool: Any,
    database: dict[str, str],
    tmp_path: Path,
) -> None:
    created, _ = _create(api, unit)
    scan_id = created.json()["scan_id"]
    assert _send_text(api, scan_id, _sealed(unit, ["~"])).status_code == 202
    await _run(owner_sql, _settings(database, tmp_path), pool)
    assert _attempt(owner_sql, scan_id) == ("failed", "too_little_text")
    assert api.get(f"/scans/{scan_id}", TARA).json()["processing_status"] == "failed"


async def test_malformed_answers_park_and_a_redrive_resumes(
    api: Api,
    unit: dict[str, str],
    owner_sql: Any,
    pool: Any,
    database: dict[str, str],
    tmp_path: Path,
) -> None:
    created, _ = _create(api, unit)
    scan_id = created.json()["scan_id"]
    assert _send_text(api, scan_id, _sealed(unit)).status_code == 202
    settings = _settings(database, tmp_path)
    (tmp_path / "faults").write_text("malformed\nmalformed\n")

    # one free retry, then the job parks with the attempt unused
    await _run(owner_sql, settings, pool)
    await _run(owner_sql, settings, pool)
    event = _event(owner_sql, scan_id)
    assert (event["status"], event["parked_reason"]) == ("parked", "malformed")
    assert _attempt(owner_sql, scan_id)[0] == "queued"

    # an operator's redrive starts a new window, is audited, and is idempotent
    async with pool.connection() as conn, conn.transaction():
        assert await ocr_pipeline.redrive_job(conn, event["id"], "fixed the prompt")
    async with pool.connection() as conn, conn.transaction():
        assert not await ocr_pipeline.redrive_job(conn, event["id"], "again")
    await _run(owner_sql, settings, pool)
    assert _attempt(owner_sql, scan_id)[0] == "succeeded"
    assert (
        owner_sql(
            "SELECT count(*) FROM audit_log WHERE object_id = %s"
            " AND action = 'extraction.redriven'",
            (scan_id,),
        )[0][0]
        == 1
    )


async def test_timeouts_more_than_60_s_apart_open_the_breaker_rather_than_park(
    api: Api,
    unit: dict[str, str],
    owner_sql: Any,
    pool: Any,
    database: dict[str, str],
    tmp_path: Path,
) -> None:
    # GIVEN one scan whose calls time out, each more than 60 s after the last
    created, _ = _create(api, unit)
    scan_id = created.json()["scan_id"]
    assert _send_text(api, scan_id, _sealed(unit)).status_code == 202
    settings = _settings(database, tmp_path)
    (tmp_path / "faults").write_text("timeout\ntimeout\ntimeout\n")
    for _ in range(3):
        await _run(owner_sql, settings, pool)
        # age the recorded failures past the 60 s window: only the run of 3 can trip
        owner_sql(
            "UPDATE provider_circuit_state SET recent_failures ="
            " array(SELECT f - interval '61 s' FROM unnest(recent_failures) f)"
        )
    # THEN the third opens the breaker (an outage) instead of parking the scan
    assert owner_sql("SELECT state FROM provider_circuit_state")[0][0] == "open"
    event = _event(owner_sql, scan_id)
    assert (event["status"], event["parked_reason"]) == ("pending", None)
    assert event["ambiguous_left"] == 0  # the first two were ambiguous, the third an outage
    assert _attempt(owner_sql, scan_id)[0] == "queued"


@pytest.mark.parametrize("fault", ["truncated", "400", "413", "422"])
async def test_a_cut_off_answer_or_a_refused_request_parks_at_once(
    fault: str,
    api: Api,
    unit: dict[str, str],
    owner_sql: Any,
    pool: Any,
    database: dict[str, str],
    tmp_path: Path,
) -> None:
    # GIVEN an answer cut off at the token limit, or a 400/413/422 (a retry cannot help)
    created, _ = _create(api, unit)
    scan_id = created.json()["scan_id"]
    assert _send_text(api, scan_id, _sealed(unit)).status_code == 202
    (tmp_path / "faults").write_text(f"{fault}\n")
    # WHEN the worker runs once THEN the job parks for support with the attempt unused
    await _run(owner_sql, _settings(database, tmp_path), pool)
    event = _event(owner_sql, scan_id)
    reason = "truncated" if fault == "truncated" else "bad_request"
    assert (event["status"], event["parked_reason"]) == ("parked", reason)
    assert _attempt(owner_sql, scan_id)[0] == "queued"


async def test_outage_parks_at_the_horizon_and_comes_back_when_the_breaker_closes(
    api: Api,
    unit: dict[str, str],
    owner_sql: Any,
    pool: Any,
    database: dict[str, str],
    tmp_path: Path,
) -> None:
    created, _ = _create(api, unit)
    scan_id = created.json()["scan_id"]
    assert _send_text(api, scan_id, _sealed(unit)).status_code == 202
    settings = _settings(database, tmp_path)
    owner_sql(
        "UPDATE outbox_event SET retry_window_started_at = now() - interval '5 hours'"
        " WHERE payload->>'scan_id' = %s",
        (scan_id,),
    )
    (tmp_path / "faults").write_text("503\n")
    await _run(owner_sql, settings, pool)
    event = _event(owner_sql, scan_id)
    assert (event["status"], event["parked_reason"]) == ("parked", "retry_horizon")

    # WHEN the provider recovers (the breaker closes after the park) THEN it is redriven
    owner_sql(
        "INSERT INTO provider_circuit_state (provider_key, state, last_closed_at)"
        " VALUES ('stub:stub-v1', 'closed', now() + interval '1 s')"
        " ON CONFLICT (provider_key) DO UPDATE SET state = 'closed',"
        " last_closed_at = now() + interval '1 s'"
    )
    await asyncio.sleep(1.2)
    await _run(owner_sql, settings, pool)
    assert _attempt(owner_sql, scan_id)[0] == "succeeded"


# ---- isolation of the new tables -------------------------------------------------------------


def test_new_tables_are_isolated_by_tenant_and_unit(
    api: Api, unit: dict[str, str], database: dict[str, str]
) -> None:
    created, _ = _create(api, unit)
    scan_id = created.json()["scan_id"]
    assert _send_text(api, scan_id, _sealed(unit)).status_code == 202

    def visible(tenant: str, bu_ids: str, is_ea: str) -> list[int]:
        with psycopg.connect(database["app"]) as conn:
            conn.execute(
                "SELECT set_config('app.tenant_id', %s, true), set_config('app.bu_ids', %s, true),"
                " set_config('app.is_ea', %s, true)",
                (tenant, bu_ids, is_ea),
            )
            return [
                conn.execute(
                    f"SELECT count(*) FROM {t} WHERE scan_id = %s",  # noqa: S608
                    (scan_id,),
                ).fetchone()[0]  # type: ignore[index]
                for t in ("scan_photo_ocr", "scan_upload_receipt")
            ]

    assert visible(TENANT_A, unit["bu"], "false") == [2, 1]  # the scan's own unit
    assert visible(TENANT_A, str(uuid.uuid4()), "false") == [0, 0]  # another unit
    assert visible(str(uuid.uuid4()), "", "true") == [0, 0]  # another tenant, even as EA
    with psycopg.connect(database["app"]) as conn:
        conn.execute("SELECT set_config('app.tenant_id', %s, true)", (str(uuid.uuid4()),))
        assert conn.execute("SELECT count(*) FROM extraction_delivery").fetchone()[0] == 0  # type: ignore[index]


async def test_no_credit_pauses_the_provider_and_uses_no_attempt(
    api: Api,
    unit: dict[str, str],
    owner_sql: Any,
    pool: Any,
    database: dict[str, str],
    tmp_path: Path,
) -> None:
    created, _ = _create(api, unit)
    scan_id = created.json()["scan_id"]
    assert _send_text(api, scan_id, _sealed(unit)).status_code == 202
    settings = _settings(database, tmp_path)
    (tmp_path / "faults").write_text("quota\n")

    # WHEN the provider says the account has no credit
    await _run(owner_sql, settings, pool)
    # THEN the configuration pauses, the job waits, and no attempt is used
    assert owner_sql("SELECT state FROM provider_circuit_state")[0][0] == "paused"
    assert _attempt(owner_sql, scan_id)[0] == "queued"
    assert _event(owner_sql, scan_id)["status"] == "pending"
    await _run(owner_sql, settings, pool)  # still paused: no call is made
    log = (tmp_path / "requests.jsonl").read_text().splitlines()
    assert len(log) == 1

    # WHEN an operator fixes billing and resumes THEN one probe call runs the job
    owner_sql(
        "UPDATE provider_circuit_state SET state = 'open', paused_reason = NULL,"
        " cool_down_until = now(), probe_token = NULL"
    )
    await _run(owner_sql, settings, pool)
    assert _attempt(owner_sql, scan_id)[0] == "succeeded"
    assert owner_sql("SELECT state FROM provider_circuit_state")[0][0] == "closed"


def test_offline_types_carry_the_contract_to_pin(api: Api, unit: dict[str, str]) -> None:
    got = api.get(f"/business-units/{unit['bu']}/offline-types", TARA)
    assert got.status_code == 200, got.text
    [kind] = [t for t in got.json()["items"] if t["type_id"] == unit["type"]]
    assert kind["contract_id"] == unit["c"]
    assert [f["field_key"] for f in kind["fields"]] == ["serial", "voltage"]
    assert kind["fields"][1]["barcode_sources"] == []
    _problem(api.get(f"/business-units/{unit['bu']}/offline-types", BO), 403, "forbidden")
