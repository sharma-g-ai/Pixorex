"""The sealed ML Kit text a phone sends on the text track (offline capture pilot).

One request per scan carries every photo slot's OCR sidecar: blocks, ordered lines with IDs and
normalised boxes, decoded barcodes with their boxes, and the SHA-256 of the JPEG the text was
read from. The server keeps it in PostgreSQL (scan_photo_ocr) so extraction never reads MinIO.

Every size limit is a setting (PIXOREX_OCR_*), recorded with each gate run.
Label text is untrusted evidence: it is stored and passed on as data, never as instructions.
"""

import hashlib
import json
from functools import lru_cache
from typing import Annotated, Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

FORMAT_VERSION = 1
Sha256 = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
EntryId = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9._:-]{1,40}$")]
Box = Annotated[list[float], Field(min_length=4, max_length=4)]


class OcrLimits(BaseSettings):
    """Sidecar limits from proposal 0.3 (Runtime settings)."""

    model_config = SettingsConfigDict(env_prefix="PIXOREX_OCR_", frozen=True, extra="ignore")

    sidecar_max_photo_bytes: int = 64 * 1024
    sidecar_max_scan_bytes: int = 128 * 1024
    sidecar_max_lines: int = 400  # per photo
    sidecar_max_barcodes: int = 32  # per photo
    sidecar_max_entry_chars: int = 1024
    # Given to each job's retry window when it is queued or redriven.
    ambiguous_allowance: int = 2  # provider calls with an unclear outcome
    malformed_allowance: int = 1  # free retries after a malformed answer


@lru_cache
def limits() -> OcrLimits:
    return OcrLimits()


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Line(_Strict):
    id: EntryId
    text: str
    box: Box | None = None


class Block(_Strict):
    id: EntryId
    box: Box | None = None
    lines: list[Line]


class Barcode(_Strict):
    id: EntryId
    symbology: Annotated[str, StringConstraints(pattern=r"^[a-z0-9_]{2,20}$")]
    raw: str
    box: Box | None = None


KeptReason = Annotated[
    str,
    StringConstraints(pattern=r"^(label_damaged|cannot_get_closer|reflective_surface|other)$"),
]


class PreGate(_Strict):
    """The capture pre-gate's scores, and the technician's reason when they kept a photo the
    pre-gate warned about. Reaches the reviewer with the scan."""

    scores: dict[str, float] = Field(default_factory=dict)
    kept_reason: KeptReason | None = None


class PhotoText(_Strict):
    photo_no: int = Field(ge=1, le=4)
    jpeg_sha256: Sha256
    width: int | None = Field(default=None, ge=1)
    height: int | None = Field(default=None, ge=1)
    blocks: list[Block] = Field(default_factory=list)
    barcodes: list[Barcode] = Field(default_factory=list)
    pre_gate: PreGate | None = None

    def lines(self) -> list[Line]:
        return [line for block in self.blocks for line in block.lines]


class SealedText(_Strict):
    format_version: int
    contract_id: UUID
    photos: list[PhotoText] = Field(min_length=1, max_length=4)
    # Kept as unreadable on the phone (proposal 0.3, step 4): the same call declares the photo
    # digests, with no extraction job; the scan skips the model and goes to the BU Admin.
    unreadable: bool = False
    unreadable_reason: KeptReason | None = None

    @model_validator(mode="after")
    def _well_formed(self) -> "SealedText":
        if self.format_version != FORMAT_VERSION:
            raise ValueError(f"format_version must be {FORMAT_VERSION}")
        if self.unreadable != (self.unreadable_reason is not None):
            raise ValueError("unreadable_reason goes with unreadable, and only with it")
        numbers = [p.photo_no for p in self.photos]
        if numbers != list(range(1, len(numbers) + 1)):
            raise ValueError("photos must be numbered 1..n, in order, with no gap")
        seen: set[str] = set()
        for photo in self.photos:
            ids = [b.id for b in photo.blocks] + [ln.id for ln in photo.lines()]
            ids += [c.id for c in photo.barcodes]
            for entry_id in ids:
                if entry_id in seen:
                    raise ValueError(f"entry id {entry_id} is used twice")
                seen.add(entry_id)
        return self


def _size(value: Any) -> int:
    return len(json.dumps(value, separators=(",", ":"), ensure_ascii=False).encode())


def limit_problems(sealed: SealedText, raw_size: int, cap: OcrLimits) -> list[str]:
    """Which limits the sealed text breaks (empty when it fits)."""
    problems: list[str] = []
    if raw_size > cap.sidecar_max_scan_bytes:
        problems.append(f"the sealed text is over {cap.sidecar_max_scan_bytes} bytes")
    for photo in sealed.photos:
        lines = photo.lines()
        if _size(photo.model_dump(mode="json")) > cap.sidecar_max_photo_bytes:
            problems.append(
                f"photo {photo.photo_no}: text is over {cap.sidecar_max_photo_bytes} bytes"
            )
        if len(lines) > cap.sidecar_max_lines:
            problems.append(f"photo {photo.photo_no}: more than {cap.sidecar_max_lines} lines")
        if len(photo.barcodes) > cap.sidecar_max_barcodes:
            problems.append(
                f"photo {photo.photo_no}: more than {cap.sidecar_max_barcodes} barcodes"
            )
        longest = max([len(ln.text) for ln in lines] + [len(c.raw) for c in photo.barcodes] + [0])
        if longest > cap.sidecar_max_entry_chars:
            problems.append(
                f"photo {photo.photo_no}: an entry is over {cap.sidecar_max_entry_chars} characters"
            )
    return problems


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def is_blank(sealed: SealedText) -> bool:
    """No lines and no barcodes on any photo: nothing for the model to read."""
    return all(not p.lines() and not p.barcodes for p in sealed.photos)
