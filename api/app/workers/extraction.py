"""AI extraction of a scan (PRD FR-4.4-4.9, contract 2.23; outbox event "extraction.run").

The worker reads the scan's photos from MinIO, sends them through the AI proxy with the
fields of the scan's pinned contract, and stores one ai_field_value per field (insert-only).
Then the attempt is succeeded, failed or timed_out, and the scan moves on:
ready_to_review on success; failed, or retake_required once all 3 attempts are used.

The outbox does not hold a transaction open for the whole AI call (see outbox.Leased): prepare
reads what the call needs while the event is claimed, call reads the photos and asks the
provider with no database connection open, and finish saves the outcome in a second short
transaction, after checking again that the attempt is still queued and the scan still wants it.

Flags (FR-4.7; how each applies is our reading, the PRD only names them):
- missing_required: a required field came back empty;
- no_confidence: a value without a confidence score;
- low_confidence: confidence below the field's flag_below_confidence (equal is not flagged);
- format_failed: the value doesn't fit the data type (number, date, boolean, dropdown
  choice).
critical_not_found is no longer set: "critical" was removed by the 18 Nov 2026 change
request (old scans keep it). The field's description goes to the AI with its label and type.
A1 (CONSTITUTION BC-03): prompt, injection defence and attempt budget need human review.

AUTO SCHEMA SELECTION (experiment build, Nov 2026). A scan now starts as the unit's "Other
equipment" type (the phone no longer asks for a type). For such a scan's first attempt (or a
retry of it) the worker selects the type first (app/services/schema_select):
OCR quality gate -> the vision model's reading and pick + OCR evidence + similar approved
scans -> calibrated probabilities -> auto / ask / not listed. On "auto" the scan switches to
that type and its contract and is extracted with it in the same attempt; on "ask" and "not
listed" it is extracted as Other equipment and the phone lets the technician choose (an
ordinary re-extract). The verdict and the OCR text are saved as type_selection.json next to
the photos. A re-extract to a type the technician chose runs the existing path unchanged."""

import asyncio
import json
import re
import time
from dataclasses import dataclass
from dataclasses import field as dc_field
from datetime import UTC, date, datetime
from typing import Any
from uuid import UUID

import httpx
import structlog

from app.auth.context import set_context
from app.core import storage
from app.core.db import Conn
from app.repositories import audit
from app.repositories import scans as repo
from app.repositories import type_selection as selection_repo
from app.services import ai_proxy, schema_select
from app.services.schema_select.catalog import CATCH_ALL_NAME, catch_all, is_catch_all
from app.services.schema_select.classify import Classifier
from app.services.schema_select.learn import Approved
from app.services.schema_select.postcheck import fit
from app.workers.export_files import storage_config
from app.workers.settings import WorkerSettings

_log = structlog.get_logger("pixorex.worker.extraction")
MAX_ATTEMPTS = 3
NUMBER = re.compile(r"[-+]?\d+(?:[.,]\d+)?")
BOOLEANS = {"true": "true", "false": "false", "yes": "true", "no": "false"}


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


def _photo_mime(image: bytes) -> str:
    return "image/png" if image.startswith(b"\x89PNG") else "image/jpeg"


async def _end_without_values(conn: Conn, row: dict[str, Any], status: str) -> None:
    """A failed or timed-out attempt; the scan is failed, or needs a retake after 3."""
    await repo.finish_attempt(conn, row["attempt_id"], status=status)
    if row["review_status"] == "draft" and row["processing_status"] == "extracting":
        done = row["attempt_no"] >= MAX_ATTEMPTS
        await repo.set_processing(conn, row["scan_id"], "retake_required" if done else "failed")


def _same_name(name: str) -> str:
    return " ".join(name.split()).casefold()


def _type_named(types: dict[str, UUID], name: str | None) -> UUID | None:
    """The unit's published type the AI named, ignoring case and extra spaces."""
    if not name:
        return None
    wanted = _same_name(name)
    return next((tid for tname, tid in types.items() if _same_name(tname) == wanted), None)


LEASE_MARGIN_S = 30.0  # the lease is the AI timeout plus this: photo reads and two short writes
DEADLINE_MARGIN_S = 10.0  # the whole AI call may take the AI timeout plus this, at most


def lease_s(settings: WorkerSettings) -> float:
    """How long the outbox keeps other workers off the event while the AI call runs."""
    return settings.ai_timeout_s + LEASE_MARGIN_S


