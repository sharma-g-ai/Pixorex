"""Auto schema selection (standup 26 Nov 2026; contract 2.28): the phone sends the text it read
from each photo (ML Kit OCR) and gets back the equipment type to create the scan with.

The AI proxy compares the text with the unit's published types. A type it names with
confidence MATCH_CONFIDENCE or more is used; otherwise the type the AI designed from the text
is created and published in the unit, so a new kind of product becomes a new schema from its
first scan. The technician never picks a type. Nothing from the text is stored here: the
phone sends it again with upload-complete for the extraction.
A1 (CONSTITUTION BC-03): the prompt and the confidence threshold need human review."""

from typing import Any, Literal
from uuid import UUID

import httpx
from pydantic import BaseModel, Field

from app.auth.context import Session
from app.core.problems import ProblemError
from app.repositories import equipment_types as types_repo
from app.services import ai_proxy
from app.services import equipment_types as types

MATCH_CONFIDENCE = 0.75  # the standup's threshold: below it the label is a new kind of item
MIN_TEXT = 3  # characters read in all photos together; less is a blank or blurred photo


class MatchRequest(BaseModel):
    ocr_texts: list[str] = Field(min_length=1, max_length=ai_proxy.MAX_OCR_TEXTS)


class SchemaMatched(BaseModel):
    equipment_type_id: UUID
    equipment_type_name: str
    outcome: Literal["matched", "created"]
    match_confidence: float | None
    detected_label: str | None


async def _published(session: Session, bu_id: UUID) -> list[dict[str, Any]]:
    rows = await types_repo.page(
        session.conn, bu_id=bu_id, status="published", after=None, limit=10_000
    )
    grouped = await types_repo.fields(session.conn, [r["version_id"] for r in rows])
    return [
        {"id": r["type_id"], "name": r["name"], "fields": grouped[r["version_id"]]} for r in rows
    ]


async def match(
    session: Session,
    bu_id: UUID,
    body: MatchRequest,
    *,
    http: httpx.AsyncClient,
    ai: ai_proxy.AiConfig | None,
) -> SchemaMatched:
    if bu_id not in session.caller.units("field_technician"):
        raise ProblemError(403, "forbidden")
    texts = [" ".join(t.split()) for t in body.ocr_texts]
    if sum(len(t) for t in texts) < MIN_TEXT:
        raise ProblemError(
            422, "label-not-read", "No text could be read. Retake the photos closer to the label."
        )
    if ai is None:
        raise ProblemError(503, "ai-unavailable", "Scanning isn't available right now.")
    published = await _published(session, bu_id)
    try:
        found = await ai_proxy.match_schema(http, ai, texts=body.ocr_texts, types=published)
    except (ai_proxy.AiUnavailableError, TimeoutError):
        raise ProblemError(
            503, "ai-unavailable", "The label couldn't be read right now. Try again."
        ) from None
    if found.matched_type and (found.confidence or 0) >= MATCH_CONFIDENCE:
        chosen = next(t for t in published if t["name"] == found.matched_type)
        return SchemaMatched(
            equipment_type_id=chosen["id"],
            equipment_type_name=str(chosen["name"]),
            outcome="matched",
            match_confidence=found.confidence,
            detected_label=found.detected_label,
        )
    if not found.new_type_name or not found.new_fields:
        raise ProblemError(
            422, "label-not-read", "This label couldn't be read. Retake the photos closer to it."
        )
    fields = [
        types.FieldInput(
            label=str(f["label"]),
            data_type=f["data_type"],
            is_required=False,
            description=f["description"],
        )
        for f in found.new_fields
    ]
    type_id, name = await types.create_from_scan(
        session, bu_id, name=found.new_type_name, fields=fields
    )
    return SchemaMatched(
        equipment_type_id=type_id,
        equipment_type_name=name,
        outcome="created",
        match_confidence=found.confidence,
        detected_label=found.detected_label,
    )
