"""Contracts 2.21-2.27 against PostgreSQL: create a scan, upload photos, confirm, read, retry,
discard. A scan takes its unit's type: there is no type picker and no re-extract (15 Dec 2026)."""

import hashlib
import re
from typing import Any

from app.repositories.scans import PATH_SEPARATOR, record_no_for
from app.workers import outbox
from app.workers.settings import WorkerSettings
from tests.integration.capture_setup import (
    JPEG,
    _attempt_ends,
    _body,
    _confirmed,
    _create,
    _digest,
    _id,
    _key,
    _problem,
    _put,
    _quota,
)
from tests.integration.conftest import Api
from tests.integration.helpers import BO, DANA, ERIN, TARA, TENANT_A
from tests.integration.scans import submitted_scan


def test_create_scan_is_repeat_safe_and_counts_once(
    api: Api, owner_sql: Any, unit: dict[str, str]
) -> None:
    body = _body(unit)
    first = _create(api, unit, body)
    assert first.status_code == 201, first.text
    scan = first.json()
    assert re.fullmatch(r"[0-9]{10}", scan["record_no"])  # 9-digit counter + check digit
    assert scan["record_no"] == record_no_for(int(scan["record_no"][:9]))
    assert scan["location_path"] == PATH_SEPARATOR.join(["Akron", "Building A", "Bin 14"])
    assert (scan["processing_status"], scan["review_status"]) == ("uploading", None)
    assert (scan["photos"], scan["attempts_used"], scan["fields"]) == ([], 0, [])
    assert _quota(owner_sql, unit["bu"]) == 1

    again = _create(api, unit, body)
    assert again.status_code == 200 and again.json()["scan_id"] == scan["scan_id"]
    assert _quota(owner_sql, unit["bu"]) == 1  # a retry never counts twice
    _problem(
        _create(api, unit, {**body, "captured_at": "2026-10-19T10:00:00Z"}),
        409,
        "idempotency-conflict",
    )
    _problem(_create(api, unit, body, user=DANA), 409, "idempotency-conflict")  # someone else's

    second = _create(api, unit, _body(unit)).json()
    assert int(second["record_no"][4:]) > int(scan["record_no"][4:])
    assert _quota(owner_sql, unit["bu"]) == 2


def test_create_scan_rules(api: Api, owner_sql: Any, unit: dict[str, str]) -> None:
    body = _body(unit)
    mismatch = api.post(
        f"/business-units/{unit['bu']}/scans", TARA, headers={"Idempotency-Key": _id()}, json=body
    )
    _problem(mismatch, 400, "validation")
    _problem(_create(api, unit, _body(unit), user=BO), 403, "forbidden")  # not a technician here
    _problem(_create(api, unit, _body(unit, photo_count=5)), 400, "validation")
    _problem(_create(api, unit, _body(unit, captured_at="2026-10-19T09:30:00")), 400, "validation")
    owner_sql("UPDATE equipment_type SET status = 'not_published' WHERE id = %s", (unit["type"],))
    _problem(_create(api, unit, _body(unit)), 409, "type-not-published")  # the unit has none
    owner_sql("UPDATE equipment_type SET status = 'published' WHERE id = %s", (unit["type"],))
    seed_node = owner_sql(
        "SELECT id FROM location_node WHERE version_id <> %s LIMIT 1",
        (owner_sql("SELECT version_id FROM location_node WHERE id = %s", (unit["bin"],))[0][0],),
    )
    _problem(
        _create(api, unit, _body(unit, location_node_id=str(seed_node[0][0]))),
        409,
        "location-not-published",
    )