@dataclass(frozen=True)
class SelectionJob:
    """AUTO SCHEMA SELECTION: what the type selection needs, read while the event was claimed."""

    catalog: list[dict[str, Any]]  # the unit's published types with contracts and fields
    record_key: str  # where type_selection.json goes (next to the photos)
    # (selection record key, type id, verified values) of the unit's approved scans
    bank: list[tuple[str, str, dict[str, Any]]]


@dataclass(frozen=True)
class Job:
    """What the AI call needs, read while the event was claimed."""

    attempt_id: UUID
    attempt_no: int
    type_name: str
    instructions: str | None
    fields: list[dict[str, Any]]
    types: dict[str, UUID]
    photo_keys: list[str]
    config: ai_proxy.AiConfig
    files: storage.StorageConfig
    queue_wait_ms: int | None
    selection: SelectionJob | None = (
        None  # AUTO SCHEMA SELECTION: set when the type is chosen first
    )


@dataclass(frozen=True)
class Outcome:
    """How the AI call ended: succeeded (with the result), failed, timed_out, or (AUTO SCHEMA
    SELECTION) retake when the photos are unreadable."""

    status: str
    result: ai_proxy.Extraction | None = None
    # AUTO SCHEMA SELECTION: the type the values were read with, when it was selected first.
    kind: dict[str, Any] | None = None
    verdict: dict[str, Any] = dc_field(default_factory=dict)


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
    if row["review_status"] != "draft" or row["processing_status"] != "extracting":
        await repo.finish_attempt(conn, row["attempt_id"], status="failed")
        return None  # discarded or closed meanwhile: nothing to extract for
    config, files = ai_config(settings), storage_config(settings)
    if config is None or files is None:
        # Retried with backoff by the outbox; after the last try the attempt fails.
        raise LookupError("AI or photo storage is not configured (PIXOREX_OPENAI_*, MINIO_*)")
    # AUTO SCHEMA SELECTION: a scan still on "Other equipment" whose first attempt (or a retry
    # of it) runs now gets its type selected first. A re-extract keeps the technician's choice.
    selection = None
    trigger = await selection_repo.attempt_trigger(conn, row["attempt_id"])
    # GAPS FIX (1 Dec 2026): an asked attempt run again with the technician's choice
    # (chooseScanType) is extracted as chosen, even when they kept Other equipment.
    # PREVIOUS VERSION: the same condition without `not type_chosen`.
    type_chosen = bool((event.get("payload") or {}).get("type_chosen"))
    if (
        " ".join(row["type_name"].split()).casefold() == CATCH_ALL_NAME.casefold()
        and trigger in ("first", "retry")
        and not type_chosen
    ):
        catalog = await selection_repo.unit_catalog(conn, row["bu_id"])
        bank = [
            (
                schema_select.selection_key(s["tenant_id"], s["bu_id"], s["scan_id"]),
                str(s["equipment_type_id"]),
                s["values_json"] if isinstance(s["values_json"], dict) else {},
            )
            for s in await selection_repo.approved_scans(conn, row["bu_id"])
        ]
        selection = SelectionJob(
            catalog=catalog,
            record_key=schema_select.selection_key(
                event["tenant_id"], row["bu_id"], row["scan_id"]
            ),
            bank=bank,
        )
    return Job(
        attempt_id=row["attempt_id"],
        attempt_no=row["attempt_no"],
        type_name=row["type_name"],
        instructions=row["prompt_instructions"],
        fields=await repo.contract_fields(conn, row["contract_id"]),
        types=await repo.published_types(conn, row["bu_id"]),
        photo_keys=[p["object_key"] for p in await repo.photos(conn, row["scan_id"])],
        config=config,
        files=files,
        queue_wait_ms=event.get("waited_ms"),
        selection=selection,
    )


