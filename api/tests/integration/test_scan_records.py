"""Contracts 3.4, 3.5, 3.18 against PostgreSQL: the admins' scan list, one scan, and edits."""

import uuid
from typing import Any
from urllib.parse import parse_qs, urlparse

from pydantic import SecretStr

from app.core.storage import StorageConfig
from tests.integration.conftest import Api
from tests.integration.helpers import BO, DANA, ERIN, TARA
from tests.integration.scans import submitted_scan
from tests.integration.test_s2_identity import P04, P05


def _key() -> dict[str, str]:
    return {"Idempotency-Key": str(uuid.uuid4())}


def _problem(response: Any, status: int, code: str) -> None:
    assert response.status_code == status, response.text
    assert response.json()["type"] == f"/problems/{code}"


def _edit(api: Api, user: str, scan_id: str, revision_no: int = 1, **fields: str | None) -> Any:
    return api.post(
        f"/scans/{scan_id}/edits",
        user,
        headers=_key(),
        json={
            "revision_no": revision_no,
            "fields": [{"field_key": k, "value": v} for k, v in fields.items()],
        },
    )


def _list(api: Api, user: str, query: str = "") -> list[dict[str, Any]]:
    response = api.get(f"/scans?limit=100{query}", user)
    assert response.status_code == 200, response.text
    items: list[dict[str, Any]] = response.json()["items"]
    return items


# --- 3.18 the list ----------------------------------------------------------------------------


def test_admins_list_scans_of_their_units(api: Api, owner_sql: Any) -> None:
    """GIVEN a submitted scan of Plant 04 WHEN admins list scans THEN the EA and its BU Admin
    find it; another unit's BU Admin doesn't; a technician has no list."""
    scan = submitted_scan(owner_sql, TARA)
    for user in (ERIN, BO):
        row = _list(api, user, f"&q={scan['record_no']}")[0]
        assert (row["scan_id"], row["bu_id"], row["review_status"]) == (
            scan["scan_id"],
            P04,
            "submitted",
        )
        assert row["submitted_at"] and (row["edited_by_name"], row["edited_at"]) == (None, None)
    # Dana runs Plant 05 and is only a technician in Plant 04 (RLS would show both).
    assert _list(api, DANA, f"&q={scan['record_no']}") == []
    _problem(api.get(f"/scans?bu_id={P05}", BO), 403, "forbidden")
    _problem(api.get("/scans", TARA), 403, "forbidden")


def test_the_list_filters_searches_and_sorts(api: Api, owner_sql: Any) -> None:
    old = submitted_scan(owner_sql, TARA, hours_ago=30)
    new = submitted_scan(owner_sql, TARA)
    unsent = submitted_scan(owner_sql, TARA)
    owner_sql("UPDATE scan SET review_status = NULL WHERE id = %s", (unsent["scan_id"],))
    mine = {s["scan_id"] for s in (old, new, unsent)}

    def ids(query: str) -> list[str]:
        return [i["scan_id"] for i in _list(api, BO, query) if i["scan_id"] in mine]

    assert ids("&review_status=submitted") == [new["scan_id"], old["scan_id"]]
    assert ids("&review_status=submitted&sort=oldest_first") == [old["scan_id"], new["scan_id"]]
    assert ids("&review_status=not_submitted") == [unsent["scan_id"]]
    assert set(ids("&review_status=not_submitted&review_status=submitted")) == mine
    assert set(ids(f"&captured_by={TARA}")) == mine and ids(f"&captured_by={DANA}") == []
    no = new["record_no"]
    spaced = f"{no[:3]}%20{no[3:6]}%20{no[6:9]}%20{no[9:]}"  # as the screens show it
    assert ids(f"&q={spaced}") == [new["scan_id"]]
    assert set(ids("&q=SN-1023")) == mine  # a value of the current revision
    _problem(api.get("/scans?review_status=approved", BO), 400, "validation")  # gone
    _problem(api.get("/scans?from=2026-10-10&to=2026-10-01", BO), 400, "validation")
    for sort in ("oldest_first", "newest_first"):
        one = api.get(f"/scans?limit=1&sort={sort}", BO).json()
        two = api.get(f"/scans?limit=1&sort={sort}&cursor={one['page']['next_cursor']}", BO).json()
        first, second = one["items"][0]["captured_at"], two["items"][0]["captured_at"]
        assert first <= second if sort == "oldest_first" else first >= second


