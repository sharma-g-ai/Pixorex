"""GS1 barcode parsing for the offline capture pilot (proposal 0.3, Barcodes and label evidence).

Barcodes are parsed by standard on the server; which barcode may fill which field is data on
each field definition (field_definition.barcode_sources), never a rule in code.

- GTINs from EAN-13, UPC-A, EAN-8 and GS1 (01) must pass their check digit. A value that fails
  is kept as review evidence and fills no field.
- GS1 element strings are read from the raw decode (FNC1 as ASCII 29, a ]C1 / ]d2 / ]Q3
  symbology prefix, or the bracketed human form "(01)...(10)...").
- GS1 Digital Link URLs in QR codes are recognised: /01/<gtin>/10/<batch>?17=<date>.
- A (17) or (15) date with day 00 means the last day of that month.
- Anything else (vendor payloads) is evidence only.
"""

import calendar
import re
from dataclasses import dataclass, field
from datetime import date
from typing import Any
from urllib.parse import parse_qsl, unquote, urlsplit

GS = "\x1d"
GTIN_SYMBOLOGIES = {"ean13", "upca", "ean8", "upce"}
# Application identifiers with a fixed length (value digits after the AI).
FIXED = {
    "00": 18,
    "01": 14,
    "02": 14,
    "11": 6,
    "12": 6,
    "13": 6,
    "15": 6,
    "16": 6,
    "17": 6,
    "20": 2,
}
# Variable-length identifiers the pilot reads, with their maximum length.
VARIABLE = {
    "10": 20,
    "21": 20,
    "22": 20,
    "240": 30,
    "241": 30,
    "250": 30,
    "30": 8,
    "37": 8,
    "400": 30,
    "90": 30,
}
DATE_AIS = {"11", "12", "13", "15", "16", "17"}
_BRACKETED = re.compile(r"\((\d{2,4})\)([^(]*)")
_SYMBOLOGY_PREFIX = re.compile(r"^\][A-Za-z]\d")


def check_digit_ok(digits: str) -> bool:
    """The GS1 mod-10 check digit of a GTIN-8/12/13/14 (or SSCC)."""
    if not digits.isdigit() or len(digits) < 2:
        return False
    body, check = digits[:-1], int(digits[-1])
    total = sum(int(d) * (3 if i % 2 == 0 else 1) for i, d in enumerate(reversed(body)))
    return (10 - total % 10) % 10 == check


def gtin14(digits: str) -> str:
    """A GTIN padded to 14 digits, for comparison (the stored value keeps its leading zeros)."""
    return digits.zfill(14)


def gs1_date(value: str) -> date | None:
    """YYMMDD as GS1 dates are written; day 00 is the end of the month. The century follows
    the GS1 sliding window, simplified to 2000-2099 for the pilot."""
    if len(value) != 6 or not value.isdigit():
        return None
    year, month, day = 2000 + int(value[:2]), int(value[2:4]), int(value[4:])
    if not 1 <= month <= 12:
        return None
    if day == 0:
        day = calendar.monthrange(year, month)[1]
    try:
        return date(year, month, day)
    except ValueError:
        return None


@dataclass
class Parsed:
    """What one decoded barcode means: GS1 element strings, or evidence only."""

    symbology: str
    raw: str
    kind: str  # gtin, gs1, digital_link, other
    elements: dict[str, str] = field(default_factory=dict)  # AI -> value
    valid: bool = True  # False: a GTIN or element string that failed its checks
    problems: list[str] = field(default_factory=list)

    def as_evidence(self) -> dict[str, Any]:
        out: dict[str, Any] = {"symbology": self.symbology, "kind": self.kind, "valid": self.valid}
        if self.elements:
            out["elements"] = dict(self.elements)
            dated = {ai: gs1_date(v) for ai, v in self.elements.items() if ai in DATE_AIS}
            out["dates"] = {ai: d.isoformat() for ai, d in dated.items() if d is not None}
        if self.problems:
            out["problems"] = list(self.problems)
        return out


def _ai_at(text: str, i: int) -> str | None:
    for size in (2, 3, 4):
        ai = text[i : i + size]
        if ai in FIXED or ai in VARIABLE:
            return ai
    return None


