"""Auto schema selection (experiment build, Nov 2026): equipment types the selection needs.
Local and test databases only.

1. Every unit gets a published "Other equipment" type (the catch-all): scans start as it and
   stay as it when no type fits. Manufacturer, Model, Serial number, Equipment description,
   Manufacture date.
2. Optional --catalog FILE: also publish the types in that JSON file (for example the
   experiment's mock schemas, experiment/catalog/mock_schemas.json) in every unit, or only
   in --unit NAME. Types that already exist by name are left alone.

    PIXOREX_MIGRATIONS_DATABASE_URL=postgresql://pixorex_owner:local-only@localhost:5433/pixorex \\
        uv run python scripts/seed_type_selection.py [--catalog FILE] [--unit "Plant 04"]

Publishing binds the newest prompt version, as the app's publish does. --locations also
publishes a small location tree (Facility > Building > Area) in units whose draft is empty.
"""

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

OTHER = {
    "name": "Other equipment",
    "fields": [
        {
            "field_key": "manufacturer",
            "label": "Manufacturer",
            "data_type": "text",
            "is_required": True,
            "is_unique_in_unit": False,
            "description": "The company that made the item, usually its name or logo at the top"
            " of the nameplate.",
        },
        {
            "field_key": "model",
            "label": "Model",
            "data_type": "text",
            "is_required": True,
            "is_unique_in_unit": False,
            "description": "The maker's model or catalogue number, often after a caption such as"
            " MODEL, TYPE or CAT. NO.",
        },
        {
            "field_key": "serial_number",
            "label": "Serial number",
            "data_type": "text",
            "is_required": True,
            "is_unique_in_unit": True,
            "description": "The unique serial number of this item, usually after a caption such"
            " as S/N, SER. NO. or SERIAL.",
        },
        {
            "field_key": "equipment_description",
            "label": "Equipment description",
            "data_type": "text",
            "is_required": True,
            "is_unique_in_unit": False,
            "description": "What the item is, in a few words, as the technician or the label"
            " describes it (for example the kind of machine and its main rating).",
        },
        {
            "field_key": "manufacture_date",
            "label": "Manufacture date",
            "data_type": "date",
            "is_required": False,
            "is_unique_in_unit": False,
            "description": "The date the item was made, after a caption such as MFG DATE, DATE or"
            " YEAR.",
        },
    ],
}


def publish(
    conn: psycopg.Connection[Any], unit: dict[str, Any], kind: dict[str, Any], prompt_id: Any
) -> bool:
    """Creates and publishes the type in the unit; False when the name is already taken."""
    taken = conn.execute(
        "SELECT 1 FROM equipment_type WHERE bu_id = %s AND lower(name) = lower(%s)",
        (unit["id"], kind["name"]),
    ).fetchone()
    if taken:
        return False
    # Fields first, then publish: a trigger freezes the fields of a published version.
    type_id = conn.execute(
        "INSERT INTO equipment_type (tenant_id, bu_id, process_id, name, created_via)"
        " VALUES (%s, %s, %s, %s, 'blank') RETURNING id",
        (unit["tenant_id"], unit["id"], unit["process_id"], kind["name"]),
    ).fetchone()["id"]
    version_id = conn.execute(
        "INSERT INTO equipment_type_version (tenant_id, equipment_type_id)"
        " VALUES (%s, %s) RETURNING id",
        (unit["tenant_id"], type_id),
    ).fetchone()["id"]
    for n, f in enumerate(kind["fields"], start=1):
        conn.execute(
            "INSERT INTO field_definition (tenant_id, type_version_id, field_key, label,"
            " data_type, options, is_required, sort_order, is_unique_in_unit,"
            " flag_below_confidence, origin, description)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'manual', %s)",
            (
                unit["tenant_id"],
                version_id,
                f["field_key"],
                f["label"],
                f["data_type"],
                Jsonb(f["options"]) if f.get("options") else None,
                bool(f.get("is_required")),
                n,
                bool(f.get("is_unique_in_unit")),
                f.get("flag_below_confidence", 0.85),
                f.get("description"),
            ),
        )
    conn.execute("UPDATE equipment_type SET status = 'published' WHERE id = %s", (type_id,))
    # Published by the unit's BU Admin, else an enterprise admin of the tenant.
    publisher = conn.execute(
        "SELECT user_id FROM user_unit_role WHERE tenant_id = %s AND removed_at IS NULL"
        " AND ((bu_id = %s AND role = 'bu_admin') OR role = 'enterprise_admin')"
        " ORDER BY (role = 'bu_admin') DESC LIMIT 1",
        (unit["tenant_id"], unit["id"]),
    ).fetchone()
    if publisher is None:
        raise SystemExit(f"{unit['name']} has no BU Admin or enterprise admin to publish as.")
    conn.execute(
        "UPDATE equipment_type_version SET published_at = now(), published_by = %s WHERE id = %s",
        (publisher["user_id"], version_id),
    )
    conn.execute(
        "INSERT INTO extraction_contract (tenant_id, type_version_id, prompt_version_id)"
        " VALUES (%s, %s, %s)",
        (unit["tenant_id"], version_id, prompt_id),
    )
    return True


