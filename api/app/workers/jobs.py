"""Scheduled jobs (ARCHITECTURE §8). Each runs per tenant, inside that tenant's RLS context,
and is safe to repeat: what it already did is never done twice.

- expire invites: a pending invite past its 24 h becomes expired; its sender hears (FR-1.4).
"""

from collections import defaultdict
from typing import Any
from uuid import UUID

import structlog

from app.auth.context import set_context
from app.core.db import Conn, Pool
from app.repositories import idempotency
from app.repositories.notifications import notify

_log = structlog.get_logger("pixorex.worker.jobs")


async def expire_invites(conn: Conn, tenant_id: UUID) -> int:
    """Pending invites past their 24 h become expired; one alert per invite to its sender."""
    cur = await conn.execute(
        "UPDATE invite SET status = 'expired' WHERE status = 'pending' AND expires_at <= now()"
        " RETURNING id, token_hash, bu_id, email, invited_by"
    )
    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in await cur.fetchall():
        groups[row["token_hash"]].append(row)
    for rows in groups.values():
        first = rows[0]
        await notify(
            conn,
            tenant_id=tenant_id,
            recipient=first["invited_by"],
            kind="invite_expired",
            title=f"The invite to {first['email']} expired",
            body="Send a new invite from the pending invites list.",
            object_type="invite",
            object_id=first["id"],
            bu_id=first["bu_id"],
        )
    return len(groups)


async def expire_idempotency_keys(conn: Conn, tenant_id: UUID) -> int:
    """Stored Idempotency-Keys are kept 24 hours (migration 0003); RLS limits this to the
    tenant."""
    return await idempotency.delete_expired(conn)


JOBS = (expire_invites, expire_idempotency_keys)


async def run_all(pool: Pool) -> dict[str, int]:
    """Every job for every tenant; one transaction per tenant and job, so one failure
    doesn't undo the rest."""
    async with pool.connection() as conn:
        tenants = [r["id"] for r in await (await conn.execute("SELECT id FROM tenant")).fetchall()]
    totals: dict[str, int] = defaultdict(int)
    for tenant_id in tenants:
        for job in JOBS:
            try:
                async with pool.connection() as conn, conn.transaction():
                    # The worker acts for the whole tenant (all units), like the EA.
                    await set_context(conn, tenant_id=tenant_id, is_ea=True)
                    totals[job.__name__] += await job(conn, tenant_id)
            except Exception:
                _log.exception("job_failed", job=job.__name__, tenant_id=str(tenant_id))
    return dict(totals)
