"""Contracts 3.1, 3.2, 3.15 against PostgreSQL: My Scans, self-review and the timeline."""

from typing import Any

from tests.integration.capture_setup import (
    _attempt_ends,
    _body,
    _confirmed,
    _create,
    _key,
    _problem,
)
from tests.integration.conftest import Api
from tests.integration.helpers import BO, DANA, ERIN, TARA, TENANT_A


def _ready(api: Api, owner_sql: Any, unit: dict[str, str]) -> str:
    """A draft scan ready for self-review: serial read as SN-77 and flagged, voltage 480."""
    sid = _confirmed(api, unit)["scan_id"]
    attempt = owner_sql("SELECT id FROM extraction_attempt WHERE scan_id = %s", (sid,))[0][0]
    for field, value, confidence, flags in (
        (unit["fd"], "SN-77", 0.42, ["low_confidence"]),
        (unit["fd2"], "480", 0.97, []),
    ):
        owner_sql(
            "INSERT INTO ai_field_value (tenant_id, attempt_id, field_definition_id, value,"
            " confidence, flag_reasons) VALUES (%s, %s, %s, %s, %s, %s)",
            (TENANT_A, attempt, field, value, confidence, flags),
        )
    _attempt_ends(owner_sql, sid, "succeeded", "ready_to_review")
    return sid


def _submit(
    api: Api, sid: str, fields: list[dict[str, Any]], user: str = TARA, **extra: Any
) -> Any:
    return api.post(
        f"/scans/{sid}/revisions", user, headers=_key(), json={"fields": fields, **extra}
    )


def test_self_review_gate_and_submit_anyway(
    api: Api, owner_sql: Any, unit: dict[str, str], uploads: dict[str, bytes]
) -> None:
    early = _confirmed(api, unit)["scan_id"]
    _problem(_submit(api, early, []), 409, "invalid-state")  # still extracting

    sid = _ready(api, owner_sql, unit)
    _problem(_submit(api, sid, []), 409, "flags-not-reviewed")
    _problem(_submit(api, sid, [], user=DANA), 403, "forbidden")
    bad = [
        [{"field_key": "nope", "verification_state": "accepted"}],
        [{"field_key": "serial", "verification_state": "corrected", "value": " "}],
        [{"field_key": "serial", "verification_state": "unreadable"}],
        [{"field_key": "serial", "verification_state": "unreadable", "unreadable_reason": "other"}],
        [
            {
                "field_key": "serial",
                "verification_state": "accepted",
                "unreadable_reason": "label_worn",
            }
        ],
        [
            {"field_key": "serial", "verification_state": "accepted"},
            {"field_key": "serial", "verification_state": "accepted"},
        ],
    ]
    for fields in bad:
        _problem(_submit(api, sid, fields), 400, "validation")

    empty = [{"field_key": "serial", "verification_state": "left_empty"}]
    _problem(_submit(api, sid, empty), 409, "required-fields-empty")
    sent = _submit(api, sid, empty, submit_anyway=True)
    assert sent.status_code == 201, sent.text
    assert {k: v for k, v in sent.json().items() if k != "revision_id"} == {
        "revision_no": 1,
        "origin": "technician_review",
        "empty_required_fields": ["serial"],
        "review_status": "submitted",
    }
    values = owner_sql("SELECT values_json FROM revision WHERE scan_id = %s", (sid,))[0][0]
    assert values == {"serial": None, "voltage": "480"}  # voltage kept as the AI read it
    verdicts = owner_sql(
        "SELECT field_key, verification_state, ai_field_value_id IS NOT NULL FROM revision_field"
        " rf JOIN revision r ON r.id = rf.revision_id WHERE r.scan_id = %s ORDER BY field_key",
        (sid,),
    )
    assert verdicts == [("serial", "left_empty", True), ("voltage", "accepted", True)]
    audited = owner_sql(
        "SELECT action, bu_id::text FROM audit_log WHERE object_id = %s AND category = 'review'",
        (sid,),
    )
    assert audited == [("scan.submitted", unit["bu"])]
    _problem(_submit(api, sid, empty, submit_anyway=True), 409, "invalid-state")  # sent already


