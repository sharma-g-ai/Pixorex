"""Text-only extraction of offline-captured scans (offline capture pilot; outbox event
"extraction.ocr_run").

Three steps, like V1's extraction, but hardened as proposal 0.3 describes:

1. Claim (one transaction): take a due job with FOR UPDATE SKIP LOCKED, give it a new lease
   generation, and reserve the one provider call this claim may make (extraction_delivery).
   The worker reads the sealed text and the pinned fields from PostgreSQL only: never MinIO.
2. Call (no transaction open): one text-only request through ai_text_proxy.
3. Finish (one transaction, fenced): change anything only if the job is still pending at this
   claim's generation. A worker whose lease ran out changes nothing, even when it returns late.

Charging the technician only for unreadable text: provider and server-side failures retry on
the same attempt and park for an operator (rule "hold"); only a valid reading that finds too
little legible text uses one of the three attempts. Rule "deadline" (production's proposal) ends
the attempt after a short deadline instead; Gate 2 compares the two.
"""

import asyncio
import random
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import httpx
import structlog

from app.auth.context import set_context
from app.core.db import Conn, Pool
from app.repositories import audit
from app.repositories import ocr_jobs as jobs
from app.repositories import offline_capture as capture_repo
from app.repositories import scans as scan_repo
from app.services import ai_text_proxy, gs1, ocr_sidecar
from app.workers import extraction
from app.workers.settings import WorkerSettings

_log = structlog.get_logger("pixorex.worker.ocr")
DEADLINE_MARGIN_S = 10.0  # the whole call may take the AI timeout plus this, within the lease


def text_config(settings: WorkerSettings) -> ai_text_proxy.TextAiConfig:
    """Only the pilot's own settings (PIXOREX_OCR_AI_*); never the V1 OpenAI key."""
    return ai_text_proxy.TextAiConfig(
        provider=settings.ocr_ai_provider,
        model=settings.ocr_ai_model,
        timeout_s=settings.ocr_ai_timeout_s,
        url=settings.ocr_ai_url,
        api_key=settings.ocr_ai_api_key,
        reasoning_effort=settings.ocr_ai_reasoning_effort,
        json_mode=settings.ocr_ai_json_mode,
        text_format=settings.ocr_text_format,
        include_barcodes=settings.ocr_include_barcodes,
        stub_log=settings.ocr_ai_stub_log,
        stub_faults=settings.ocr_ai_stub_faults,
    )


def lease_s(settings: WorkerSettings) -> float:
    return settings.ocr_ai_timeout_s + settings.ocr_lease_margin_s


def backoff_s(settings: WorkerSettings, deliveries: int, retry_after: float | None) -> float:
    """2 s doubling to 30 s, with jitter; a longer provider Retry-After wins."""
    doubled: float = settings.ocr_backoff_initial_s * 2.0 ** max(deliveries - 1, 0)
    base = min(settings.ocr_backoff_max_s, doubled)
    delay = base * random.uniform(0.75, 1.0)  # noqa: S311 (jitter, not security)
    return max(delay, retry_after or 0.0)


# ---------------------------------------------------------------------------------------------
# Evidence and validation (pure)


def barcode_evidence(photos: list[dict[str, Any]]) -> dict[str, gs1.Parsed]:
    """Every decoded barcode of the sealed text, parsed by GS1 standard, by its id."""
    out: dict[str, gs1.Parsed] = {}
    for photo in photos:
        for bc in photo["sidecar"].get("barcodes", []):
            out[bc["id"]] = gs1.parse(bc["symbology"], bc["raw"])
    return out


def barcodes_for_prompt(
    photos: list[dict[str, Any]], parsed: dict[str, gs1.Parsed]
) -> list[dict[str, Any]]:
    out = []
    for photo in photos:
        for bc in photo["sidecar"].get("barcodes", []):
            p = parsed[bc["id"]]
            evidence = p.as_evidence()
            values = {ai: gs1.value_for(p, ai) for ai in p.elements}
            evidence["values"] = {ai: v for ai, v in values.items() if v is not None}
            out.append(
                {
                    "id": bc["id"],
                    "photo_no": photo["photo_no"],
                    "symbology": bc["symbology"],
                    "raw": bc["raw"],
                    "box": bc.get("box"),
                    "gs1": evidence,
                }
            )
    return out


