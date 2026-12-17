"""AI extraction of a scan (PRD FR-4.4-4.9, contract 2.23; outbox event "extraction.run").

Every scan is of its unit's paint type (15 Dec 2026: Pixorex reads paint and coating labels
only, and the technician no longer picks a type). The worker sends the text the phone read
from the photos (ML Kit OCR) through the AI proxy with the tested prompt (fill_schema) and the
type's fields, and stores one ai_field_value per field (insert-only). Photos are not sent: a
scan without OCR text fails, and the technician retries or retakes it. Then the attempt is
succeeded, failed or timed_out, and the scan moves on: ready_to_review on success; failed, or
retake_required once all 3 attempts are used.

The outbox does not hold a transaction open for the whole AI call (see outbox.Leased): prepare
reads what the call needs while the event is claimed, call asks the provider with no database
connection open, and finish saves the outcome in a second short transaction, after checking
again that the attempt is still queued and the scan still wants it.

Flags (FR-4.7; how each applies is our reading, the PRD only names them):
- missing_required: a required field came back empty;
- no_confidence: a value without a confidence score;
- low_confidence: confidence below the field's flag_below_confidence (equal is not flagged);
- format_failed: the value doesn't fit the data type (number, date, boolean, dropdown
  choice).
critical_not_found is no longer set: "critical" was removed by the 18 Nov 2026 change
request (old scans keep it). The field's description goes to the AI with its label and type.
A1 (CONSTITUTION BC-03): prompt, injection defence and attempt budget need human review."""

import asyncio
import re
import time
from dataclasses import dataclass
from datetime import date
from typing import Any
from uuid import UUID

import httpx
import structlog

from app.auth.context import set_context
from app.core.db import Conn
from app.repositories import scans as repo
from app.services import ai_proxy
from app.workers.settings import WorkerSettings

_log = structlog.get_logger("pixorex.worker.extraction")
MAX_ATTEMPTS = 3
NUMBER = re.compile(r"[-+]?\d+(?:[.,]\d+)?")
BOOLEANS = {"true": "true", "false": "false", "yes": "true", "no": "false"}
MISC_LABEL = "Other label details"  # the type's field for product data no other field holds


def checked_value(field: dict[str, Any], value: str | None) -> tuple[str | None, bool]:
    """(value to store, fits its data type). Dropdown and boolean values are normalised."""
    if value is None:
        return None, True
    kind = field["data_type"]
    if kind == "number":
        return value, NUMBER.fullmatch(value) is not None
    if kind == "date":
        try:
            date.fromisoformat(value)
        except ValueError:
            return value, False
        return value, True
    if kind == "boolean":
        normal = BOOLEANS.get(value.lower())
        return (normal or value), normal is not None
    if kind == "dropdown":
        choice = next((c for c in field["options"] or [] if c.lower() == value.lower()), None)
        return (choice or value), choice is not None
    return value, True


def flags_for(
    field: dict[str, Any], value: str | None, confidence: float | None, fits: bool
) -> list[str]:
    flags: list[str] = []
    if value is None:
        if field["is_required"]:
            flags.append("missing_required")
        return flags
    if confidence is None:
        flags.append("no_confidence")
    elif confidence < field["flag_below"]:
        flags.append("low_confidence")
    if not fits:
        flags.append("format_failed")
    return flags


def ai_config(settings: WorkerSettings) -> ai_proxy.AiConfig | None:
    if not settings.openai_api_key:
        return None
    return ai_proxy.AiConfig(
        url=str(settings.openai_url).rstrip("/"),
        api_key=settings.openai_api_key,
        model=settings.openai_model,
        timeout_s=settings.ai_timeout_s,
    )


async def _end_without_values(conn: Conn, row: dict[str, Any], status: str) -> None:
    """A failed or timed-out attempt; the scan is failed, or needs a retake after 3."""
    await repo.finish_attempt(conn, row["attempt_id"], status=status)
    if row["review_status"] is None and row["processing_status"] == "extracting":
        done = row["attempt_no"] >= MAX_ATTEMPTS
        await repo.set_processing(conn, row["scan_id"], "retake_required" if done else "failed")


