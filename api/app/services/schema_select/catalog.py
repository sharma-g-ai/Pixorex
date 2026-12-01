"""The unit's published equipment types as the selection sees them (auto schema selection).

A type is {"id", "name", "contract_id", "fields": [{"field_key", "label", "data_type",
"description", "is_required", ...}]}. Everything is read from the schema data, so a new type
needs no code: captions come from the field descriptions ("after a caption such as S/N"),
units from the labels' brackets, the type's head noun from its name.

"Other equipment" is the catch-all: a normal published type with this reserved name. It is
never a classification answer, only where scans no type fits are saved.
"""

import re
from typing import Any

CATCH_ALL_NAME = "Other equipment"

_STOP = re.compile(r";|\. |\.$|, (?:in|usually|often|for example|as a|may|a code|letters)\b")

Kind = dict[str, Any]


def is_catch_all(kind: Kind) -> bool:
    return " ".join(str(kind["name"]).split()).casefold() == CATCH_ALL_NAME.casefold()


def candidates(catalog: list[Kind]) -> list[Kind]:
    """The types a plate can be classified as: everything except the catch-all."""
    return [k for k in catalog if not is_catch_all(k)]


def catch_all(catalog: list[Kind]) -> Kind | None:
    return next((k for k in catalog if is_catch_all(k)), None)


def captions(field: dict[str, Any]) -> list[str]:
    """Printed captions named in the description ("after a caption such as S/N, SER. NO."),
    else the label without its unit."""
    m = re.search(r"caption such as (.+)", field.get("description") or "")
    found: list[str] = []
    if m:
        for part in re.split(r", | or ", _STOP.split(m.group(1))[0]):
            part = part.strip()
            if part and len(part) <= 20 and (part.upper() == part or len(part) <= 5):
                found.append(part)
    return found or [re.sub(r"\s*\(.*\)", "", str(field["label"])).upper()]


def shared_field_keys(catalog: list[Kind], share: float = 0.5) -> set[str]:
    """Fields most types have (manufacturer, model, serial, date): they say nothing about
    which type a label is, so classification ignores them."""
    counts: dict[str, int] = {}
    for kind in catalog:
        for f in kind["fields"]:
            counts[f["field_key"]] = counts.get(f["field_key"], 0) + 1
    return {k for k, n in counts.items() if n > share * len(catalog)}


def siblings(catalog: list[Kind], min_overlap: float = 0.6) -> dict[str, list[str]]:
    """Near-duplicate types: their type-specific fields overlap by at least min_overlap
    (Jaccard). A plate cannot tell such types apart, so they are never picked automatically."""
    kinds = candidates(catalog)
    shared = shared_field_keys(kinds)
    keys = {str(k["id"]): {f["field_key"] for f in k["fields"]} - shared for k in kinds}
    out: dict[str, list[str]] = {k: [] for k in keys}
    for a in keys:
        for b in keys:
            union = keys[a] | keys[b]
            if a != b and union and len(keys[a] & keys[b]) / len(union) >= min_overlap:
                out[a].append(b)
    return out
