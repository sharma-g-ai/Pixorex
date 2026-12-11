"""OCR extraction jobs (offline capture pilot): claims fenced by lease generation, call
reservations, the shared breaker, parking and redrive. Worker-side SQL only."""

import json
from datetime import datetime
from typing import Any
from uuid import UUID

from app.core.db import Conn
from app.repositories.offline_capture import OCR_EVENT

_EVENT_COLUMNS = (
    "id, tenant_id, payload, lease_generation, delivery_count, retry_window_started_at,"
    " ambiguous_left, malformed_left, created_at,"
    " (extract(epoch FROM now() - created_at) * 1000)::bigint AS waited_ms"
)


async def now(conn: Conn) -> datetime:
    cur = await conn.execute("SELECT now() AS t")
    row = await cur.fetchone()
    if row is None:
        raise RuntimeError("the statement returned no row")
    when: datetime = row["t"]
    return when


async def claim_due(conn: Conn) -> dict[str, Any] | None:
    """The oldest due OCR job, locked; other workers skip it."""
    cur = await conn.execute(
        f"SELECT {_EVENT_COLUMNS} FROM outbox_event"
        " WHERE status = 'pending' AND event_type = %s AND next_run_at <= now()"
        " ORDER BY next_run_at LIMIT 1 FOR UPDATE SKIP LOCKED",
        (OCR_EVENT,),
    )
    return await cur.fetchone()


async def fenced(conn: Conn, event_id: UUID, generation: int) -> dict[str, Any] | None:
    """The job, locked, only if it is still pending and this claim's generation still holds."""
    cur = await conn.execute(
        f"SELECT {_EVENT_COLUMNS} FROM outbox_event"
        " WHERE id = %s AND lease_generation = %s AND status = 'pending' FOR UPDATE",
        (event_id, generation),
    )
    return await cur.fetchone()


async def lease(conn: Conn, event_id: UUID, owner: str, lease_s: float) -> int:
    """A new lease generation: any older claim of this job can no longer change anything."""
    cur = await conn.execute(
        "UPDATE outbox_event SET lease_generation = lease_generation + 1, lease_owner = %s,"
        " lease_expires_at = now() + make_interval(secs => %s),"
        " next_run_at = now() + make_interval(secs => %s), delivery_count = delivery_count + 1,"
        " attempts = attempts + 1 WHERE id = %s RETURNING lease_generation",
        (owner, lease_s, lease_s, event_id),
    )
    row = await cur.fetchone()
    if row is None:
        raise RuntimeError("the statement returned no row")
    generation: int = row["lease_generation"]
    return generation


async def reschedule(conn: Conn, event_id: UUID, delay_s: float, error_class: str | None) -> None:
    await conn.execute(
        "UPDATE outbox_event SET next_run_at = now() + make_interval(secs => %s),"
        " lease_owner = NULL, lease_expires_at = NULL, last_error_class = %s WHERE id = %s",
        (delay_s, error_class, event_id),
    )


async def use_allowance(conn: Conn, event_id: UUID, column: str) -> int:
    """Takes one from ambiguous_left or malformed_left; returns what is left (may be < 0)."""
    if column not in ("ambiguous_left", "malformed_left"):
        raise ValueError(column)
    cur = await conn.execute(
        f"UPDATE outbox_event SET {column} = coalesce({column}, 0) - 1 WHERE id = %s"
        f" RETURNING {column} AS left_",
        (event_id,),
    )
    row = await cur.fetchone()
    if row is None:
        raise RuntimeError("the statement returned no row")
    left: int = row["left_"]
    return left


async def done(conn: Conn, event_id: UUID) -> None:
    await conn.execute(
        "UPDATE outbox_event SET status = 'done', lease_owner = NULL, lease_expires_at = NULL"
        " WHERE id = %s",
        (event_id,),
    )


async def park(conn: Conn, event_id: UUID, reason: str) -> None:
    """Stops retrying with the attempt unused, until an operator (or recovery) redrives it."""
    await conn.execute(
        "UPDATE outbox_event SET status = 'parked', parked_reason = %s, parked_at = now(),"
        " lease_owner = NULL, lease_expires_at = NULL, last_error_class = %s WHERE id = %s",
        (reason, reason, event_id),
    )


async def redrive(
    conn: Conn, event_id: UUID, *, ambiguous: int, malformed: int
) -> dict[str, Any] | None:
    """A parked job back to pending with a new retry window and new allowances."""
    cur = await conn.execute(
        "UPDATE outbox_event SET status = 'pending', parked_reason = NULL, parked_at = NULL,"
        " retry_window_started_at = now(), ambiguous_left = %s, malformed_left = %s,"
        " next_run_at = now() WHERE id = %s AND status = 'parked' AND event_type = %s"
        " RETURNING id, tenant_id, payload",
        (ambiguous, malformed, event_id, OCR_EVENT),
    )
    return await cur.fetchone()


async def parked_since(conn: Conn, before: datetime, reason: str, limit: int) -> list[UUID]:
    cur = await conn.execute(
        "SELECT id FROM outbox_event WHERE status = 'parked' AND event_type = %s"
        " AND parked_reason = %s AND parked_at < %s ORDER BY parked_at LIMIT %s",
        (OCR_EVENT, reason, before, limit),
    )
    return [r["id"] for r in await cur.fetchall()]