LEASE_MARGIN_S = 30.0  # the lease is the AI timeout plus this: photo reads and two short writes
DEADLINE_MARGIN_S = 10.0  # the whole AI call may take the AI timeout plus this, at most


def lease_s(settings: WorkerSettings) -> float:
    """How long the outbox keeps other workers off the event while the AI call runs."""
    return settings.ai_timeout_s + LEASE_MARGIN_S


@dataclass(frozen=True)
class Job:
    """What the AI call needs, read while the event was claimed."""

    attempt_id: UUID
    attempt_no: int
    type_id: UUID
    contract_id: UUID
    fields: list[dict[str, Any]]
    config: ai_proxy.AiConfig
    queue_wait_ms: int | None
    ocr_texts: list[str] | None  # the phone's OCR text, one block per photo
    assign_type: bool = False  # an older scan sent without a type: it takes the unit's type


@dataclass(frozen=True)
class Outcome:
    """How the AI call ended: succeeded (with the result), failed, or timed_out."""

    status: str
    fill: ai_proxy.SchemaFill | None = None


def _log_timing(job: Job, outcome: str, started: float) -> None:
    """How long the scan waited for the worker and how long the AI call took (FR-4.9).
    Numbers only: nothing from the photos or the values."""
    _log.info(
        "extraction_timing",
        outcome=outcome,
        attempt_no=job.attempt_no,
        queue_wait_ms=job.queue_wait_ms,
        provider_ms=round((time.monotonic() - started) * 1000),
    )


async def prepare(conn: Conn, settings: WorkerSettings, event: dict[str, Any]) -> Job | None:
    """Step 1 of 3, inside the outbox's claim transaction: what the call needs, or None when
    there is nothing to call for."""
    await set_context(conn, tenant_id=event["tenant_id"], is_ea=True)
    row = await repo.attempt_to_run(conn, UUID(event["payload"]["attempt_id"]))
    if row is None:
        return None  # already ran
    if row["review_status"] is not None or row["processing_status"] != "extracting":
        await repo.finish_attempt(conn, row["attempt_id"], status="failed")
        return None  # discarded or closed meanwhile: nothing to extract for
    config = ai_config(settings)
    if config is None:
        # Retried with backoff by the outbox; after the last try the attempt fails.
        raise LookupError("AI is not configured (PIXOREX_OPENAI_*)")
    kind = {
        "type_id": row["equipment_type_id"],
        "contract_id": row["contract_id"],
    }
    if row["contract_id"] is None:  # sent before every scan got the unit's type
        found = await repo.unit_type(conn, row["bu_id"])
        if found is None:
            await _end_without_values(conn, row, "failed")
            return None
        kind = found
    return Job(
        attempt_id=row["attempt_id"],
        attempt_no=row["attempt_no"],
        type_id=kind["type_id"],
        contract_id=kind["contract_id"],
        fields=await repo.contract_fields(conn, kind["contract_id"]),
        config=config,
        queue_wait_ms=event.get("waited_ms"),
        ocr_texts=event["payload"].get("ocr_texts") or None,
        assign_type=row["contract_id"] is None,
    )


async def call(settings: WorkerSettings, job: Job) -> Outcome:
    """Step 2 of 3, with no database connection open: asks the provider. Its failures are an
    outcome; a scan without OCR text fails without a call (photos are never sent)."""
    started = time.monotonic()
    if not job.ocr_texts:
        _log.warning("extraction_no_text", attempt_no=job.attempt_no)
        outcome = Outcome("failed")
        _log_timing(job, outcome.status, started)
        return outcome
    try:
        async with (
            asyncio.timeout(settings.ai_timeout_s + DEADLINE_MARGIN_S),  # ends before the lease
            httpx.AsyncClient() as http,
        ):
            fill = await ai_proxy.fill_schema(
                http,
                job.config,
                label_texts=job.ocr_texts,
                # As tested: Other label details is filled from the answer's misc list instead.
                fields=[f for f in job.fields if f["label"] != MISC_LABEL],
            )
    except TimeoutError:
        outcome = Outcome("timed_out")
    except ai_proxy.AiUnavailableError as exc:
        _log.warning("extraction_failed", reason=str(exc))
        outcome = Outcome("failed")
    else:
        outcome = Outcome("succeeded", fill)
    _log_timing(job, outcome.status, started)
    return outcome