def test_the_count_field_needs_a_value(
    api: Api, owner_sql: Any, unit: dict[str, str], uploads: dict[str, bytes]
) -> None:
    """GIVEN Serial is the field Inventory counts by WHEN it is left empty or unreadable
    THEN submit is refused even with submit_anyway; with a value it goes through."""
    published = "SELECT published_at, published_by FROM equipment_type_version WHERE id = %s"
    when, by = owner_sql(published, (unit["tv"],))[0]
    owner_sql(
        "UPDATE equipment_type_version SET published_at = NULL, published_by = NULL WHERE id = %s",
        (unit["tv"],),
    )
    owner_sql("UPDATE field_definition SET is_primary_key = true WHERE id = %s", (unit["fd"],))
    owner_sql(
        "UPDATE equipment_type_version SET published_at = %s, published_by = %s WHERE id = %s",
        (when, by, unit["tv"]),
    )

    sid = _ready(api, owner_sql, unit)
    shown = api.get(f"/scans/{sid}", TARA).json()["fields"]
    assert {f["field_key"]: f["is_primary_key"] for f in shown} == {
        "serial": True,
        "voltage": False,
    }
    for verdict in (
        {"verification_state": "left_empty"},
        {"verification_state": "unreadable", "unreadable_reason": "label_worn"},
        {"verification_state": "corrected", "value": "  "},
    ):
        refused = _submit(api, sid, [{"field_key": "serial", **verdict}], submit_anyway=True)
        if verdict["verification_state"] == "corrected":
            _problem(refused, 400, "validation")  # a blank correction is already a 400
            continue
        _problem(refused, 409, "count-field-empty")
        assert refused.json()["fields"] == ["Serial"]
    sent = _submit(api, sid, [{"field_key": "serial", "verification_state": "accepted"}])
    assert sent.status_code == 201, sent.text


def test_unreadable_is_not_empty(
    api: Api, owner_sql: Any, unit: dict[str, str], uploads: dict[str, bytes]
) -> None:
    sid = _ready(api, owner_sql, unit)
    unreadable = [
        {
            "field_key": "serial",
            "verification_state": "unreadable",
            "unreadable_reason": "other",
            "note": "Painted over",
        }
    ]
    first = _submit(api, sid, unreadable)
    assert first.status_code == 201 and first.json()["empty_required_fields"] == [], first.text


