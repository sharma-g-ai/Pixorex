"""A unit for testing the Paint can schema end to end. Local database only.

Creates, in the Demo Coatings tenant:
  unit        "Paint Test Plant" with its Default process
  locations   Vizag Paint Store > Store-A (Rack-01, Rack-02) / Store-B (Rack-01), published
  BU Admin    paint.admin@demo.local   (web dashboard)
  technician  paint.tech@demo.local    (mobile app)
  type        "Paint can" (scripts/schema_test/paint_can_schema.json), the unit's only type

The two people exist only in the database after this script; give them Keycloak logins with
the same ids (username = app_user id, attributes app_user_id and tenant_id), as
keycloak/scripts/kc-seed-technicians.ps1 does. Codes arrive in Mailpit.

Run after migrations, as the owner role (from the api folder):
    PIXOREX_MIGRATIONS_DATABASE_URL=postgresql://pixorex_owner:local-only@localhost:5433/pixorex \\
        .venv/Scripts/python scripts/seed_paint_test_unit.py
Safe to run twice: rows that already exist are left alone.
"""

import asyncio
import json
import os
import sys
import uuid

import psycopg
from psycopg.rows import dict_row

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))  # the api folder

from app.repositories import locations as loc_repo
from app.services import locations as loc_service

sys.path.insert(0, os.path.dirname(__file__))
import seed_paint_can

TENANT = uuid.UUID("7e1d2c3b-0000-4000-8000-00000000a001")  # Demo Coatings
UNIT = "Paint Test Plant"
FACILITY = "Vizag Paint Store"
ADMIN = (uuid.UUID("7e1d2c3b-0000-4000-8000-000000000040"), "Paula Paint", "paint.admin@demo.local")
TECH = (uuid.UUID("7e1d2c3b-0000-4000-8000-000000000041"), "Ravi Paint", "paint.tech@demo.local")
LEVELS = ["Site", "Store", "Rack"]
TREE = {"Store-A": ["Rack-01", "Rack-02"], "Store-B": ["Rack-01"]}


def _id(name: str) -> uuid.UUID:
    return uuid.uuid5(uuid.NAMESPACE_URL, f"pixorex-seed/paint-test/{name}")


async def seed(url: str) -> None:
    bu = _id("unit")
    async with await psycopg.AsyncConnection.connect(url, row_factory=dict_row) as conn:
        await conn.execute(
            "INSERT INTO business_unit (id, tenant_id, name, facility_name, status)"
            " VALUES (%s, %s, %s, %s, 'active') ON CONFLICT (id) DO NOTHING",
            (bu, TENANT, UNIT, FACILITY),
        )
        await conn.execute(
            "INSERT INTO business_process (id, tenant_id, bu_id, name, is_default)"
            " VALUES (%s, %s, %s, 'Default', true) ON CONFLICT (id) DO NOTHING",
            (_id("process"), TENANT, bu),
        )
        for (user_id, name, email), role in ((ADMIN, "bu_admin"), (TECH, "field_technician")):
            await conn.execute(
                "INSERT INTO app_user (id, tenant_id, email, full_name, status, last_bu_id)"
                " VALUES (%s, %s, %s, %s, 'active', %s) ON CONFLICT (id) DO NOTHING",
                (user_id, TENANT, email, name, bu),
            )
            await conn.execute(
                "INSERT INTO user_unit_role (id, tenant_id, user_id, bu_id, role, is_primary)"
                " VALUES (%s, %s, %s, %s, %s, true) ON CONFLICT (id) DO NOTHING",
                (_id(f"role/{user_id}"), TENANT, user_id, bu, role),
            )

        version_id = _id("locations")
        await conn.execute(
            "INSERT INTO location_hierarchy_version (id, tenant_id, bu_id)"
            " VALUES (%s, %s, %s) ON CONFLICT (id) DO NOTHING",
            (version_id, TENANT, bu),
        )
        version = await loc_repo.version(conn, bu)  # type: ignore[arg-type]
        if version and version["status"] != "published":
            await loc_repo.save_levels(
                conn,  # type: ignore[arg-type]
                tenant_id=TENANT,
                version_id=version_id,
                wanted=[
                    {"level_id": None, "level_name": n, "requirement": "required"} for n in LEVELS
                ],
            )
            levels = await loc_repo.levels(conn, version_id)  # type: ignore[arg-type]
            site, store, rack = (lv["level_id"] for lv in levels)

            async def add(level: uuid.UUID, parent: dict | None, name: str) -> dict:
                return await loc_repo.add_node(
                    conn,  # type: ignore[arg-type]
                    tenant_id=TENANT,
                    version_id=version_id,
                    level_id=level,
                    parent=parent,
                    name=name,
                )

            top = await add(site, None, FACILITY)
            for store_name, racks in TREE.items():
                s = await add(store, top, store_name)
                for r in racks:
                    await add(rack, s, r)
            nodes = await loc_repo.nodes(conn, version_id)  # type: ignore[arg-type]
            await loc_repo.publish(
                conn,  # type: ignore[arg-type]
                version_id,
                json.dumps(loc_service._snapshot(nodes)),
                ADMIN[0],
            )
        await conn.commit()
    await seed_paint_can.seed(url, UNIT)
    print(f"{UNIT}: BU Admin {ADMIN[2]}, technician {TECH[2]}, locations published")


def main() -> None:
    if os.environ.get("PIXOREX_ENV") in ("staging", "production"):
        sys.exit("Refusing to seed: local and test databases only.")
    url = os.environ.get("PIXOREX_MIGRATIONS_DATABASE_URL")
    if not url:
        sys.exit("Set PIXOREX_MIGRATIONS_DATABASE_URL (the owner role).")
    # psycopg's async mode needs a selector loop on Windows.
    asyncio.run(seed(url), loop_factory=asyncio.SelectorEventLoop)


if __name__ == "__main__":
    main()
