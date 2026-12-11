"""Redrive a parked offline-capture extraction job (offline capture pilot, operator only).

    uv run python scripts/ocr_redrive.py <event-id> "reason"
    uv run python scripts/ocr_redrive.py --list            # parked jobs and why
    uv run python scripts/ocr_redrive.py --resume <provider-key>   # after fixing a key

Uses the worker role (PIXOREX_WORKER_DATABASE_URL), so row-level security applies. A redrive is
idempotent, audited, and starts a new retry window with new allowances. --resume moves a paused
provider configuration to open with no cool-down: the next claim is one probe call, and the
queued jobs run once it succeeds.
"""

import argparse
import asyncio
import sys
from uuid import UUID

from psycopg.rows import dict_row

from app.core.db import Conn
from app.workers import ocr_pipeline
from app.workers.settings import get_worker_settings


async def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("event_id", nargs="?")
    parser.add_argument("reason", nargs="?", default="operator redrive")
    parser.add_argument("--list", action="store_true")
    parser.add_argument("--resume")
    args = parser.parse_args()
    url = get_worker_settings().worker_database_url.get_secret_value()
    async with await Conn.connect(url, row_factory=dict_row) as conn:  # type: ignore[arg-type]
        async with conn.transaction():
            if args.list:
                cur = await conn.execute(
                    "SELECT id, parked_reason, parked_at, delivery_count FROM outbox_event"
                    " WHERE status = 'parked' ORDER BY parked_at"
                )
                for row in await cur.fetchall():
                    print(row["id"], row["parked_reason"], row["parked_at"], row["delivery_count"])
                return 0
            if args.resume:
                await conn.execute(
                    "UPDATE provider_circuit_state SET state = 'open', paused_reason = NULL,"
                    " cool_down_until = now(), probe_token = NULL WHERE provider_key = %s",
                    (args.resume,),
                )
                print(f"resumed {args.resume}: the next claim probes it")
                return 0
            if not args.event_id:
                parser.error("give an event id, --list or --resume")
            done = await ocr_pipeline.redrive_job(conn, UUID(args.event_id), args.reason)
            print("redriven" if done else "not parked: nothing to do")
            return 0


if __name__ == "__main__":
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())  # type: ignore[attr-defined]
    sys.exit(asyncio.run(main()))