def line_ids(photos: list[dict[str, Any]]) -> set[str]:
    return {
        ln["id"]
        for photo in photos
        for block in photo["sidecar"].get("blocks", [])
        for ln in block.get("lines", [])
    }


@dataclass(frozen=True)
class Reading:
    field: dict[str, Any]
    value: str | None
    confidence: float | None
    flags: list[str]
    evidence: dict[str, Any] | None


def _barcode_ok(f: dict[str, Any], value: str, parsed: gs1.Parsed) -> bool:
    """A barcode may fill the field only if barcode_sources lists one of its AIs, and only
    with that barcode's exact value."""
    for ai in parsed.elements:
        stored = gs1.value_for(parsed, ai)
        if stored is not None and gs1.allowed(f["barcode_sources"] or [], parsed, ai):
            if gs1.same_value(ai, stored, value):
                return True
    return False


def validate(
    fields: list[dict[str, Any]],
    result: ai_text_proxy.TextExtraction,
    lines: set[str],
    barcodes: dict[str, gs1.Parsed],
) -> list[Reading]:
    """Checks each value's field, type, confidence and sources. A value that cites nothing, an
    unknown line, or a barcode it may not come from is not saved: the field is left empty and
    flagged source_invalid for the technician and the reviewer."""
    readings: list[Reading] = []
    for f in fields:
        item = result.fields.get(f["field_key"], {})
        raw_value: str | None = item.get("value")
        confidence: float | None = item.get("confidence")
        sources: list[str] = item.get("sources") or []
        if raw_value is None:
            flags = extraction.flags_for(f, None, None, True)
            readings.append(Reading(f, None, None, flags, None))
            continue
        cited_lines = [s for s in sources if s in lines]
        cited_codes = [s for s in sources if s in barcodes]
        unknown = [s for s in sources if s not in lines and s not in barcodes]
        valid = bool(sources) and not unknown
        if valid and cited_codes:
            valid = all(_barcode_ok(f, raw_value, barcodes[c]) for c in cited_codes)
        if not valid:
            flags = ["source_invalid"]
            if f["is_required"]:
                flags.append("missing_required")
            readings.append(Reading(f, None, None, flags, {"rejected_sources": sources}))
            continue
        value, fits = extraction.checked_value(f, raw_value)
        flags = extraction.flags_for(f, value, confidence, fits)
        evidence = {"lines": cited_lines, "barcodes": cited_codes}
        readings.append(Reading(f, value, confidence, flags, evidence))
    return readings


# ---------------------------------------------------------------------------------------------
# The three steps


@dataclass
class Claimed:
    event_id: UUID
    tenant_id: UUID
    generation: int
    attempt_id: UUID
    attempt_no: int
    scan_id: UUID
    equipment_type_id: UUID
    instructions: str | None
    fields: list[dict[str, Any]]
    types: dict[str, UUID]
    payload: dict[str, Any]
    lines: set[str]
    barcodes: dict[str, gs1.Parsed]
    blank: bool
    queue_wait_ms: int | None


@dataclass
class Outcome:
    kind: str  # answered, blank, timeout, transient, config, bad_request, malformed, truncated
    result: ai_text_proxy.TextExtraction | None = None
    retry_after_s: float | None = None
    provider_ms: int | None = None
    detail: str | None = field(default=None)


async def _give_up_counted(conn: Conn, attempt_id: UUID, status: str) -> None:
    """Production's rule: the attempt ends and counts (failed, or retake after 3)."""
    row = await scan_repo.attempt_to_run(conn, attempt_id)
    if row is not None:
        await extraction._end_without_values(conn, row, status)


