"""Publishes "Paint can (universal)" in a unit: the Paint can fields, counted by Batch / lot number.
Local database only. For trying Inventory (change request 14 Dec 2026) on the phone.

Run after migrations, as the owner role (from the api folder):
    PIXOREX_MIGRATIONS_DATABASE_URL=postgresql://pixorex_owner:local-only@localhost:5433/pixorex \\
        .venv/Scripts/python scripts/seed_paint_can_universal.py --unit "Paint Test Plant"
Field keys are the schema file's own (batch_number, colour, misc...), not the ones made from
the labels, so the AI gets exactly what the research measured. A unit that already has
the type only gets its keys set.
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
sys.path.insert(0, str(pathlib.Path(__file__).parent))

import seed_paint_can

from app.services import equipment_types as types

NAME = "Paint can (universal)"
KEY_LABEL = "Batch / lot number"


def research_keys() -> dict[str, str]:
    """Label -> the key the schema file (and so the tested prompt) uses for it."""
    schema = json.loads(seed_paint_can.SCHEMA.read_text(encoding="utf-8"))
    return {f["label"]: f["key"] for f in schema["fields"]}


async def use_research_keys(conn: psycopg.AsyncConnection, type_id: object) -> int:
    """Sets the type's field keys to the schema file's. Its fields are locked once published,
    so the version is unpublished for this one transaction and published again as it was."""
    cur = await conn.execute(
        "SELECT id, published_at, published_by FROM equipment_type_version"
        " WHERE equipment_type_id = %s",
        (type_id,),
    )
    version = await cur.fetchone()
    if version is None:
        raise SystemExit("The type has no version")
    await conn.execute(
        "UPDATE equipment_type_version SET published_at = NULL, published_by = NULL WHERE id = %s",
        (version["id"],),
    )
    changed = 0
    for label, key in research_keys().items():
        cur = await conn.execute(
            "UPDATE field_definition SET field_key = %s"
            " WHERE type_version_id = %s AND label = %s AND field_key <> %s",
            (key, version["id"], label, key),
        )
        changed += cur.rowcount
    await conn.execute(
        "UPDATE equipment_type_version SET published_at = %s, published_by = %s WHERE id = %s",
        (version["published_at"], version["published_by"], version["id"]),
    )
    return changed


def fields() -> list[types.FieldInput]:
    made = seed_paint_can.fields()
    for f in made:
        if f.label.casefold() == KEY_LABEL.casefold():
            f.is_primary_key = True
            f.is_required = True
    if not any(f.is_primary_key for f in made):
        raise SystemExit(f"No {KEY_LABEL!r} field in the Paint can schema")
    return made


async def seed(url: str, unit: str) -> None:
    async with await psycopg.AsyncConnection.connect(url, row_factory=dict_row) as conn:
        cur = await conn.execute("SELECT id, tenant_id FROM business_unit WHERE name = %s", (unit,))
        bu = await cur.fetchone()
        if bu is None:
            raise SystemExit(f"No unit named {unit!r}")
        cur = await conn.execute(
            "SELECT id FROM equipment_type WHERE bu_id = %s AND lower(name) = lower(%s)",
            (bu["id"], NAME),
        )
        existing = await cur.fetchone()
        if existing:
            changed = await use_research_keys(conn, existing["id"])
            await conn.commit()
            print(f"{unit}: {NAME!r} already exists; {changed} field keys set to the research's")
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
            name=NAME,
            fields=fields(),
        )
        await use_research_keys(conn, made["type_id"])
        await conn.commit()
        print(f"{unit}: published {made['name']!r}, scans counted by {KEY_LABEL}")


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