async def test_photos_then_confirm_queues_attempt_one(
    api: Api,
    owner_sql: Any,
    unit: dict[str, str],
    uploads: dict[str, bytes],
    pool: Any,
    database: dict[str, str],
) -> None:
    scan = _create(api, unit, _body(unit)).json()
    sid = scan["scan_id"]
    _problem(_put(api, sid, 1, user=DANA), 403, "forbidden")
    _problem(_put(api, sid, 5), 400, "validation")
    _problem(_put(api, sid, 1, body=b"not a jpeg"), 400, "validation")
    bad = _put(api, sid, 1, **{"Content-Digest": _digest(b"other bytes")})
    _problem(bad, 400, "digest-mismatch")
    big = JPEG + b"x" * (2 * 1024 * 1024)
    _problem(_put(api, sid, 1, body=big), 400, "photo-too-large")

    assert _put(api, sid, 2).status_code == 204
    _problem(api.post(f"/scans/{sid}/upload-complete", TARA), 409, "photos-missing")  # no photo 1
    assert _put(api, sid, 1).status_code == 204
    key = f"{TENANT_A}/{unit['bu']}/{sid}/1"
    assert uploads[key] == JPEG
    stored = owner_sql(
        "SELECT object_key, sha256 FROM scan_photo WHERE scan_id = %s AND photo_no = 1", (sid,)
    )
    assert stored[0] == (key, hashlib.sha256(JPEG).hexdigest())

    done = api.post(f"/scans/{sid}/upload-complete", TARA)
    assert done.status_code == 202, done.text
    assert done.json() == {
        "scan_id": sid,
        "record_no": scan["record_no"],
        "attempt_no": 1,
        "processing_status": "extracting",
    }
    again = api.post(f"/scans/{sid}/upload-complete", TARA)  # safe to retry
    assert again.status_code == 202 and again.json() == done.json()
    attempts = owner_sql(
        "SELECT attempt_no, trigger, status FROM extraction_attempt WHERE scan_id = %s", (sid,)
    )
    assert attempts == [(1, "first", "queued")]
    _problem(_put(api, sid, 1), 409, "invalid-state")  # no more photos once confirmed

    # The AI isn't configured in this test: the worker keeps the event and retries it later.
    owner_sql(
        "UPDATE outbox_event SET next_run_at = now() - interval '1 second' WHERE status = 'pending'"
    )

    async def accept(settings: Any, **_: str) -> None:
        return None

    await outbox.run_due(
        pool,
        WorkerSettings(worker_database_url=database["worker"]),  # type: ignore[arg-type]
        send=accept,
        limit=1000,
    )
    event = owner_sql(
        "SELECT status, attempts FROM outbox_event WHERE event_type = 'extraction.run'"
        " AND payload->>'scan_id' = %s",
        (sid,),
    )
    assert event == [("pending", 1)]


def test_a_retake_closes_the_original(api: Api, owner_sql: Any, unit: dict[str, str]) -> None:
    original = _create(api, unit, _body(unit)).json()
    _problem(
        _create(api, unit, _body(unit, retake_of_scan_id=original["scan_id"])), 409, "invalid-state"
    )
    owner_sql(
        "UPDATE scan SET processing_status = 'retake_required' WHERE id = %s",
        (original["scan_id"],),
    )
    _problem(  # only your own scan
        _create(api, unit, _body(unit, retake_of_scan_id=original["scan_id"]), user=DANA),
        409,
        "invalid-state",
    )
    retake = _create(api, unit, _body(unit, retake_of_scan_id=original["scan_id"]))
    assert retake.status_code == 201 and retake.json()["retake_of_scan_id"] == original["scan_id"]
    status = owner_sql("SELECT review_status FROM scan WHERE id = %s", (original["scan_id"],))
    assert status == [("closed",)]


def test_a_failed_scan_can_be_retaken_before_its_tries_run_out(
    api: Api, owner_sql: Any, unit: dict[str, str]
) -> None:
    """Screens T 47, 63: a failed scan offers Retry (n left) and Retake photo."""
    original = _create(api, unit, _body(unit)).json()
    owner_sql(
        "UPDATE scan SET processing_status = 'ready_to_review' WHERE id = %s",
        (original["scan_id"],),
    )
    _problem(  # read fine: nothing to retake
        _create(api, unit, _body(unit, retake_of_scan_id=original["scan_id"])), 409, "invalid-state"
    )
    owner_sql("UPDATE scan SET processing_status = 'failed' WHERE id = %s", (original["scan_id"],))
    retake = _create(api, unit, _body(unit, retake_of_scan_id=original["scan_id"]))
    assert retake.status_code == 201 and retake.json()["retake_of_scan_id"] == original["scan_id"]
    status = owner_sql("SELECT review_status FROM scan WHERE id = %s", (original["scan_id"],))
    assert status == [("closed",)]