async def _retry_later(
    conn: Conn,
    settings: WorkerSettings,
    event: dict[str, Any],
    attempt_id: UUID,
    delay_s: float,
    error_class: str,
) -> None:
    """The job waits on the same attempt, unless its retry window is used up."""
    t = await jobs.now(conn)
    started = event["retry_window_started_at"] or event["created_at"]
    age = (t - started).total_seconds()
    if settings.ocr_retry_rule == "deadline":
        if age + delay_s > settings.ocr_deadline_s:
            await _give_up_counted(conn, attempt_id, "timed_out")
            await jobs.done(conn, event["id"])
            _log.warning("ocr_deadline_passed", error=error_class)
            return
    elif age + delay_s > settings.ocr_retry_horizon_s:
        await jobs.park(conn, event["id"], "retry_horizon")
        _log.warning("ocr_parked", reason="retry_horizon", error=error_class)
        return
    await jobs.reschedule(conn, event["id"], delay_s, error_class)


async def _breaker_gate(
    conn: Conn, settings: WorkerSettings, event: dict[str, Any], key: str
) -> bool:
    """True when this claim may call the provider. Paused or cooling down: the job waits
    without using anything. After a cool-down, exactly one claim probes."""
    b = await jobs.breaker(conn, key)
    t = await jobs.now(conn)
    if b["state"] == "paused":
        await jobs.reschedule(conn, event["id"], settings.ocr_config_retry_s, "config_paused")
        return False
    if b["state"] == "open":
        if b["cool_down_until"] and b["cool_down_until"] > t:
            wait = (b["cool_down_until"] - t).total_seconds() + random.uniform(0, 2)  # noqa: S311
            await jobs.reschedule(conn, event["id"], wait, "breaker_open")
            return False
        if b["probe_token"] and b["probe_expires_at"] and b["probe_expires_at"] > t:
            await jobs.reschedule(conn, event["id"], 2 + random.uniform(0, 2), "breaker_probe")  # noqa: S311
            return False
        await jobs.save_breaker(
            conn,
            key,
            probe_token=uuid.uuid4(),
            probe_expires_at=t + timedelta(seconds=lease_s(settings)),
        )
    return True


async def _claim(pool: Pool, settings: WorkerSettings, owner: str) -> tuple[bool, Claimed | None]:
    """(handled a job, what to call for). Step 1 of 3, in one transaction."""
    config = text_config(settings)
    async with pool.connection() as conn, conn.transaction():
        event = await jobs.claim_due(conn)
        if event is None:
            return False, None
        await set_context(conn, tenant_id=event["tenant_id"], is_ea=True)
        attempt_id = UUID(event["payload"]["attempt_id"])

        # The last claim's lease ran out with no recorded result: the provider may have
        # received and billed that call, so it is ambiguous.
        if event["lease_generation"] > 0:
            last = await jobs.reservation(conn, event["id"], event["lease_generation"])
            if last is not None and last["outcome"] == "reserved":
                await jobs.settle(
                    conn,
                    event["id"],
                    event["lease_generation"],
                    outcome="unknown",
                    error_class="lease_expired",
                )
                if await jobs.use_allowance(conn, event["id"], "ambiguous_left") < 0:
                    await jobs.park(conn, event["id"], "ambiguous_limit")
                    return True, None

        row = await scan_repo.attempt_to_run(conn, attempt_id)
        if row is None:
            await jobs.done(conn, event["id"])  # finished already
            return True, None
        if row["review_status"] != "draft" or row["processing_status"] != "extracting":
            await jobs.end_attempt(conn, attempt_id, status="failed", end_reason="not_wanted")
            await jobs.done(conn, event["id"])
            return True, None
        if not await _breaker_gate(conn, settings, event, config.provider_key):
            return True, None

        generation = await jobs.lease(conn, event["id"], owner, lease_s(settings))
        photos = await capture_repo.photo_texts(conn, row["scan_id"])
        fields = await jobs.fields(conn, row["contract_id"])
        types = await scan_repo.published_types(conn, row["bu_id"])
        parsed = barcode_evidence(photos)
        sidecars = [{"photo_no": p["photo_no"], **p["sidecar"]} for p in photos]
        payload = ai_text_proxy.build_payload(
            type_name=row["type_name"],
            type_names=sorted(types),
            fields=fields,
            photos=sidecars,
            barcodes=barcodes_for_prompt(photos, parsed),
            text_format=config.text_format,
            include_barcodes=config.include_barcodes,
        )
        sealed = ocr_sidecar.SealedText.model_validate(
            {"format_version": 1, "contract_id": row["contract_id"], "photos": sidecars}
        )
        blank = ocr_sidecar.is_blank(sealed)
        if not blank:
            await jobs.reserve(
                conn,
                tenant_id=event["tenant_id"],
                event_id=event["id"],
                generation=generation,
                attempt_id=attempt_id,
                provider_key=config.provider_key,
            )
        return True, Claimed(
            event_id=event["id"],
            tenant_id=event["tenant_id"],
            generation=generation,
            attempt_id=attempt_id,
            attempt_no=row["attempt_no"],
            scan_id=row["scan_id"],
            equipment_type_id=row["equipment_type_id"],
            instructions=row["prompt_instructions"],
            fields=fields,
            types=types,
            payload=payload,
            lines=line_ids(photos),
            barcodes=parsed,
            blank=blank,
            queue_wait_ms=event["waited_ms"],
        )