async def call(settings: WorkerSettings, job: Job) -> Outcome:
    """Step 2 of 3, with no database connection open: reads the photos and asks the provider.
    A storage error is raised (the outbox retries it); the provider's failures are an outcome."""
    photos = [
        (image, _photo_mime(image))
        for image in [await storage.get(job.files, key) for key in job.photo_keys]
    ]
    if job.selection is not None:  # AUTO SCHEMA SELECTION: choose the type first
        return await _select_then_extract(settings, job, job.selection, photos)
    started = time.monotonic()
    try:
        async with (
            asyncio.timeout(settings.ai_timeout_s + DEADLINE_MARGIN_S),  # ends before the lease
            httpx.AsyncClient() as http,
        ):
            result = await ai_proxy.extract(
                http,
                job.config,
                photos=photos,
                type_name=job.type_name,
                fields=job.fields,
                type_names=sorted(job.types),
                extra_instructions=job.instructions,
            )
    except TimeoutError:
        outcome = Outcome("timed_out")
    except ai_proxy.AiUnavailableError as exc:
        _log.warning("extraction_failed", reason=str(exc))
        outcome = Outcome("failed")
    else:
        outcome = Outcome("succeeded", result)
    _log_timing(job, outcome.status, started)
    return outcome


# AUTO SCHEMA SELECTION ---------------------------------------------------------------------

# OCR lines of approved scans, by selection record key. Approved scans do not change, so each
# worker process reads a record once.
_BANK_LINES: dict[str, list[str]] = {}


async def _bank(
    files: storage.StorageConfig, bank: list[tuple[str, str, dict[str, Any]]]
) -> list[Approved]:
    """The unit's approved scans that have a selection record (older scans have none), with
    their OCR lines and verified values, for learning from them (schema_select.learn)."""
    out: list[Approved] = []
    for key, type_id, values in bank:
        if key not in _BANK_LINES:
            try:
                record = json.loads(await storage.get(files, key))
                _BANK_LINES[key] = [str(x) for x in record.get("ocr_lines") or []]
            except Exception:  # no record for this scan (taken before auto selection)
                _BANK_LINES[key] = []
        if _BANK_LINES[key]:
            out.append((type_id, _BANK_LINES[key], values))
    return out


# PREVIOUS VERSION (before learning from approved scans, 1 Dec 2026): text only, compared
# plate by plate.
# _BANK_TEXT: dict[str, str] = {}
#
#
# async def _bank(files: storage.StorageConfig, bank: list[tuple[str, str]]) -> ExemplarIndex:
#     out = []
#     for key, type_id in bank:
#         if key not in _BANK_TEXT:
#             try:
#                 record = json.loads(await storage.get(files, key))
#                 _BANK_TEXT[key] = " ".join(record.get("ocr_lines") or [])
#             except Exception:
#                 _BANK_TEXT[key] = ""
#         if _BANK_TEXT[key]:
#             out.append((type_id, _BANK_TEXT[key]))
#     return ExemplarIndex(out)


async def _save_record(job: Job, sel: SelectionJob, record: dict[str, Any]) -> None:
    record = {
        "version": 1,
        "saved_at": datetime.now(UTC).isoformat(),
        "attempt_no": job.attempt_no,
        **record,
    }
    body = json.dumps(record, ensure_ascii=False, default=str).encode()
    await storage.put(job.files, sel.record_key, body, "application/json")