def parse_element_string(text: str) -> dict[str, str] | None:
    """GS1 element strings from an unbracketed FNC1 string; None if it isn't one."""
    elements: dict[str, str] = {}
    i = 0
    while i < len(text):
        if text[i] == GS:
            i += 1
            continue
        ai = _ai_at(text, i)
        if ai is None:
            return None
        i += len(ai)
        if ai in FIXED:
            value = text[i : i + FIXED[ai]]
            if len(value) != FIXED[ai] or not value.isdigit():
                return None
            i += FIXED[ai]
        else:
            end = text.find(GS, i)
            end = len(text) if end == -1 else end
            value = text[i:end]
            if not value or len(value) > VARIABLE[ai]:
                return None
            i = end
        elements[ai] = value
    return elements or None


def _bracketed(text: str) -> dict[str, str] | None:
    pairs = _BRACKETED.findall(text)
    if not pairs or "".join(f"({a}){v}" for a, v in pairs) != text.strip():
        return None
    return {ai: value.strip() for ai, value in pairs}


def _digital_link(text: str) -> dict[str, str] | None:
    try:
        url = urlsplit(text)
    except ValueError:
        return None
    if url.scheme not in ("http", "https") or not url.netloc:
        return None
    parts = [unquote(p) for p in url.path.split("/") if p]
    try:
        start = parts.index("01")
    except ValueError:
        return None
    elements: dict[str, str] = {}
    pairs = parts[start:]
    for k in range(0, len(pairs) - 1, 2):
        elements[pairs[k]] = pairs[k + 1]
    for key, value in parse_qsl(url.query):
        if key.isdigit():
            elements[key] = value
    return elements if "01" in elements else None


def _check(parsed: Parsed) -> Parsed:
    gtin = parsed.elements.get("01")
    if gtin is not None and not (len(gtin) == 14 and check_digit_ok(gtin)):
        parsed.valid = False
        parsed.problems.append("gtin_check_digit")
    for ai in DATE_AIS & parsed.elements.keys():
        if gs1_date(parsed.elements[ai]) is None:
            parsed.valid = False
            parsed.problems.append(f"bad_date_{ai}")
    return parsed


def parse(symbology: str, raw: str) -> Parsed:
    """Parses one decoded barcode as ML Kit reported it (symbology in lower case, such as
    ean13, upca, code128, datamatrix, qr)."""
    symbology = symbology.lower()
    if symbology in GTIN_SYMBOLOGIES:
        digits = raw.strip()
        ok = digits.isdigit() and len(digits) in (8, 12, 13) and check_digit_ok(digits)
        return Parsed(
            symbology,
            raw,
            "gtin",
            {"01": gtin14(digits)} if ok else {},
            valid=ok,
            problems=[] if ok else ["gtin_check_digit"],
        )
    text = _SYMBOLOGY_PREFIX.sub("", raw.strip())
    link = _digital_link(text) if symbology == "qr" else None
    if link is not None:
        return _check(Parsed(symbology, raw, "digital_link", link))
    elements = _bracketed(text) or (
        parse_element_string(text) if (GS in text or raw.startswith("]")) else None
    )
    if elements is not None:
        return _check(Parsed(symbology, raw, "gs1", elements))
    return Parsed(symbology, raw, "other")


def value_for(parsed: Parsed, ai: str) -> str | None:
    """The value a barcode gives for one application identifier, as a field stores it: GTINs
    as decoded (leading zeros kept), dates as YYYY-MM-DD, other values as printed."""
    if not parsed.valid or ai not in parsed.elements:
        return None
    if ai == "01" and parsed.kind == "gtin":
        return parsed.raw.strip()
    if ai in DATE_AIS:
        when = gs1_date(parsed.elements[ai])
        return when.isoformat() if when else None
    return parsed.elements[ai]


def allowed(sources: list[dict[str, Any]], parsed: Parsed, ai: str) -> bool:
    """Whether a field's barcode_sources let this barcode fill it through this AI. An entry is
    {"ai": "01", "symbologies": ["ean13", "upca"]}; symbologies may be left out (any)."""
    for entry in sources:
        if entry.get("ai") != ai:
            continue
        symbologies = entry.get("symbologies")
        if not symbologies or parsed.symbology in {s.lower() for s in symbologies}:
            return True
    return False


def same_value(ai: str, stored: str, given: str) -> bool:
    """Whether a model's value matches the barcode's exactly (GTINs compared at 14 digits)."""
    if ai == "01":
        return given.isdigit() and gtin14(given) == gtin14(stored)
    return given.strip() == stored