# --- 3.4 one scan / 3.5 edit --------------------------------------------------------------------


def test_an_admin_edit_is_a_new_revision_with_an_audit_row(api: Api, owner_sql: Any) -> None:
    """GIVEN a submitted scan WHEN its BU Admin corrects the voltage THEN that is the value
    everywhere, the technician's revision is unchanged, and the edit is audited."""
    sid = submitted_scan(owner_sql, TARA)["scan_id"]
    before = api.get(f"/scans/{sid}/record", BO).json()
    assert (before["revision_no"], before["review_status"]) == (1, "submitted")
    by_key = {f["field_key"]: f for f in before["fields"]}
    serial = by_key["serial_number"]
    assert (serial["ai_value"], serial["value"], serial["verification_state"]) == (
        "SN-1O23",
        "SN-1023",
        "corrected",
    )

    done = _edit(api, BO, sid, voltage=" 460 ", phase="3")
    assert done.status_code == 201, done.text
    assert {k: v for k, v in done.json().items() if k != "revision_id"} == {
        "revision_no": 2,
        "origin": "admin_edit",
        "empty_required_fields": [],
        "review_status": "submitted",
    }
    after = api.get(f"/scans/{sid}/record", BO).json()
    by_key = {f["field_key"]: f for f in after["fields"]}
    assert (by_key["voltage"]["ai_value"], by_key["voltage"]["value"]) == ("480", "460")
    assert (by_key["phase"]["value"], by_key["phase"]["unreadable_reason"]) == ("3", None)
    assert by_key["serial_number"]["value"] == "SN-1023"  # not sent: carried over
    kept = owner_sql(
        "SELECT revision_no, origin, submitted_by::text, values_json->>'voltage' FROM revision"
        " WHERE scan_id = %s ORDER BY revision_no",
        (sid,),
    )
    assert kept == [(1, "technician_review", TARA, "480"), (2, "admin_edit", BO, "460")]
    audited = owner_sql(
        "SELECT action, category, actor_user_id::text, summary FROM audit_log WHERE object_id = %s",
        (sid,),
    )
    assert audited == [
        ("scan.edited", "review", BO, f"Edited {after['record_no']}: Voltage, Phase")
    ]
    row = _list(api, ERIN, f"&q={after['record_no']}")[0]
    assert row["edited_by_name"] == "Bo Plant04" and row["edited_at"] > row["submitted_at"]


def test_who_may_edit_and_when(api: Api, owner_sql: Any) -> None:
    sid = submitted_scan(owner_sql, TARA)["scan_id"]
    for user in (TARA, DANA):  # its technician; an admin of another unit
        _problem(_edit(api, user, sid, voltage="1"), 403, "forbidden")
        _problem(api.get(f"/scans/{sid}/record", user), 403, "forbidden")
    _problem(_edit(api, BO, str(uuid.uuid4()), voltage="1"), 404, "not-found")
    _problem(_edit(api, BO, sid, nope="1"), 400, "validation")
    _problem(_edit(api, BO, sid, voltage="480"), 400, "validation")  # nothing changed
    assert _edit(api, ERIN, sid, voltage="460").status_code == 201  # the EA, any unit
    _problem(_edit(api, BO, sid, voltage="470"), 409, "invalid-state")  # Bo saw revision 1
    assert _edit(api, BO, sid, 2, voltage="470").status_code == 201
    for status in (None, "closed", "discarded"):
        owner_sql("UPDATE scan SET review_status = %s WHERE id = %s", (status, sid))
        _problem(_edit(api, BO, sid, 3, voltage="1"), 409, "invalid-state")