async def call(settings: WorkerSettings, claimed: Claimed) -> Outcome:
    """Step 2 of 3, with no database connection open. Text only: no photo is read or sent."""
    if claimed.blank:
        return Outcome("blank")
    started = time.monotonic()
    config = text_config(settings)
    try:
        async with (
            asyncio.timeout(settings.ocr_ai_timeout_s + DEADLINE_MARGIN_S),
            httpx.AsyncClient() as http,
        ):
            result = await ai_text_proxy.extract_text(
                http, config, claimed.payload, instructions=claimed.instructions
            )
        outcome = Outcome("answered", result)
    except TimeoutError:
        outcome = Outcome("timeout")
    except ai_text_proxy.ProviderError as exc:
        outcome = Outcome(exc.kind, retry_after_s=exc.retry_after_s, detail=str(exc))
    outcome.provider_ms = round((time.monotonic() - started) * 1000)
    _log.info(
        "ocr_call",
        outcome=outcome.kind,
        attempt_no=claimed.attempt_no,
        queue_wait_ms=claimed.queue_wait_ms,
        provider_ms=outcome.provider_ms,
    )
    return outcome


_SETTLED = {
    "answered": "answered",
    "malformed": "answered",
    "truncated": "answered",
    "timeout": "timed_out",
}


async def _breaker_after(conn: Conn, settings: WorkerSettings, key: str, outcome: Outcome) -> bool:
    """Updates the shared breaker; returns True when the breaker is (now) open, i.e. the
    failure belongs to a wider outage rather than to this scan."""
    b = await jobs.breaker(conn, key)
    t = await jobs.now(conn)
    if outcome.kind == "config":
        await jobs.save_breaker(
            conn, key, state="paused", paused_reason=outcome.detail or "configuration"
        )
        _log.error("ocr_provider_paused", provider=key, reason=outcome.detail)
        return True
    if outcome.kind in ("answered", "malformed", "truncated", "bad_request"):
        if b["state"] != "closed" or b["consecutive_failures"]:
            await jobs.save_breaker(
                conn,
                key,
                state="closed",
                consecutive_failures=0,
                recent_failures=[],
                open_count=0,
                cool_down_until=None,
                probe_token=None,
                probe_expires_at=None,
                last_closed_at=t if b["state"] != "closed" else b["last_closed_at"],
            )
        return False
    # transient or timeout
    window = t - timedelta(seconds=settings.ocr_breaker_window_s)
    recent = [f for f in b["recent_failures"] if f > window] + [t]
    consecutive = b["consecutive_failures"] + 1
    trips = (
        consecutive >= settings.ocr_breaker_consecutive
        or len(recent) >= settings.ocr_breaker_window_failures
    )
    if b["state"] == "open" or trips:
        opens = b["open_count"] + 1
        cool = min(
            settings.ocr_breaker_cool_down_max_s,
            settings.ocr_breaker_cool_down_s * 2 ** (opens - 1),
        )
        await jobs.save_breaker(
            conn,
            key,
            state="open",
            consecutive_failures=consecutive,
            recent_failures=recent,
            open_count=opens,
            cool_down_until=t + timedelta(seconds=cool),
            probe_token=None,
            probe_expires_at=None,
        )
        if b["state"] != "open":
            _log.warning("ocr_breaker_opened", provider=key, cool_down_s=cool)
        return True
    await jobs.save_breaker(conn, key, consecutive_failures=consecutive, recent_failures=recent)
    return False