async def _select_then_extract(
    settings: WorkerSettings, job: Job, sel: SelectionJob, photos: list[tuple[bytes, str]]
) -> Outcome:
    """Quality gate -> type selection -> extraction with the chosen type -> post-check."""
    started = time.monotonic()
    names = {str(k["id"]): str(k["name"]) for k in sel.catalog}
    other = catch_all(sel.catalog)
    try:
        async with (
            asyncio.timeout(settings.ai_timeout_s + DEADLINE_MARGIN_S),
            httpx.AsyncClient() as http,
        ):
            # SPEED-UP (1 Dec 2026): the OCR (CPU) runs while the model classifies (GPU); an
            # unreadable photo cancels the classification.
            # PREVIOUS VERSION (one after the other):
            # ocr = await ai_proxy.read_text(http, job.config, photos=[p for p, _ in photos])
            # ... quality gate ...
            # raw = await ai_proxy.classify(
            #     http, job.config, prompt=classifier.prompt, photos=photos
            # )
            classifier = Classifier(sel.catalog)
            classifying = asyncio.create_task(
                ai_proxy.classify(http, job.config, prompt=classifier.prompt, photos=photos)
            )
            try:
                ocr = await ai_proxy.read_text(http, job.config, photos=[p for p, _ in photos])
            except BaseException:
                classifying.cancel()
                raise
            gate = schema_select.quality(ocr)
            lines = [line for p in ocr for line in p.get("lines") or []]
            if not gate.ok:
                classifying.cancel()
                await _save_record(
                    job, sel, {"action": "retake", "quality": gate.__dict__, "ocr_lines": lines}
                )
                _log_timing(job, "retake", started)
                return Outcome("retake", verdict={"action": "retake", "reason": gate.reason})
            raw = await classifying
            reading = classifier.parse(raw)
            bank = await _bank(job.files, sel.bank)
            chosen = schema_select.select(sel.catalog, reading, lines, bank)
            verdict = chosen.verdict
            if verdict.action == "auto" and verdict.type_id is not None:
                kind = next(k for k in sel.catalog if str(k["id"]) == verdict.type_id)
            else:
                kind = (
                    other
                    if other is not None
                    else {"id": None, "name": job.type_name, "fields": job.fields}
                )
            if verdict.action == "ask":
                # SPEED-UP (1 Dec 2026): not sure of the type, so the fields are read once, after
                # the technician chooses (re-extract), instead of first as Other equipment.
                # PREVIOUS VERSION: extracted as Other equipment here as well.
                result = ai_proxy.Extraction({}, None, None, None, None, None)
            else:
                result = await ai_proxy.extract(
                    http,
                    job.config,
                    photos=photos,
                    type_name=str(kind["name"]),
                    fields=list(kind["fields"]),
                    type_names=[],  # the type is already chosen: no second guess
                    extra_instructions=job.instructions,
                )
    except TimeoutError:
        _log_timing(job, "timed_out", started)
        return Outcome("timed_out")
    except ai_proxy.AiUnavailableError as exc:
        _log.warning("extraction_failed", reason=str(exc))
        _log_timing(job, "failed", started)
        return Outcome("failed")
    values = {k: v.get("value") for k, v in result.fields.items()}
    check = None if is_catch_all(kind) else fit(list(kind["fields"]), values)
    summary = {
        "action": verdict.action,
        "reason": verdict.reason,
        "p_top": round(verdict.p_top, 3),
        "chosen_type_id": str(kind["id"]) if kind.get("id") else None,
        "chosen_type_name": kind["name"],
        "options": [{"type_id": t, "name": names.get(t, t)} for t in verdict.options],
        "probabilities": [
            {
                "type_id": None if t == "none" else t,
                "name": "Not listed" if t == "none" else names.get(t, t),
                "p": p,
            }
            for t, p in verdict.probabilities
        ],
        "check_type": None
        if check is None
        else {"raised": check.check_type, "reason": check.reason},
        "title": reading.title,
        "extracted": verdict.action != "ask",  # on "ask" the fields are read after the choice
    }
    await _save_record(
        job,
        sel,
        {**summary, "quality": gate.__dict__, "evidence": chosen.evidence, "ocr_lines": lines},
    )
    _log.info(
        "type_selected",
        action=verdict.action,
        p_top=round(verdict.p_top, 3),
        mode=chosen.evidence.get("mode"),
    )
    _log_timing(job, "succeeded", started)
    return Outcome("succeeded", result, kind=kind, verdict=summary)


