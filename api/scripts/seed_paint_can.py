"""Publishes the general "Paint can" equipment type (schema general-2, 36 fields) in units.
Local database only.

Every scan of a unit takes its most recently published type, filled from the phone's ML Kit
text with the prompt measured in the paint can research (ai_proxy.fill_schema).

Run after migrations, as the owner role (from the api folder):
    PIXOREX_MIGRATIONS_DATABASE_URL=postgresql://pixorex_owner:local-only@localhost:5433/pixorex \\
        .venv/Scripts/python scripts/seed_paint_can.py --unit "PPG-Aerospace-Atlanta"
A unit that already has a "Paint can" type is left as it is.
"""

import argparse
import asyncio
import json
import os
import pathlib
import sys

import psycopg
from psycopg.rows import dict_row

sys.path.insert(0, str(pathlib.Path(__file__).parents[1]))  # the api folder


from app.services import equipment_types as types

SCHEMA = pathlib.Path(__file__).parent / "schema_test" / "paint_can_schema.json"
PAINT_CAN_TYPE = "Paint can"


def fields() -> list[types.FieldInput]:
    schema = json.loads(SCHEMA.read_text(encoding="utf-8"))
    return [
        types.FieldInput(
            label=f["label"],
            data_type=f["data_type"],
            options=f.get("choices"),
            is_required=False,
            description=f["description"],
        )
        for f in schema["fields"]
    ]


async def seed(url: str, unit: str) -> None:
    async with await psycopg.AsyncConnection.connect(url, row_factory=dict_row) as conn:
        cur = await conn.execute("SELECT id, tenant_id FROM business_unit WHERE name = %s", (unit,))
        bu = await cur.fetchone()
        if bu is None:
            raise SystemExit(f"No unit named {unit!r}")
        cur = await conn.execute(
            "SELECT 1 FROM equipment_type WHERE bu_id = %s AND lower(name) = lower(%s)",
            (bu["id"], PAINT_CAN_TYPE),
        )
        if await cur.fetchone():
            print(f"{unit}: a {PAINT_CAN_TYPE!r} type already exists, left as it is")
            return
        cur = await conn.execute(
            "SELECT user_id FROM user_unit_role WHERE bu_id = %s ORDER BY role LIMIT 1",
            (bu["id"],),
        )
        actor = await cur.fetchone()
        if actor is None:
            raise SystemExit(f"{unit}: nobody holds a role in this unit to record as the author")
        made = await types.create_discovered(
            conn,  # type: ignore[arg-type]
            tenant_id=bu["tenant_id"],
            bu_id=bu["id"],
            user_id=actor["user_id"],
            name=PAINT_CAN_TYPE,
            fields=fields(),
        )
        await conn.commit()
        print(f"{unit}: published {made['name']!r} with {len(fields())} fields")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--unit", action="append", required=True, help="business unit name")
    args = parser.parse_args()
    url = os.environ.get("PIXOREX_MIGRATIONS_DATABASE_URL")
    if not url:
        raise SystemExit("Set PIXOREX_MIGRATIONS_DATABASE_URL to the owner connection")
    for unit in args.unit:
        # psycopg's async mode needs a selector loop on Windows.
        asyncio.run(seed(url, unit), loop_factory=asyncio.SelectorEventLoop)


if __name__ == "__main__":
    main()
