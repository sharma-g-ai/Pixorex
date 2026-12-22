"""Contracts 3.29-3.31 against PostgreSQL: scans counted by their type's count field."""

import base64
import json
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from tests.integration.conftest import Api
from tests.integration.helpers import BO, DANA, ERIN, TARA, TENANT_A
from tests.integration.scans import P04, submitted_scan
from tests.integration.test_s2_identity import P05


class Store:
    """A published type of Plant 04 counted by one field, two racks, and scans put in them."""

    def __init__(self, sql: Any, data_type: str = "text"):
        self.sql = sql
        self.type_id, version, contract = (str(uuid.uuid4()) for _ in range(3))
        self.version, self.contract = version, contract
        first = submitted_scan(sql, TARA)  # makes the unit's level, its place and a prompt
        self.process, node, self.prompt = sql(
            "SELECT s.process_id, s.location_node_id, c.prompt_version_id FROM scan s"
            " JOIN extraction_contract c ON c.id = s.contract_id WHERE s.id = %s",
            (first["scan_id"],),
        )[0]
        self.site = str(node)
        self.rack = self._place("Rack 1", self.site)
        self.bin = self._place("Bin 9", self.rack)
        sql(
            "INSERT INTO equipment_type (id, tenant_id, bu_id, process_id, name, created_via)"
            " VALUES (%s, %s, %s, %s, %s, 'blank')",
            (self.type_id, TENANT_A, P04, self.process, f"Paint {self.type_id[:8]}"),
        )
        sql(
            "INSERT INTO equipment_type_version (id, tenant_id, equipment_type_id)"
            " VALUES (%s, %s, %s)",
            (version, TENANT_A, self.type_id),
        )
        fields = [("product", "text", False), ("batch", data_type, True), ("size", "text", False)]
        for order, (key, kind, counted) in enumerate(fields, start=1):
            sql(
                "INSERT INTO field_definition (tenant_id, type_version_id, field_key, label,"
                " data_type, is_required, is_primary_key, sort_order)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
                (TENANT_A, version, key, key.title(), kind, counted, counted, order),
            )
        sql(
            "UPDATE equipment_type_version SET published_by = %s, published_at = now()"
            " WHERE id = %s",
            (BO, version),
        )
        sql("UPDATE equipment_type SET status = 'published' WHERE id = %s", (self.type_id,))
        sql(
            "INSERT INTO extraction_contract (id, tenant_id, type_version_id, prompt_version_id)"
            " VALUES (%s, %s, %s, %s)",
            (contract, TENANT_A, version, self.prompt),
        )

    def _place(self, name: str, parent: str) -> str:
        node = str(uuid.uuid4())
        self.sql(
            "INSERT INTO location_node (id, tenant_id, version_id, level_rule_id, parent_id, name,"
            " path) SELECT %s, tenant_id, version_id, level_rule_id, id, %s, path || '/' || %s"
            " FROM location_node WHERE id = %s",
            (node, f"{name} {node[:6]}", node, parent),
        )
        return node

    def scan(
        self,
        batch: str,
        *,
        days_ago: int = 0,
        place: str | None = None,
        status: str | None = "submitted",
        **values: str,
    ) -> str:
        scan = submitted_scan(self.sql, TARA)["scan_id"]
        node = place or self.site
        self.sql(
            "UPDATE scan SET equipment_type_id = %s, contract_id = %s, location_node_id = %s,"
            " location_path_snapshot = (SELECT name FROM location_node WHERE id = %s),"
            " review_status = %s, captured_at = %s WHERE id = %s",
            (
                self.type_id,
                self.contract,
                node,
                node,
                status,
                datetime.now(UTC) - timedelta(days=days_ago),
                scan,
            ),
        )
        self.revise(scan, batch, revision_no=2, **values)
        return scan

    def revise(self, scan: str, batch: str, *, revision_no: int, **values: str) -> None:
        self.sql(
            "INSERT INTO revision (tenant_id, scan_id, revision_no, origin, values_json,"
            " empty_required_fields, submitted_by) VALUES (%s, %s, %s, 'admin_edit', %s::jsonb,"
            " '{}', %s)",
            (TENANT_A, scan, revision_no, json.dumps({"batch": batch, **values}), BO),
        )