async def finish(conn: Conn, event: dict[str, Any], job: Job, outcome: Outcome) -> None:
    """Step 3 of 3, in a second short transaction: locks the attempt again and saves the
    outcome, unless someone else has finished it or the scan no longer wants it. Product data
    no field holds goes, as "caption: value; ...", into the Other label details field."""
    await set_context(conn, tenant_id=event["tenant_id"], is_ea=True)
    row = await repo.attempt_to_run(conn, job.attempt_id)
    if row is None:
        return  # a second worker saved its result first (this lease had run out)
    if row["review_status"] is not None or row["processing_status"] != "extracting":
        await repo.finish_attempt(conn, row["attempt_id"], status="failed")
        return  # discarded or closed during the call: nothing to save
    result = outcome.fill
    if result is None:
        await _end_without_values(conn, row, outcome.status)
        return
    answers = dict(result.fields)
    misc_field = next((f for f in job.fields if f["label"] == MISC_LABEL), None)
    if misc_field is not None and result.misc:
        text = "; ".join(f"{m['caption']}: {m['value']}" for m in result.misc)
        answers[misc_field["field_key"]] = {"value": text[:2000], "confidence": None}
    checked = [
        (field, *checked_value(field, answers.get(field["field_key"], {}).get("value")))
        for field in job.fields
    ]
    if all(value is None for _, value, _ in checked):
        # Nothing was read at all (a blank screen, a photo of something that isn't a label):
        # a failed attempt, so the technician gets Retry (up to 3 tries) or Retake.
        _log.warning("extraction_nothing_read", attempt_no=job.attempt_no)
        await _end_without_values(conn, row, "failed")
        return
    if job.assign_type:
        await repo.set_type(conn, row["scan_id"], job.type_id, job.contract_id)
        await repo.set_attempt_contract(conn, job.attempt_id, job.contract_id)
    await _save_values(conn, event, job.attempt_id, checked, answers)
    await repo.finish_attempt(
        conn,
        job.attempt_id,
        status="succeeded",
        detected_label=None if result.is_paint is not False else "Not a paint or coating label",
        suggested_type_id=None,
        suggestion_confidence=None,
        tokens_in=result.tokens_in,
        tokens_out=result.tokens_out,
    )
    await repo.set_processing(conn, row["scan_id"], "ready_to_review")


async def _save_values(
    conn: Conn,
    event: dict[str, Any],
    attempt_id: UUID,
    checked: list[tuple[dict[str, Any], str | None, bool]],
    answers: dict[str, dict[str, Any]],
) -> None:
    """One ai_field_value per field of the contract, with its flags (insert-only)."""
    for field, value, fits in checked:
        confidence = answers.get(field["field_key"], {}).get("confidence")
        await repo.save_ai_value(
            conn,
            tenant_id=event["tenant_id"],
            attempt_id=attempt_id,
            field_id=field["id"],
            value=value,
            confidence=confidence,
            flags=flags_for(field, value, confidence, fits),
        )


async def give_up(conn: Conn, event: dict[str, Any]) -> None:
    """The outbox stopped retrying (AI or storage not reachable): the attempt fails."""
    await set_context(conn, tenant_id=event["tenant_id"], is_ea=True)
    row = await repo.attempt_to_run(conn, UUID(event["payload"]["attempt_id"]))
    if row is not None:
        await _end_without_values(conn, row, "failed")