async def finish(conn: Conn, event: dict[str, Any], job: Job, outcome: Outcome) -> None:
    """Step 3 of 3, in a second short transaction: locks the attempt again and saves the
    outcome, unless someone else has finished it or the scan no longer wants it."""
    await set_context(conn, tenant_id=event["tenant_id"], is_ea=True)
    row = await repo.attempt_to_run(conn, job.attempt_id)
    if row is None:
        return  # a second worker saved its result first (this lease had run out)
    if row["review_status"] != "draft" or row["processing_status"] != "extracting":
        await repo.finish_attempt(conn, row["attempt_id"], status="failed")
        return  # discarded or closed during the call: nothing to save
    result = outcome.result
    if outcome.status == "retake":
        # AUTO SCHEMA SELECTION: the photos are unreadable (quality gate). Nothing is guessed
        # from them: the technician retakes the photos (a new, linked scan).
        await repo.finish_attempt(conn, row["attempt_id"], status="failed")
        await repo.set_processing(conn, row["scan_id"], "retake_required")
        return
    if result is None:
        await _end_without_values(conn, row, outcome.status)
        return
    # AUTO SCHEMA SELECTION: the values were read with the selected type's fields; on an
    # automatic pick the scan and this attempt move to that type's contract.
    fields = job.fields
    asked = outcome.kind is not None and outcome.verdict.get("action") == "ask"
    if asked:
        fields = []  # SPEED-UP: nothing read yet; the technician's choice is extracted next
    elif outcome.kind is not None and outcome.kind.get("id") is not None:
        fields = list(outcome.kind["fields"])
        if outcome.kind["id"] != row["equipment_type_id"]:
            await repo.set_type(
                conn, row["scan_id"], outcome.kind["id"], outcome.kind["contract_id"]
            )
            await selection_repo.set_attempt_contract(
                conn, row["attempt_id"], outcome.kind["contract_id"]
            )
            # GAPS FIX (1 Dec 2026): the automatic type change is audited, in the same
            # transaction as the change (a system action: no user made it).
            await audit.record(
                conn,
                tenant_id=event["tenant_id"],
                actor_user_id=None,
                bu_id=row["bu_id"],
                category="review",
                action="scan.type_selected",
                summary=(
                    f"Equipment type of {await selection_repo.record_no(conn, row['scan_id'])}"
                    f" set to {outcome.kind['name']} from the photos"
                    f" (probability {outcome.verdict.get('p_top')})"
                ),
                object_type="scan",
                object_id=row["scan_id"],
            )
    checked = [
        (field, *checked_value(field, result.fields.get(field["field_key"], {}).get("value")))
        for field in fields
    ]
    suggested_id = _type_named(job.types, result.suggested_type)
    if outcome.kind is not None:
        # AUTO SCHEMA SELECTION: the suggestion is the selection's own pick (none when it asked
        # or found no type), so the old type-mismatch screen does not compete with the
        # choose-type screen.
        picked = outcome.verdict.get("chosen_type_id")
        suggested_id = UUID(picked) if outcome.verdict.get("action") == "auto" and picked else None
    other_type = suggested_id is not None and suggested_id != row["equipment_type_id"]
    if outcome.kind is not None:
        other_type = False
    if not asked and fields and all(value is None for _, value, _ in checked) and not other_type:
        # Nothing was read at all (a blank screen, a photo of something that isn't a label):
        # a failed attempt, so the technician gets Retry (up to 3 tries) or Retake. A label of
        # another type published in the unit is not this: none of the chosen type's fields are
        # on it, and the app asks to re-extract it as that type (type mismatch, screen 54).
        _log.warning("extraction_nothing_read", attempt_no=job.attempt_no)
        await _end_without_values(conn, row, "failed")
        return
    for field, value, fits in checked:
        item = result.fields.get(field["field_key"], {})
        confidence = item.get("confidence")
        await repo.save_ai_value(
            conn,
            tenant_id=event["tenant_id"],
            attempt_id=job.attempt_id,
            field_id=field["id"],
            value=value,
            confidence=confidence,
            flags=flags_for(field, value, confidence, fits),
        )
    detected, confidence_of_type = result.detected_label, result.type_confidence
    if outcome.kind is not None:  # AUTO SCHEMA SELECTION: the selection's title and probability
        detected = outcome.verdict.get("title") or detected
        confidence_of_type = outcome.verdict.get("p_top")
    await repo.finish_attempt(
        conn,
        job.attempt_id,
        status="succeeded",
        detected_label=detected,
        suggested_type_id=suggested_id,
        suggestion_confidence=confidence_of_type,
        tokens_in=result.tokens_in,
        tokens_out=result.tokens_out,
    )
    # OLD PIPELINE (before auto schema selection): the same call, always with the extraction's
    # own type guess.
    # await repo.finish_attempt(
    #     conn,
    #     job.attempt_id,
    #     status="succeeded",
    #     detected_label=result.detected_label,
    #     suggested_type_id=suggested_id,
    #     suggestion_confidence=result.type_confidence,
    #     tokens_in=result.tokens_in,
    #     tokens_out=result.tokens_out,
    # )
    await repo.set_processing(conn, row["scan_id"], "ready_to_review")


async def give_up(conn: Conn, event: dict[str, Any]) -> None:
    """The outbox stopped retrying (AI or storage not reachable): the attempt fails."""
    await set_context(conn, tenant_id=event["tenant_id"], is_ea=True)
    row = await repo.attempt_to_run(conn, UUID(event["payload"]["attempt_id"]))
    if row is not None:
        await _end_without_values(conn, row, "failed")