@pytest.fixture
def store(api: Api, owner_sql: Any) -> Store:
    return Store(owner_sql)


@pytest.fixture
def inventory(api: Api, store: Store) -> Callable[..., dict[str, Any]]:
    def get(query: str = "", user: str = BO) -> dict[str, Any]:
        response = api.get(
            f"/business-units/{P04}/inventory?equipment_type_id={store.type_id}{query}", user
        )
        assert response.status_code == 200, response.text
        body: dict[str, Any] = response.json()
        return body

    return get


def _problem(response: Any, status: int, code: str) -> None:
    assert response.status_code == status, response.text
    assert response.json()["type"] == f"/problems/{code}"


def _counts(body: dict[str, Any]) -> list[tuple[str, int]]:
    return [(i["value"], i["count"]) for i in body["items"]]


def test_scans_of_one_batch_count_together(store: Store, inventory: Any) -> None:
    """GIVEN scans of two batches, one written carelessly WHEN an admin opens Inventory THEN each
    batch is one line with its count, its places and the latest scan's details."""
    store.scan("B-1023", days_ago=3, product="Primer", size="4 L")
    store.scan("B-1023", days_ago=2, product="primer ", size="10 L", place=store.rack)
    store.scan(" b- 1023", days_ago=1, product="Primer", size="20 L", place=store.rack)
    store.scan("B-7", product="Thinner")
    body = inventory()
    assert _counts(body) == [("B-1023", 3), ("B-7", 1)]
    assert (body["values_total"], body["scans_total"], body["not_submitted"]) == (2, 4, 0)
    assert body["columns"] == [
        {"field_key": "product", "label": "Product"},
        {"field_key": "size", "label": "Size"},
    ]
    first = body["items"][0]
    assert first["also_written"] == ["b- 1023"]
    assert first["details"] == {"product": "Primer", "size": "20 L"}
    assert first["varies"] == ["size"]  # "primer " is the same product
    assert [p["count"] for p in first["places"]] == [2, 1]
    assert body["items"][1]["details"] == {"product": "Thinner", "size": None}
    assert body["types"][0] == {
        "equipment_type_id": store.type_id,
        "name": f"Paint {store.type_id[:8]}",
        "count_field_label": "Batch",
    }
    assert inventory(user=ERIN)["items"] == body["items"]


def test_a_blank_on_the_latest_scan_keeps_the_value_the_others_have(
    store: Store, inventory: Any
) -> None:
    store.scan("B-7", days_ago=2, product="Enamel", size="1 L")
    store.scan("B-7", days_ago=1, product="Gloss")
    store.scan("B-7", product=" ")
    (line,) = inventory()["items"]
    assert line["details"] == {"product": "Gloss", "size": "1 L"}
    assert line["varies"] == ["product"]


def test_only_submitted_scans_count_by_their_current_value(store: Store, inventory: Any) -> None:
    for status in (None, "closed", "discarded"):
        store.scan("B-1", status=status)
    edited = store.scan("B-1")
    assert (_counts(inventory()), inventory()["not_submitted"]) == ([("B-1", 1)], 1)
    store.revise(edited, "B-2", revision_no=3)
    assert _counts(inventory()) == [("B-2", 1)]


def test_a_number_field_ignores_trailing_zeros(api: Api, owner_sql: Any) -> None:
    store = Store(owner_sql, data_type="number")
    for value in ("17", "17", "17.0", "1.7", "n/a"):
        store.scan(value)
    url = f"/business-units/{P04}/inventory?equipment_type_id={store.type_id}"
    assert _counts(api.get(url, BO).json()) == [("17", 3), ("1.7", 1), ("n/a", 1)]