async def _save_reading(
    conn: Conn, claimed: Claimed, row: dict[str, Any], outcome: Outcome, model: str
) -> None:
    result = outcome.result
    if result is None:
        raise RuntimeError("an answered outcome carries its result")
    if not result.legible_text:
        # The only case that uses an attempt: new photos bring new text (retry or retake).
        await jobs.end_attempt(
            conn,
            claimed.attempt_id,
            status="failed",
            end_reason="too_little_text",
            legible_text=False,
            model_id=model,
            prompt_id=ai_text_proxy.PROMPT_ID,
            detected_label=result.detected_label,
            tokens_in=result.tokens_in,
            tokens_out=result.tokens_out,
        )
        done_all = row["attempt_no"] >= extraction.MAX_ATTEMPTS
        await scan_repo.set_processing(
            conn, claimed.scan_id, "retake_required" if done_all else "failed"
        )
        return
    readings = validate(claimed.fields, result, claimed.lines, claimed.barcodes)
    for r in readings:
        await jobs.save_value(
            conn,
            tenant_id=claimed.tenant_id,
            attempt_id=claimed.attempt_id,
            field_id=r.field["id"],
            value=r.value,
            confidence=r.confidence,
            flags=r.flags,
            evidence=r.evidence,
        )
    all_empty = bool(readings) and all(r.value is None for r in readings)
    await jobs.end_attempt(
        conn,
        claimed.attempt_id,
        status="succeeded",
        # Enough text but nothing for this type: type correction or review, never a retake.
        end_reason="all_empty" if all_empty else None,
        legible_text=True,
        model_id=model,
        prompt_id=ai_text_proxy.PROMPT_ID,
        detected_label=result.detected_label,
        suggested_type_id=extraction._type_named(claimed.types, result.suggested_type),
        suggestion_confidence=result.type_confidence,
        tokens_in=result.tokens_in,
        tokens_out=result.tokens_out,
    )
    await scan_repo.set_processing(conn, claimed.scan_id, "ready_to_review")


async def finish(pool: Pool, settings: WorkerSettings, claimed: Claimed, outcome: Outcome) -> None:
    """Step 3 of 3, one fenced transaction."""
    config = text_config(settings)
    async with pool.connection() as conn, conn.transaction():
        await set_context(conn, tenant_id=claimed.tenant_id, is_ea=True)
        if not claimed.blank:
            await jobs.settle(
                conn,
                claimed.event_id,
                claimed.generation,
                outcome=_SETTLED.get(outcome.kind, "refused"),
                error_class=None if outcome.kind == "answered" else outcome.kind,
                provider_ms=outcome.provider_ms,
                tokens_in=outcome.result.tokens_in if outcome.result else None,
                tokens_out=outcome.result.tokens_out if outcome.result else None,
            )
        event = await jobs.fenced(conn, claimed.event_id, claimed.generation)
        if event is None:
            _log.warning("ocr_stale_completion", attempt_no=claimed.attempt_no)
            return  # another claim holds the job now: this one changes nothing
        outage = False
        if not claimed.blank:
            outage = await _breaker_after(conn, settings, config.provider_key, outcome)

        if outcome.kind in ("answered", "blank"):
            row = await scan_repo.attempt_to_run(conn, claimed.attempt_id)
            if row is None:
                await jobs.done(conn, claimed.event_id)
                return
            if row["review_status"] != "draft" or row["processing_status"] != "extracting":
                await jobs.end_attempt(
                    conn, claimed.attempt_id, status="failed", end_reason="not_wanted"
                )
                await jobs.done(conn, claimed.event_id)
                return
            if outcome.kind == "blank":
                outcome = Outcome(
                    "answered",
                    ai_text_proxy.TextExtraction(
                        fields={},
                        legible_text=False,
                        detected_label=None,
                        suggested_type=None,
                        type_confidence=None,
                    ),
                )
            await _save_reading(conn, claimed, row, outcome, config.model)
            await jobs.done(conn, claimed.event_id)
            return

        if outcome.kind == "malformed":
            if await jobs.use_allowance(conn, claimed.event_id, "malformed_left") < 0:
                await jobs.park(conn, claimed.event_id, "malformed")
            else:
                await jobs.reschedule(conn, claimed.event_id, 0, "malformed")
            return
        if outcome.kind in ("bad_request", "truncated"):
            await jobs.park(conn, claimed.event_id, outcome.kind)
            _log.warning("ocr_parked", reason=outcome.kind)
            return
        if outcome.kind == "config":
            await jobs.reschedule(conn, claimed.event_id, settings.ocr_config_retry_s, "config")
            return
        if outcome.kind == "timeout" and not outage:
            # A timeout while the provider is otherwise healthy: it may have been billed.
            if await jobs.use_allowance(conn, claimed.event_id, "ambiguous_left") < 0:
                await jobs.park(conn, claimed.event_id, "ambiguous_limit")
                _log.warning("ocr_parked", reason="ambiguous_limit")
                return
        delay = backoff_s(settings, event["delivery_count"], outcome.retry_after_s)
        await _retry_later(conn, settings, event, claimed.attempt_id, delay, outcome.kind)