def test_scan_detail_and_who_may_see_it(
    api: Api, owner_sql: Any, unit: dict[str, str], uploads: dict[str, bytes]
) -> None:
    scan = _confirmed(api, unit)
    sid = scan["scan_id"]
    queued = api.get(f"/scans/{sid}", TARA).json()
    assert (queued["processing_status"], queued["attempts_used"], queued["fields"]) == (
        "extracting",
        1,
        [],
    )
    assert queued["latest_attempt"]["status"] == "queued"
    photo = queued["photos"][0]
    assert photo["photo_no"] == 1 and "X-Amz-Expires=900" in photo["view_url"]

    attempt = owner_sql("SELECT id FROM extraction_attempt WHERE scan_id = %s", (sid,))[0][0]
    owner_sql(
        "INSERT INTO ai_field_value (tenant_id, attempt_id, field_definition_id, value,"
        " confidence, flag_reasons) VALUES (%s, %s, %s, 'SN-77', 0.42, '{low_confidence}')",
        (TENANT_A, attempt, unit["fd"]),
    )
    _attempt_ends(owner_sql, sid, "succeeded", "ready_to_review")
    done = api.get(f"/scans/{sid}", TARA).json()
    assert done["fields"][1]["field_key"] == "voltage" and done["fields"][1]["ai_value"] is None
    assert done["fields"][:1] == [
        {
            "field_key": "serial",
            "label": "Serial",
            "data_type": "text",
            "is_required": True,
            "is_primary_key": False,
            "description": "The motor's serial number, printed after S/N.",
            "is_critical": False,
            "ai_value": "SN-77",
            "confidence": 0.42,
            "flag_reasons": ["low_confidence"],
        }
    ]
    assert api.get(f"/scans/{sid}", ERIN).status_code == 200  # the EA
    _problem(api.get(f"/scans/{sid}", DANA), 403, "forbidden")  # another technician
    _problem(api.get(f"/scans/{sid}", BO), 404, "not-found")  # an admin of another unit


def test_retry_and_the_three_attempt_limit(
    api: Api, owner_sql: Any, unit: dict[str, str], uploads: dict[str, bytes]
) -> None:
    sid = _confirmed(api, unit)["scan_id"]
    _problem(api.post(f"/scans/{sid}/retry-extraction", TARA, headers=_key()), 409, "invalid-state")
    _attempt_ends(owner_sql, sid, "failed", "failed")
    _problem(api.post(f"/scans/{sid}/retry-extraction", DANA, headers=_key()), 403, "forbidden")
    retried = api.post(f"/scans/{sid}/retry-extraction", TARA, headers=_key())
    assert retried.status_code == 202, retried.text
    assert (retried.json()["attempt_no"], retried.json()["trigger"], retried.json()["status"]) == (
        2,
        "retry",
        "queued",
    )
    assert owner_sql("SELECT processing_status FROM scan WHERE id = %s", (sid,)) == [
        ("extracting",)
    ]

    _attempt_ends(owner_sql, sid, "failed", "failed")
    assert api.post(f"/scans/{sid}/retry-extraction", TARA, headers=_key()).status_code == 202
    _attempt_ends(owner_sql, sid, "failed", "failed")
    _problem(
        api.post(f"/scans/{sid}/retry-extraction", TARA, headers=_key()), 409, "scan-attempts-used"
    )
    assert api.post(f"/scans/{sid}/re-extract", TARA, headers=_key(), json={}).status_code == 404


