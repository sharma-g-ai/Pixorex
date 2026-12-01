"""After extraction: do the fields fit the chosen type? (auto schema selection, step 5)

A plate read with the wrong schema usually leaves required fields empty or puts text where a
number belongs. In the experiment this raised no false alarm on 24 right-type extractions and
caught 9 of 24 wrong-type ones: a safety net, shown to the technician as "Check type".
"""

import re
from dataclasses import dataclass
from typing import Any

NUMBER = re.compile(r"[-+]?\d+(?:[.,]\d+)?")
IDENTITY = ("manufacturer", "model", "model_number", "serial_number")
MIN_REQUIRED_FILLED = 0.5
MIN_NUMBERS_OK = 0.5


@dataclass
class Fit:
    required_filled: float
    numbers_ok: float
    check_type: bool
    reason: str


def fit(fields: list[dict[str, Any]], values: dict[str, str | None]) -> Fit:
    fields = [f for f in fields if f["field_key"] not in IDENTITY]
    required = [f for f in fields if f["is_required"]]
    req = (
        sum(values.get(f["field_key"]) not in (None, "") for f in required) / len(required)
        if required
        else 1.0
    )
    numbers = [
        f
        for f in fields
        if f["data_type"] == "number" and values.get(f["field_key"]) not in (None, "")
    ]
    num = (
        sum(bool(NUMBER.fullmatch(str(values[f["field_key"]]).strip())) for f in numbers)
        / len(numbers)
        if numbers
        else 1.0
    )
    problems = []
    if req < MIN_REQUIRED_FILLED:
        problems.append(f"only {req:.0%} of the required fields were found")
    if num < MIN_NUMBERS_OK:
        problems.append(f"only {num:.0%} of the number fields hold a number")
    return Fit(
        round(req, 3), round(num, 3), bool(problems), "; ".join(problems) or "fields fit this type"
    )