def test_the_filters_narrow_the_counts_and_the_scans_behind_them(
    api: Api, store: Store, inventory: Any
) -> None:
    old = store.scan("B-1", days_ago=10, product="Red 100% matt")
    near = store.scan("b-1", days_ago=1, place=store.bin)
    store.scan("B-2", place=store.rack)
    since = (datetime.now(UTC) - timedelta(days=4)).date()
    assert _counts(inventory(f"&location_node_id={store.rack}")) == [("b-1", 1), ("B-2", 1)]
    assert _counts(inventory(f"&location_node_id={store.bin}")) == [("b-1", 1)]
    assert _counts(inventory(f"&from={since}")) == [("b-1", 1), ("B-2", 1)]
    assert _counts(inventory(f"&to={since}")) == [("B-1", 1)]
    assert [n for _, n in _counts(inventory("&q=b-%201"))] == [2]
    assert [n for _, n in _counts(inventory("&q=100%25"))] == [2]  # the whole batch, not one scan
    nothing = inventory("&q=zzz")
    assert (nothing["items"], nothing["values_total"], nothing["scans_total"]) == ([], 0, 0)

    def behind(query: str = "") -> list[str]:
        response = api.get(
            f"/business-units/{P04}/inventory/scans?equipment_type_id={store.type_id}"
            f"&value=B-1{query}",
            BO,
        )
        assert response.status_code == 200, response.text
        return [s["scan_id"] for s in response.json()["items"]]

    assert behind() == [near, old]
    assert behind(f"&location_node_id={store.rack}") == behind(f"&from={since}") == [near]


def test_both_lists_page_without_gaps_or_repeats(api: Api, store: Store, inventory: Any) -> None:
    for batch, times in (("A", 1), ("B", 2), ("C", 1), ("D", 1)):
        for day in range(times):
            store.scan(batch, days_ago=day)

    def walk(read: Callable[[str], dict[str, Any]], key: str) -> list[str]:
        seen, cursor = [], ""
        while cursor is not None:
            body = read(f"&limit=1{cursor and f'&cursor={cursor}'}")
            seen += [i[key] for i in body["items"]]
            cursor = body["page"]["next_cursor"]
        return seen

    assert walk(inventory, "value") == ["B", "A", "C", "D"]
    url = f"/business-units/{P04}/inventory/scans?equipment_type_id={store.type_id}&value=b"
    scans = walk(lambda q: dict(api.get(url + q, BO).json()), "scan_id")
    assert len(scans) == len(set(scans)) == 2


def test_who_sees_inventory(api: Api, store: Store) -> None:
    """The EA any unit, a BU Admin only the units they run, a technician none."""
    store.scan("B-1")
    for path in ("inventory", "inventory/scans?value=B-1"):
        _problem(api.get(f"/business-units/{P04}/{path}", TARA), 403, "forbidden")
        _problem(api.get(f"/business-units/{P05}/{path}", BO), 403, "forbidden")
        # Dana is only a technician in Plant 04.
        _problem(api.get(f"/business-units/{P04}/{path}", DANA), 403, "forbidden")
        _problem(api.get(f"/business-units/{uuid.uuid4()}/{path}", ERIN), 404, "not-found")
    url = f"/business-units/{P04}/inventory"
    _problem(api.get(f"{url}?equipment_type_id={uuid.uuid4()}", BO), 404, "not-found")
    _problem(api.get(f"{url}?location_node_id={uuid.uuid4()}", BO), 404, "not-found")
    _problem(api.get(f"{url}?from=2026-10-10&to=2026-10-01", BO), 400, "validation")
    _problem(api.get(f"{url}?cursor=nope", BO), 400, "bad-request")


def test_a_unit_without_a_count_field_says_so(api: Api) -> None:
    body = api.get(f"/business-units/{P05}/inventory", ERIN).json()
    assert (body["types"], body["equipment_type_id"], body["items"]) == ([], None, [])


def test_values_already_used_are_offered_most_used_first(api: Api, store: Store) -> None:
    """GIVEN batches already counted WHEN the technician types THEN the matching ones come back
    once each, also in another spelling; scans not submitted are left out."""
    for batch in ("B-20", "B-1023", "b-1023", "B-1023"):
        store.scan(batch)
    store.scan("B-999", status=None)
    url = f"/equipment-types/{store.type_id}/count-values"

    def offered(query: str = "", user: str = TARA) -> list[tuple[str, int]]:
        response = api.get(f"{url}{query}", user)
        assert response.status_code == 200, response.text
        return [(i["value"], i["count"]) for i in response.json()["items"]]

    for user in (TARA, BO, ERIN):
        assert offered(user=user) == [("B-1023", 3), ("B-20", 1)]
    assert offered("?q=b-%202") == [("B-20", 1)]
    assert offered("?limit=1") == [("B-1023", 3)]
    assert offered("?q=zz") == []
    _problem(api.get(f"/equipment-types/{uuid.uuid4()}/count-values", TARA), 404, "not-found")