# ---- call reservations ------------------------------------------------------------------


async def reservation(conn: Conn, event_id: UUID, generation: int) -> dict[str, Any] | None:
    cur = await conn.execute(
        "SELECT id, outcome FROM extraction_delivery WHERE event_id = %s AND lease_generation = %s",
        (event_id, generation),
    )
    return await cur.fetchone()


async def reserve(
    conn: Conn,
    *,
    tenant_id: UUID,
    event_id: UUID,
    generation: int,
    attempt_id: UUID,
    provider_key: str,
) -> None:
    """Written before the call is sent: every billable call is accounted for."""
    await conn.execute(
        "INSERT INTO extraction_delivery (tenant_id, event_id, lease_generation, attempt_id,"
        " provider_key) VALUES (%s, %s, %s, %s, %s)",
        (tenant_id, event_id, generation, attempt_id, provider_key),
    )


async def settle(
    conn: Conn,
    event_id: UUID,
    generation: int,
    *,
    outcome: str,
    error_class: str | None = None,
    provider_ms: int | None = None,
    tokens_in: int | None = None,
    tokens_out: int | None = None,
) -> None:
    """Records how this claim's own reservation ended (only while it is still reserved)."""
    await conn.execute(
        "UPDATE extraction_delivery SET outcome = %s, error_class = %s, provider_ms = %s,"
        " tokens_in = %s, tokens_out = %s"
        " WHERE event_id = %s AND lease_generation = %s AND outcome = 'reserved'",
        (outcome, error_class, provider_ms, tokens_in, tokens_out, event_id, generation),
    )


# ---- job input ----------------------------------------------------------------------------


async def fields(conn: Conn, contract_id: UUID) -> list[dict[str, Any]]:
    """The pinned contract's fields, with the barcodes that may fill each."""
    cur = await conn.execute(
        "SELECT fd.id, fd.field_key, fd.label, fd.data_type, fd.options, fd.is_required,"
        " fd.description, fd.flag_below_confidence::float AS flag_below, fd.barcode_sources"
        " FROM extraction_contract c JOIN field_definition fd"
        " ON fd.type_version_id = c.type_version_id WHERE c.id = %s ORDER BY fd.sort_order",
        (contract_id,),
    )
    return await cur.fetchall()


async def end_attempt(
    conn: Conn,
    attempt_id: UUID,
    *,
    status: str,
    end_reason: str | None,
    legible_text: bool | None = None,
    model_id: str | None = None,
    detected_label: str | None = None,
    suggested_type_id: UUID | None = None,
    suggestion_confidence: float | None = None,
    tokens_in: int | None = None,
    tokens_out: int | None = None,
    prompt_id: str | None = None,
) -> None:
    await conn.execute(
        "UPDATE extraction_attempt SET status = %s, end_reason = %s, legible_text = %s,"
        " model_id = %s, prompt_id = %s, detected_label = %s, suggested_type_id = %s,"
        " suggestion_confidence = %s, tokens_in = %s, tokens_out = %s WHERE id = %s",
        (
            status,
            end_reason,
            legible_text,
            model_id,
            prompt_id,
            detected_label,
            suggested_type_id,
            suggestion_confidence,
            tokens_in,
            tokens_out,
            attempt_id,
        ),
    )


async def save_value(
    conn: Conn,
    *,
    tenant_id: UUID,
    attempt_id: UUID,
    field_id: UUID,
    value: str | None,
    confidence: float | None,
    flags: list[str],
    evidence: dict[str, Any] | None,
) -> None:
    await conn.execute(
        "INSERT INTO ai_field_value (tenant_id, attempt_id, field_definition_id, value,"
        " confidence, flag_reasons, evidence) VALUES (%s, %s, %s, %s, %s, %s, %s)",
        (
            tenant_id,
            attempt_id,
            field_id,
            value,
            confidence,
            flags,
            json.dumps(evidence) if evidence is not None else None,
        ),
    )


# ---- the shared breaker ---------------------------------------------------------------------


async def breaker(conn: Conn, key: str) -> dict[str, Any]:
    """The breaker row for a provider and model, created closed on first use, locked."""
    await conn.execute(
        "INSERT INTO provider_circuit_state (provider_key) VALUES (%s)"
        " ON CONFLICT (provider_key) DO NOTHING",
        (key,),
    )
    cur = await conn.execute(
        "SELECT * FROM provider_circuit_state WHERE provider_key = %s FOR UPDATE", (key,)
    )
    row = await cur.fetchone()
    if row is None:
        raise RuntimeError("the statement returned no row")
    return row


async def save_breaker(conn: Conn, key: str, **values: Any) -> None:
    allowed = {
        "state",
        "consecutive_failures",
        "recent_failures",
        "open_count",
        "cool_down_until",
        "probe_token",
        "probe_expires_at",
        "paused_reason",
        "last_closed_at",
    }
    if not values or not set(values) <= allowed:
        raise ValueError(f"unknown breaker columns: {set(values) - allowed}")
    assignments = ", ".join(f"{name} = %s" for name in values)
    await conn.execute(
        f"UPDATE provider_circuit_state SET {assignments} WHERE provider_key = %s",
        (*values.values(), key),
    )
