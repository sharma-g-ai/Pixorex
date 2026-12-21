"""The extraction service that reads a delivery note file (domain-4, intakeDeliveryNote).

Interface used here (to confirm with the extraction owner): POST to SEASTOCK_EXTRACTION_URL as
multipart/form-data with `file` (the document, with its media type) and `pass` ("1", or "2" for the
second pass when the IMO was not read or matched no active vessel). The answer is one JSON object:

    {"dn_number": str | null, "dn_date": "YYYY-MM-DD" | null, "customer_reference": str | null,
     "imo_number": str | null, "vessel_name": str | null,
     "lines": [{"line_no": int >= 1, "article_number": str, "qty_cans": int >= 1}, ...]}

Other keys are kept as they are in delivery_note.extracted_json.
"""

import logging
from dataclasses import dataclass
from datetime import date

import httpx

from ..config import settings
from ..core import Problem, not_configured

log = logging.getLogger("seastock")


def failed(detail: str) -> Problem:
    return Problem(502, "extraction-failed", "The delivery note could not be read", detail)


@dataclass(frozen=True)
class Reading:
    """One extraction pass, checked."""
    raw: dict
    dn_number: str | None
    dn_date: date | None
    customer_reference: str | None
    imo_number: str | None
    vessel_name: str | None
    lines: list[dict]


def _text(raw: dict, key: str) -> str | None:
    value = raw.get(key)
    if value is None:
        return None
    if not isinstance(value, str | int):
        raise failed(f"{key} is not text")
    return str(value).strip() or None


def _positive(value, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise failed(f"{name} is not a whole number of at least 1")
    return value


def parse(raw) -> Reading:
    """Checks the service's answer. Anything off is a failed extraction: nothing is stored."""
    if not isinstance(raw, dict):
        raise failed("The answer is not a JSON object")
    day = _text(raw, "dn_date")
    try:
        dn_date = date.fromisoformat(day) if day else None
    except ValueError as error:
        raise failed("dn_date is not YYYY-MM-DD") from error
    lines, seen = [], set()
    if not isinstance(raw.get("lines", []), list):
        raise failed("lines is not a list")
    for index, line in enumerate(raw.get("lines", []), start=1):
        if not isinstance(line, dict):
            raise failed(f"Line {index} is not an object")
        line_no = _positive(line.get("line_no"), f"Line {index} line_no")
        if line_no in seen:
            raise failed(f"Line number {line_no} is repeated")
        seen.add(line_no)
        number = _text(line, "article_number")
        if not number:
            raise failed(f"Line {line_no} has no article number")
        lines.append({"line_no": line_no, "article_number": number, "qty_cans": _positive(line.get("qty_cans"), f"Line {line_no} qty_cans")})
    return Reading(raw, _text(raw, "dn_number"), dn_date, _text(raw, "customer_reference"), _text(raw, "imo_number"),
                   _text(raw, "vessel_name"), lines)


class Extractor:
    def __init__(self, url: str, http: httpx.Client | None = None):
        self.url = url
        self.http = http or httpx.Client(timeout=httpx.Timeout(120.0))

    def read(self, data: bytes, filename: str, content_type: str, pass_no: int) -> Reading:
        try:
            answer = self.http.post(self.url, files={"file": (filename, data, content_type)}, data={"pass": str(pass_no)})
            answer.raise_for_status()
            return parse(answer.json())
        except (httpx.HTTPError, ValueError) as error:
            log.warning("Extraction pass %s failed: %s", pass_no, error)
            raise failed("The extraction service did not answer") from error


def provide_extractor() -> Extractor:
    url = settings().extraction_url
    if not url:
        raise not_configured("extraction")
    return Extractor(url)