SORTED = {
    "count_desc": ["B", "A", "C", "d", "E"],
    "count_asc": ["A", "C", "d", "E", "B"],
    "last_scanned_desc": ["B", "C", "E", "A", "d"],
    "last_scanned_asc": ["d", "A", "C", "E", "B"],
    "value_asc": ["A", "B", "C", "d", "E"],
    "value_desc": ["E", "d", "C", "B", "A"],
}


@pytest.fixture
def sortable(store: Store) -> Store:
    """B twice (newest), A, C and E once, d once and oldest; C and E scanned at the same moment,
    so the time sorts must break that tie by value too."""
    store.scan("A", days_ago=5)
    store.scan("B", days_ago=3)
    store.scan("B")
    c = store.scan("C", days_ago=1)
    e = store.scan("E", days_ago=2)
    store.scan("d", days_ago=7)
    store.sql(
        "UPDATE scan SET captured_at = (SELECT captured_at FROM scan WHERE id = %s) WHERE id = %s",
        (c, e),
    )
    return store


@pytest.mark.parametrize("sort", list(SORTED))
def test_every_sort_orders_the_values_and_pages_without_gaps(
    sortable: Store, inventory: Any, sort: str
) -> None:
    """GIVEN batches with different counts and scan times WHEN an admin sorts by count, last
    scan or value, either way THEN the list is in that order, page by page alike."""
    whole = inventory(f"&sort={sort}")
    assert [i["value"] for i in whole["items"]] == SORTED[sort]
    assert (whole["values_total"], whole["scans_total"]) == (5, 6)
    for size in (1, 2):
        seen, cursor = [], ""
        while cursor is not None:
            body = inventory(f"&sort={sort}&limit={size}{cursor and f'&cursor={cursor}'}")
            assert len(body["items"]) <= size
            seen += [i["value"] for i in body["items"]]
            cursor = body["page"]["next_cursor"]
        assert seen == SORTED[sort]


def test_the_default_sort_is_the_biggest_count_first(sortable: Store, inventory: Any) -> None:
    assert [i["value"] for i in inventory()["items"]] == SORTED["count_desc"]


def test_a_sort_keeps_the_filters(sortable: Store, inventory: Any) -> None:
    since = (datetime.now(UTC) - timedelta(days=4)).date()
    body = inventory(f"&sort=value_desc&from={since}")
    assert [i["value"] for i in body["items"]] == ["E", "C", "B"]
    assert body["scans_total"] == 4  # B's older scan is before the start, so B counts 1
    assert [i["value"] for i in inventory("&sort=count_asc&q=b")["items"]] == ["B"]


def test_a_cursor_only_works_for_its_own_sort(api: Api, sortable: Store, inventory: Any) -> None:
    url = f"/business-units/{P04}/inventory?equipment_type_id={sortable.type_id}"
    by_count = inventory("&sort=count_desc&limit=1")["page"]["next_cursor"]
    by_time = inventory("&sort=last_scanned_desc&limit=1")["page"]["next_cursor"]
    _problem(api.get(f"{url}&sort=value_asc&cursor={by_count}", BO), 400, "bad-request")
    _problem(api.get(f"{url}&sort=count_desc&cursor={by_time}", BO), 400, "bad-request")
    forged = {
        "count_desc": ["count_desc", "many", "A"],
        "last_scanned_asc": ["last_scanned_asc", "yesterday", "A"],
    }
    for sort, parts in forged.items():
        cursor = base64.urlsafe_b64encode(json.dumps(parts).encode()).decode()
        _problem(api.get(f"{url}&sort={sort}&cursor={cursor}", BO), 400, "bad-request")
    _problem(api.get(f"{url}&sort=price", BO), 400, "validation")