# ---------------------------------------------------------------------------------------------
# Redrive


async def redrive_job(
    conn: Conn, event_id: UUID, reason: str, actor_user_id: UUID | None = None
) -> bool:
    """An operator's redrive: idempotent, audited, with a new retry window and allowances."""
    cap = ocr_sidecar.limits()
    row = await jobs.redrive(
        conn, event_id, ambiguous=cap.ambiguous_allowance, malformed=cap.malformed_allowance
    )
    if row is None:
        return False  # not parked (already redriven, or never parked)
    await set_context(conn, tenant_id=row["tenant_id"], is_ea=True)
    scan = await scan_repo.scan(conn, UUID(row["payload"]["scan_id"]))
    await audit.record(
        conn,
        tenant_id=row["tenant_id"],
        actor_user_id=actor_user_id,
        category="capture",
        action="extraction.redriven",
        summary=f"Scan {scan['record_no'] if scan else ''}: extraction redriven ({reason[:200]})",
        bu_id=scan["bu_id"] if scan else None,
        object_type="scan",
        object_id=UUID(row["payload"]["scan_id"]),
    )
    return True


async def auto_redrive(pool: Pool, settings: WorkerSettings) -> int:
    """After the breaker closes, jobs parked by that outage (retry horizon) come back at a
    bounded rate. Jobs parked for a bad request, configuration or malformed answers do not."""
    key = text_config(settings).provider_key
    async with pool.connection() as conn, conn.transaction():
        cur = await conn.execute(
            "SELECT state, last_closed_at FROM provider_circuit_state WHERE provider_key = %s",
            (key,),
        )
        b = await cur.fetchone()
        if b is None or b["state"] != "closed" or b["last_closed_at"] is None:
            return 0
        closed_at: datetime = b["last_closed_at"]
        ids = await jobs.parked_since(
            conn, closed_at, "retry_horizon", settings.ocr_auto_redrive_per_tick
        )
        count = 0
        for event_id in ids:
            count += await redrive_job(conn, event_id, "provider recovered")
        return count


async def run_due(
    pool: Pool,
    settings: WorkerSettings,
    *,
    limit: int = 50,
    stop: asyncio.Event | None = None,
    owner: str | None = None,
) -> int:
    """Runs up to `limit` due OCR jobs one after another; returns how many were handled."""
    owner = owner or f"worker-{uuid.uuid4().hex[:8]}"
    handled = await auto_redrive(pool, settings)
    while handled < limit and not (stop is not None and stop.is_set()):
        took, claimed = await _claim(pool, settings, owner)
        if not took:
            break
        handled += 1
        if claimed is None:
            continue
        try:
            outcome = await call(settings, claimed)
        except Exception as exc:  # a bug in the call path: retried like a transient failure
            _log.exception("ocr_call_crashed")
            outcome = Outcome("transient", detail=type(exc).__name__)
        await finish(pool, settings, claimed, outcome)
    return handled