LEVELS = ["Facility", "Building", "Area"]
TREE = {
    "Main site": {
        "Building A": ["Compressor room", "Pump house", "Utilities"],
        "Building B": ["Paint line", "Mixing room", "Warehouse"],
    }
}


def publish_locations(conn: psycopg.Connection[Any], unit: dict[str, Any]) -> str:
    """A small published tree (Facility > Building > Area) for a unit whose location draft is
    still empty, frozen as the app's publish does (nodes + tree_snapshot for the phone)."""
    version = conn.execute(
        "SELECT id, status FROM location_hierarchy_version WHERE bu_id = %s", (unit["id"],)
    ).fetchone()
    if version is None:
        return "no location draft"
    if version["status"] == "published":
        return "locations already published"
    if conn.execute(
        "SELECT 1 FROM location_node WHERE version_id = %s LIMIT 1", (version["id"],)
    ).fetchone():
        return "location draft not empty: publish it in the web app"
    ea = conn.execute(
        "SELECT user_id FROM user_unit_role WHERE tenant_id = %s AND role = 'enterprise_admin'"
        " AND removed_at IS NULL LIMIT 1",
        (unit["tenant_id"],),
    ).fetchone()
    if ea is None:
        return "no enterprise admin to publish as"
    levels = {}
    for order, name in enumerate(LEVELS, start=1):
        levels[name] = conn.execute(
            "INSERT INTO location_level_rule (tenant_id, version_id, level_name, level_order,"
            " requirement) VALUES (%s, %s, %s, %s, 'required') RETURNING id",
            (unit["tenant_id"], version["id"], name, order),
        ).fetchone()["id"]

    def add(name: str, level: str, parent: dict[str, Any] | None) -> dict[str, Any]:
        node_id = conn.execute("SELECT uuidv7() AS id").fetchone()["id"]
        path = f"{parent['path'] if parent else ''}/{node_id}"
        conn.execute(
            "INSERT INTO location_node (id, tenant_id, version_id, level_rule_id, parent_id,"
            " name, path) VALUES (%s, %s, %s, %s, %s, %s, %s)",
            (
                node_id,
                unit["tenant_id"],
                version["id"],
                levels[level],
                parent["node_id"] if parent else None,
                name,
                path,
            ),
        )
        return {
            "node_id": str(node_id),
            "level_id": str(levels[level]),
            "name": name,
            "path": path,
            "children": [],
        }

    roots = []
    for facility, buildings in TREE.items():
        top = add(facility, "Facility", None)
        for building, areas in buildings.items():
            mid = add(building, "Building", top)
            mid["children"] = [add(a, "Area", mid) for a in areas]
            top["children"].append(mid)
        roots.append(top)

    def snap(nodes: list[dict[str, Any]]) -> list[dict[str, Any]]:  # as services/locations.py
        return [
            {
                "node_id": n["node_id"],
                "level_id": n["level_id"],
                "name": n["name"],
                "children": snap(n["children"]),
            }
            for n in sorted(nodes, key=lambda x: x["name"].lower())
        ]

    conn.execute(
        "UPDATE location_hierarchy_version SET status = 'published', tree_snapshot = %s,"
        " published_by = %s, published_at = now() WHERE id = %s",
        (Jsonb({"nodes": snap(roots)}), ea["user_id"], version["id"]),
    )
    return "locations published (Main site > Building A/B > 6 areas)"


def main() -> None:
    if os.environ.get("PIXOREX_ENV") in ("staging", "production"):
        sys.exit("Local and test databases only.")
    ap = argparse.ArgumentParser()
    ap.add_argument("--catalog", type=Path, help="JSON list of types to publish as well")
    ap.add_argument("--unit", help="only units whose name starts with this")
    ap.add_argument(
        "--locations", action="store_true", help="also publish a small location tree if empty"
    )
    args = ap.parse_args()
    url = os.environ.get("PIXOREX_MIGRATIONS_DATABASE_URL")
    if not url:
        sys.exit("Set PIXOREX_MIGRATIONS_DATABASE_URL (the owner role).")
    extra: list[dict[str, Any]] = []
    if args.catalog:
        extra = [
            k
            for k in json.loads(args.catalog.read_text(encoding="utf-8"))
            if k["name"].casefold() != OTHER["name"].casefold()
        ]
    with psycopg.connect(url, row_factory=dict_row) as conn:  # one transaction: all or nothing
        prompt = conn.execute(
            "SELECT id FROM prompt_version ORDER BY created_at DESC LIMIT 1"
        ).fetchone()
        if prompt is None:
            sys.exit("No prompt version yet: run scripts/seed_synthetic.py first.")
        units = conn.execute(
            "SELECT bu.id, bu.tenant_id, bu.name, p.id AS process_id FROM business_unit bu"
            " JOIN business_process p ON p.bu_id = bu.id AND p.is_default"
            " WHERE %(unit)s::text IS NULL OR bu.name LIKE %(unit)s || '%%'",
            {"unit": args.unit},
        ).fetchall()
        for unit in units:
            made = [k["name"] for k in [OTHER, *extra] if publish(conn, unit, k, prompt["id"])]
            print(f"{unit['name']}: published {', '.join(made) if made else 'nothing new'}")
            if args.locations:
                print(f"{unit['name']}: {publish_locations(conn, unit)}")


if __name__ == "__main__":
    main()
