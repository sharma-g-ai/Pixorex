"""Calibrated fusion and the decision (auto schema selection, steps 3 and 4).

Ported from experiment/schema_select/fusion.py (inference only: the weights were learned in
the experiment and ship in weights/). Each type gets a few evidence numbers, "not listed" gets
a few of its own; a conditional-logit model turns them into one probability per type plus one
for "not listed". Then:
- auto        best is a type, probability >= t_auto (the bar that kept wrong automatic picks
              at 1% in the experiment), and the type has no near-duplicate sibling;
- not_listed  best is "not listed" with probability >= t_none (never below 0.5);
- ask         otherwise: at least 3 types (conformal set first), plus siblings.
"""

import json
import math
from dataclasses import asdict, dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

from app.services.schema_select.evidence import Evidence

NONE = "none"
WEIGHTS = Path(__file__).parent / "weights"


@dataclass(frozen=True)
class Model:
    w: list[float]
    v: list[float]
    t_auto: float
    t_none: float
    qhat: float
    target: float
    mode: str


@lru_cache(maxsize=2)
def load(mode: str) -> Model:
    """mode: "warm" when the unit has approved scans to compare with, else "cold"."""
    d = json.loads((WEIGHTS / f"fusion_{mode}.json").read_text(encoding="utf-8"))
    th = d["thresholds"]
    return Model(
        d["w"], d["v"], th["t_auto"], max(0.5, th["t_none"]), th["qhat"], th["target"], mode
    )


@dataclass
class Case:
    type_ids: list[str]
    x: list[list[float]]  # per type
    z: list[float]  # for "not listed"
    info: dict[str, Any] = field(default_factory=dict)


def build_case(
    type_ids: list[str],
    pick: str | None,
    runner_up: str | None,
    confidence: float | None,
    reading: float | None,
    ev: Evidence,
    similar: dict[str, float] | None,
    type_profile: dict[str, float] | None = None,
) -> Case:
    """type_profile: similarity to each type's approved plates as a whole (learn.py)."""
    share = dict(ev.ranking)
    names = {t for t, words in ev.words_hit.items() if any(w.startswith("name:") for w in words)}
    unconfirmed = 0.0 if reading is None else 1.0 - reading
    sim = similar or {}
    ranked = sorted(sim.items(), key=lambda x: -x[1])
    sim_top = (
        ranked[0][0]
        if ranked and (len(ranked) == 1 or ranked[0][1] - ranked[1][1] >= 0.05)
        else None
    )
    prof = type_profile or {}
    pranked = sorted(prof.items(), key=lambda x: -x[1])
    prof_top = (
        pranked[0][0]
        if pranked and (len(pranked) == 1 or pranked[0][1] - pranked[1][1] >= 0.05)
        else None
    )
    x = [
        [
            float(pick == t),
            float(pick == t) * unconfirmed,
            float(runner_up == t),
            share.get(t, 0.0),
            float(ev.top == t and not ev.tied),
            float(t in names),
            sim.get(t, 0.0),
            float(sim_top == t),
            prof.get(t, 0.0),
            float(prof_top == t),
        ]
        for t in type_ids
    ]
    agree = float(pick is not None and pick == ev.top and not ev.tied)
    pick_words = math.log1p(len(ev.words_hit.get(pick, []))) if pick else 0.0
    conf = float(confidence) if confidence is not None and pick else 0.0
    z = [
        1.0,
        float(pick is None),
        agree,
        pick_words,
        conf,
        max(sim.values()) if sim else 0.0,
        float(bool(names)),
        float(bool(ev.other_classes)),
    ]
    return Case(type_ids, x, z)


def probs(model: Model, c: Case) -> list[float]:
    logits = [sum(a * b for a, b in zip(row, model.w, strict=True)) for row in c.x]
    logits.append(sum(a * b for a, b in zip(c.z, model.v, strict=True)))
    top = max(logits)
    e = [math.exp(v - top) for v in logits]
    s = sum(e)
    return [v / s for v in e]


@dataclass
class Verdict:
    action: str  # auto | ask | not_listed
    type_id: str | None  # the automatic pick
    options: list[str]  # types to offer, best first ("Not listed" and the full list always too)
    p_top: float
    reason: str
    probabilities: list[tuple[str, float]]  # best first, "none" = not listed

    def to_json(self) -> dict[str, Any]:
        return asdict(self)


def decide(
    model: Model,
    c: Case,
    p: list[float],
    siblings: dict[str, list[str]],
    names: dict[str, str],
    min_options: int = 3,
    max_options: int = 5,
) -> Verdict:
    lab = [*c.type_ids, NONE]
    order = sorted(range(len(p)), key=lambda i: -p[i])
    top, p_top = lab[order[0]], p[order[0]]
    ranked = [lab[i] for i in order if lab[i] != NONE]
    table = [(lab[i], round(p[i], 3)) for i in order[:6]]
    if top != NONE and p_top >= model.t_auto and not siblings.get(top):
        return Verdict(
            "auto",
            top,
            [],
            p_top,
            f"{names[top]} {p_top:.3f} is at or above the bar {model.t_auto:.3f} "
            f"for at most {model.target:.0%} wrong picks",
            table,
        )
    if top == NONE and p_top >= model.t_none:
        return Verdict(
            "not_listed",
            None,
            ranked[:min_options],
            p_top,
            f"not listed {p_top:.3f} is at or above the bar {model.t_none:.3f}",
            table,
        )
    in_set = [lab[i] for i in order if p[i] >= 1 - model.qhat and lab[i] != NONE]
    options = list(dict.fromkeys(in_set + ranked))[: max(min_options, len(in_set))]
    for t in list(options):
        options += [s for s in siblings.get(t, []) if s not in options]
    options = options[: max(max_options, min_options)]
    if top != NONE and p_top >= model.t_auto:
        reason = (
            f"{names[top]} {p_top:.3f} would pass the bar, but near-duplicate types exist: "
            "the plate cannot tell them apart"
        )
    elif top == NONE:
        reason = f"best is not listed {p_top:.3f}, below the bar {model.t_none:.3f}"
    else:
        reason = (
            f"{names[top]} {p_top:.3f} is below the bar {model.t_auto:.3f} needed for at most "
            f"{model.target:.0%} wrong picks"
        )
    return Verdict("ask", None, options, p_top, reason, table)