def test_an_edit_lists_emptied_required_fields_and_never_empties_the_count_field(
    api: Api, owner_sql: Any
) -> None:
    sid = submitted_scan(owner_sql, TARA)["scan_id"]
    field = "SELECT id, type_version_id FROM field_definition WHERE field_key = 'serial_number'"
    serial, version = next(
        r
        for r in owner_sql(field + " AND label = 'Serial number'")
        if owner_sql(
            "SELECT 1 FROM scan s JOIN extraction_contract c ON c.id = s.contract_id"
            " WHERE s.id = %s AND c.type_version_id = %s",
            (sid, r[1]),
        )
    )
    published = "SELECT published_at, published_by FROM equipment_type_version WHERE id = %s"
    when, by = owner_sql(published, (version,))[0]

    def count_by_serial(on: bool) -> None:
        release = "UPDATE equipment_type_version SET published_at = %s, published_by = %s"
        owner_sql(release + " WHERE id = %s", (None, None, version))
        owner_sql("UPDATE field_definition SET is_primary_key = %s WHERE id = %s", (on, serial))
        owner_sql(release + " WHERE id = %s", (when, by, version))

    count_by_serial(True)
    try:
        refused = _edit(api, BO, sid, serial_number=" ")
        _problem(refused, 409, "count-field-empty")
        assert refused.json()["fields"] == ["Serial number"]
    finally:
        count_by_serial(False)  # the type is shared by the other tests
    emptied = _edit(api, BO, sid, serial_number=None)
    assert emptied.status_code == 201, emptied.text
    assert emptied.json()["empty_required_fields"] == ["serial_number"]


def test_photos_get_15_minute_links_only_for_admins(api: Api, owner_sql: Any) -> None:
    scan = submitted_scan(owner_sql, TARA)
    key = f"photos/{scan['scan_id']}/1.jpg"
    owner_sql(
        "INSERT INTO scan_photo (tenant_id, scan_id, photo_no, object_key, sha256)"
        " SELECT tenant_id, id, 1, %s, repeat('a', 64) FROM scan WHERE id = %s",
        (key, scan["scan_id"]),
    )
    path = f"/scans/{scan['scan_id']}/record"
    assert "url" not in api.get(path, BO).json()["photos"][0]  # no storage set up
    api.client.app.state.storage = StorageConfig(  # type: ignore[attr-defined]
        internal_url="http://minio:9000",
        public_url="http://localhost:9000",
        access_key="k",
        secret_key=SecretStr("s"),
        bucket="pixorex",
    )
    photo = api.get(path, BO).json()["photos"][0]
    link = urlparse(photo["url"])
    assert (photo["photo_no"], link.netloc, link.path) == (1, "localhost:9000", f"/pixorex/{key}")
    assert parse_qs(link.query)["X-Amz-Expires"] == ["900"]
    assert api.get(path, TARA).status_code == 403  # a technician: no link


# --- unit cards ---------------------------------------------------------------------------------


def test_unit_cards_show_technicians_scans_this_month_and_vacancy(api: Api, owner_sql: Any) -> None:
    def card(bu: str) -> dict[str, Any]:
        units = api.get("/business-units?limit=100", ERIN).json()["items"]
        return next(u for u in units if u["bu_id"] == bu)

    before = card(P04)
    submitted_scan(owner_sql, TARA)
    after = card(P04)
    assert after["scans_this_month"] == before["scans_this_month"] + 1
    technicians = owner_sql(
        "SELECT count(*) FROM user_unit_role WHERE bu_id = %s AND role = 'field_technician'"
        " AND removed_at IS NULL",
        (P04,),
    )[0][0]
    assert after["technician_count"] == technicians >= 1
    assert (after["vacant_since"], after["previous_bu_admin"]) == (None, None)

    unit = api.post(
        "/business-units",
        ERIN,
        headers=_key(),
        json={
            "name": f"Plant {uuid.uuid4().hex[:6]}",
            "facility_name": "X",
            "bu_admin": {"invite_email": f"{uuid.uuid4().hex[:6]}@example.com"},
        },
    ).json()["bu_id"]
    fresh = card(unit)
    assert fresh["vacant_since"] and fresh["previous_bu_admin"] is None
    assert (fresh["technician_count"], fresh["scans_this_month"]) == (0, 0)
    # Its last BU Admin left on 4 Oct: the card says since when, and who.
    owner_sql(
        "INSERT INTO user_unit_role (tenant_id, user_id, bu_id, role, removed_at)"
        " SELECT tenant_id, %s, %s, 'bu_admin', '2026-10-04T09:30:00Z' FROM business_unit"
        " WHERE id = %s",
        (DANA, unit, unit),
    )
    left = card(unit)
    assert left["vacant_since"].startswith("2026-10-04T09:30:00")
    assert left["previous_bu_admin"]["user_id"] == DANA