def test_discard_only_before_submit(api: Api, owner_sql: Any, unit: dict[str, str]) -> None:
    sid = _create(api, unit, _body(unit)).json()["scan_id"]
    _problem(api.post(f"/scans/{sid}/discard", DANA), 403, "forbidden")
    assert api.post(f"/scans/{sid}/discard", TARA).status_code == 204
    assert owner_sql("SELECT review_status FROM scan WHERE id = %s", (sid,)) == [("discarded",)]
    audited = owner_sql("SELECT action FROM audit_log WHERE object_id = %s", (sid,))
    assert audited == [("scan.discarded",)]
    story = api.get(f"/scans/{sid}/history", TARA).json()
    assert story["events"][-1]["title"] == "Discarded by you"
    _problem(api.post(f"/scans/{sid}/discard", TARA), 409, "invalid-state")
    submitted = _create(api, unit, _body(unit)).json()["scan_id"]
    owner_sql("UPDATE scan SET review_status = 'submitted' WHERE id = %s", (submitted,))
    _problem(api.post(f"/scans/{submitted}/discard", TARA), 409, "invalid-state")
    _problem(api.post(f"/scans/{_id()}/discard", TARA), 404, "not-found")


def test_scan_id_counter_is_shared_by_all_units_of_the_tenant(
    api: Api, owner_sql: Any, unit: dict[str, str]
) -> None:
    """GIVEN another unit already holds the tenant's highest scan ID
    WHEN a technician creates the first scan of this unit
    THEN the ID continues the tenant's counter (it was a 500: the number already existed)."""
    submitted_scan(owner_sql, TARA)  # a scan of Plant 04, a different unit
    solo = _id()  # a technician of this unit only: under RLS they cannot see Plant 04
    owner_sql(
        "INSERT INTO app_user (id, tenant_id, email, full_name, status)"
        " VALUES (%s, %s, %s, %s, 'active')",
        (solo, TENANT_A, f"{solo[:8]}@example.com", "Solo Tech"),
    )
    owner_sql(
        "INSERT INTO user_unit_role (tenant_id, user_id, bu_id, role)"
        " VALUES (%s, %s, %s, 'field_technician')",
        (TENANT_A, solo, unit["bu"]),
    )
    top = owner_sql(
        "SELECT max(left(record_no, 9)::bigint) FROM scan"
        " WHERE tenant_id = %s AND record_no ~ '^[0-9]{10}$'",
        (TENANT_A,),
    )[0][0]

    created = _create(api, unit, _body(unit), user=solo)

    assert created.status_code == 201, created.text
    assert int(created.json()["record_no"][:9]) == top + 1


def test_a_scan_takes_the_units_newest_published_type(
    api: Api, owner_sql: Any, unit: dict[str, str]
) -> None:
    """GIVEN a unit with its type WHEN a scan is sent without a type THEN it has that type and
    its contract; WHEN a newer type is published THEN new scans take the newer one."""
    first = _create(api, unit, _body(unit)).json()
    assert first["equipment_type_id"] == unit["type"] and first["equipment_type_name"] == "Motor"
    newer = owner_sql(
        "INSERT INTO equipment_type (tenant_id, bu_id, process_id, name, created_via, status)"
        " SELECT tenant_id, bu_id, process_id, 'Paint can (universal)', 'blank', 'published'"
        " FROM equipment_type WHERE id = %s RETURNING id",
        (unit["type"],),
    )[0][0]
    version = owner_sql(
        "INSERT INTO equipment_type_version (tenant_id, equipment_type_id, version_no,"
        " published_by, published_at) SELECT tenant_id, %s, 1, published_by, now()"
        " FROM equipment_type_version WHERE id = %s RETURNING id",
        (newer, unit["tv"]),
    )[0][0]
    owner_sql(
        "INSERT INTO extraction_contract (tenant_id, type_version_id, prompt_version_id, status)"
        " SELECT tenant_id, %s, prompt_version_id, 'active' FROM extraction_contract"
        " WHERE id = %s",
        (version, unit["c"]),
    )
    second = _create(api, unit, _body(unit)).json()
    assert second["equipment_type_name"] == "Paint can (universal)"
    # An older app build, or a retake, sending the old type still gets the unit's current one.
    old_build = _create(api, unit, _body(unit, equipment_type_id=unit["type"])).json()
    assert old_build["equipment_type_name"] == "Paint can (universal)"