def test_my_scans_tabs_search_and_paging(
    api: Api, owner_sql: Any, unit: dict[str, str], uploads: dict[str, bytes]
) -> None:
    ready = _ready(api, owner_sql, unit)
    uploading = _create(api, unit, _body(unit)).json()["scan_id"]
    submitted = _ready(api, owner_sql, unit)
    sent = _submit(api, submitted, [{"field_key": "serial", "verification_state": "accepted"}])
    assert sent.status_code == 201, sent.text
    failed = _create(api, unit, _body(unit)).json()["scan_id"]
    owner_sql("UPDATE scan SET processing_status = 'failed' WHERE id = %s", (failed,))
    _create(api, unit, _body(unit), user=DANA)  # someone else's
    discarded = _create(api, unit, _body(unit)).json()["scan_id"]
    assert api.post(f"/scans/{discarded}/discard", TARA).status_code == 204

    def ids(**query: Any) -> list[str]:
        params = {"bu_id": unit["bu"], "limit": 100, **query}
        response = api.get("/me/scans", TARA, params=params)
        assert response.status_code == 200, response.text
        return [s["scan_id"] for s in response.json()["items"]]

    # Screen T 55-56: a discarded scan is removed from My Scans; asked for, it is still there.
    assert set(ids()) == {ready, uploading, submitted, failed}
    assert set(ids(tab="all")) == {ready, uploading, submitted, failed}
    assert ids(review_status="discarded") == [discarded]
    assert set(ids(tab="needs_action")) == {ready, failed}  # a submitted scan is done
    assert ids(tab="in_progress") == [uploading]
    assert ids(tab="submitted") == [submitted]
    assert ids(tab="all", q="SN-77") == [submitted]  # the submitted values
    assert len(ids(q="bin 14")) == 4  # the location
    assert ids(q="nothing-like-this") == []

    page = api.get("/me/scans", TARA, params={"bu_id": unit["bu"], "limit": 1}).json()
    item = page["items"][0]
    assert set(item) == {
        "scan_id",
        "record_no",
        "equipment_type_name",
        "location_path",
        "processing_status",
        "review_status",
        "attempts_used",
        "retake_of_scan_id",
        "updated_at",
        "captured_at",
        "thumbnail_url",
    }
    # Each scan carries its own capture time (from the phone), and the list is not the place
    # that changes it: updated_at moves on every status change, captured_at never does.
    every = api.get("/me/scans", TARA, params={"bu_id": unit["bu"], "limit": 100}).json()["items"]
    assert all(s["captured_at"] for s in every)
    second = api.get(
        "/me/scans",
        TARA,
        params={"bu_id": unit["bu"], "limit": 1, "cursor": page["page"]["next_cursor"]},
    ).json()
    assert second["items"][0]["scan_id"] != item["scan_id"]
    _problem(api.get("/me/scans", BO), 403, "forbidden")  # not a technician


def test_history_tells_the_scans_story_and_where_it_is_now(
    api: Api, owner_sql: Any, unit: dict[str, str], uploads: dict[str, bytes]
) -> None:
    """Contract 3.16: oldest first, the same facts for the technician and the admin."""
    sid = _ready(api, owner_sql, unit)
    first = api.get(f"/scans/{sid}/history", TARA).json()
    assert [e["kind"] for e in first["events"]] == ["captured", "read"]
    assert first["events"][0]["title"] == "Scanned by you"
    assert first["now"]["needs_technician"] is True  # waiting for the technician to check

    sent = _submit(
        api, sid, [{"field_key": "serial", "verification_state": "corrected", "value": "SN-1"}]
    )
    assert sent.status_code == 201, sent.text
    after = api.get(f"/scans/{sid}/history", TARA).json()
    assert [e["kind"] for e in after["events"]] == ["captured", "read", "submitted"]
    assert after["events"][-1]["title"] == "Submitted by you"
    assert after["events"][-1]["detail"] == "1 corrected"
    assert after["now"] == {
        "text": "Submitted. Nothing more to do.",
        "since": after["events"][-1]["at"],
        "needs_technician": False,
    }
    edited = api.post(
        f"/scans/{sid}/edits",
        ERIN,
        headers=_key(),
        json={"revision_no": 1, "fields": [{"field_key": "serial", "value": "SN-2"}]},
    )
    assert edited.status_code == 201, edited.text
    erin = owner_sql("SELECT full_name FROM app_user WHERE id = %s", (ERIN,))[0][0]
    last = api.get(f"/scans/{sid}/history", TARA).json()["events"][-1]
    assert (last["kind"], last["title"]) == ("edited", f"Edited by {erin}")
    assert last["detail"] == "Serial: SN-1 → SN-2"
    as_admin = api.get(f"/scans/{sid}/history", ERIN).json()  # the admin sees the same events
    # An edit does not change when the technician submitted it.
    assert as_admin["now"]["since"] == after["now"]["since"]
    assert [e["kind"] for e in as_admin["events"]] == ["captured", "read", "submitted", "edited"]
    assert as_admin["events"][-1]["title"] == "Edited by you"
    assert "you" not in as_admin["events"][0]["title"]
    _problem(api.get(f"/scans/{sid}/history", DANA), 403, "forbidden")  # another technician
