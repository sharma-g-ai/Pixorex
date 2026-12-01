"""Learning from the unit's approved scans (auto schema selection, ported from
experiment/schema_select/learn.py, 1 Dec 2026).

An approved scan is a plate a person confirmed as type X, with verified field values (the
approved revision's values_json). Two things are learned, for every type and any manufacturer:

1. Captions. Each verified value is found in the plate's OCR text and the caption printed with
   it is taken (H.P. before 25, R.P.M. before 483). Those captions join the type's own captions
   for the OCR evidence, so the next plate of that type that prints them gets the evidence,
   whoever made it.
2. A whole-type profile: the words of all approved plates of a type (no numbers) as one
   document, so a new plate is compared with "motors in general", not one motor.

Shared identity fields (manufacturer, model, serial, date) are never learned from.
In the experiment (293 photos, learning curve with 0-8 approvals per type) this raised the
automatic picks from 2 approved scans per type up, with wrong picks at the same level; a type's
approved scans are only used once it has MIN_APPROVED of them (one plate is too thin a reference).
"""

import re
from collections import Counter, defaultdict
from typing import Any

from app.services.schema_select.catalog import Kind, candidates, captions, shared_field_keys
from app.services.schema_select.evidence import normalise
from app.services.schema_select.exemplars import ExemplarIndex

MIN_APPROVED = 2  # approved scans a type needs before its bank evidence is used
MAX_CAPTION = 20
_ORIGIN = re.compile(r"(MADE|ASSEMBLED|PRODUCT OF)\b")

# One approved scan: (type id, OCR lines, verified values by field_key)
Approved = tuple[str, list[str], dict[str, Any]]


def usable(bank: list[Approved]) -> list[Approved]:
    """Only types with at least MIN_APPROVED approved scans."""
    count = Counter(t for t, _, _ in bank)
    return [b for b in bank if count[b[0]] >= MIN_APPROVED]


def _value_forms(value: str) -> list[str]:
    v = normalise(value)
    forms = [v]
    if re.fullmatch(r"\d+\.\d+", v):
        forms.append(v.replace(".", ","))
    return [f for f in forms if f]


def _clean(caption: str) -> str | None:
    text = re.sub(r"\d+", " ", caption)
    text = re.sub(r"[^\w/%°.\- ]+", " ", text)
    # dots stay: the plate text keeps them (PRESS. MAX), and E2 matches captions as printed
    tokens = [t.strip("-") for t in text.split() if t.strip(".-")]
    tokens = [t for t in tokens if re.search(r"[A-Z]", t)]
    if not tokens:
        return None
    cap = " ".join(tokens[-3:])
    if sum(c.isalpha() for c in cap) < 2 or len(cap) > MAX_CAPTION:
        return None
    return cap


def captions_of(
    ocr_lines: list[str], values: dict[str, Any], skip: set[str], stop: set[str]
) -> set[str]:
    """Captions printed with the plate's verified values (normalised as the evidence compares
    them). stop: captions never learned (those of the shared identity fields)."""
    lines = [normalise(x) for x in ocr_lines]
    found: set[str] = set()
    for key, value in values.items():
        if key in skip or value in (None, "", "true", "false") or len(str(value)) < 2:
            continue
        hit = False
        for form in _value_forms(str(value)):
            for i, line in enumerate(lines):
                pos = line.find(form)
                if pos < 0:
                    continue
                before = line[:pos].strip()
                cap = _clean(before) if before else None
                if cap is None and i > 0 and not re.search(r"\d", lines[i - 1]):
                    cap = _clean(lines[i - 1])
                if (
                    cap
                    and cap not in stop
                    and cap.rstrip(".") not in stop
                    and not _ORIGIN.match(cap)
                ):
                    found.add(cap)
                hit = True
                break
            if hit:
                break
    return found


class Learned:
    def __init__(self, catalog: list[Kind], bank: list[Approved]):
        kinds = candidates(catalog)
        skip = shared_field_keys(kinds)
        stop = {
            normalise(c)
            for k in kinds
            for f in k["fields"]
            if f["field_key"] in skip
            for c in captions(f)
        }
        stop |= {w for c in list(stop) for w in c.split()}  # MFG DATE -> also DATE
        self.by_type: dict[str, set[str]] = defaultdict(set)
        docs: dict[str, list[str]] = defaultdict(list)
        for type_id, lines, values in bank:
            self.by_type[type_id] |= captions_of(lines, values or {}, skip, stop)
            docs[type_id].append(re.sub(r"\d+", " ", " ".join(lines)))
        self.profiles = ExemplarIndex([(t, " ".join(d)) for t, d in docs.items()])

    def captions(self) -> dict[str, set[str]]:
        return dict(self.by_type)

    def profile_scores(self, ocr_lines: list[str]) -> dict[str, float]:
        return self.profiles.scores(re.sub(r"\d+", " ", " ".join(ocr_lines)))
