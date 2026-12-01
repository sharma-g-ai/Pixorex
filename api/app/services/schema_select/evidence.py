"""Evidence from the OCR text, never from the vision model's answer (auto schema selection).

Ported from experiment/schema_select/evidence.py. Per type, from the schema data:
1. Units, grouped by what they measure (m³/h, l/min = flow; kVA = apparent power). Unit
   symbols are the same in every language.
2. Words: the captions from the field descriptions, and the type name. The head noun (last
   word: Pump, Motor) counts double and matches across spellings (KOMPRESORIUS ~ COMPRESSOR).
Weighted by rarity across the unit's types. Plus:
- equipment classes printed on the plate that no type covers (GENERATOR when no type is a
  generator): evidence for "not listed";
- the reading check: share of what the vision model said it read that OCR also found.
"""

import math
import re
import unicodedata
from dataclasses import dataclass, field
from difflib import SequenceMatcher

from app.services.schema_select.catalog import Kind, candidates, captions, shared_field_keys

MARGIN = 0.10  # the OCR evidence's first place must lead its second by this much to count

UNIT_FAMILIES: dict[str, str] = {
    "flow": r"(M3|L|M)/(H|S|MIN)|M3H|M3MIN|LMIN|GPM|CFM|SCFM",
    "pressure": r"BAR|MBAR|KPA|MPA|PSI|PSIG|ATM|ATU|KG/CM2|PA",
    "power": r"KW|MW|HP|PS",
    "apparent_power": r"KVA|MVA|VA",
    "speed": r"RPM|U/MIN|R/MIN|1/MIN|MIN-1|MIN1|APS/MIN|TOURS|OTACKY",
    "torque": r"NM|KNM|LB-IN|LBIN|LBFT",
    "temperature": r"°C|°F|C°",
    "volume": r"L|LIT|LITRES|LITER|GAL|M3",
    "area": r"M2|FT2",
    "length_mm": r"MM",
    "percent": r"%",
    "current": r"A|AMP|AMPS",
    "voltage": r"V|VOLT|VOLTS|KV",
    "frequency": r"HZ",
}
# Exactly as in the experiment, so the calibrated weights still apply.
LABEL_UNITS: dict[str, str | None] = {
    "bar": "pressure",
    "pa": "pressure",
    "kpa": "pressure",
    "l/min": "flow",
    "m3/h": "flow",
    "kw": "power",
    "kva": "apparent_power",
    "rpm": "speed",
    "nm": "torque",
    "°c": "temperature",
    "l": "volume",
    "m2": "area",
    "mm": "length_mm",
    "%": "percent",
    "a": "current",
    "v": "voltage",
    "kg": None,
    "m": None,  # weight and plain metres are on almost every plate: no evidence
}
# Nouns naming a class of equipment, based on the ISO 14224 equipment classes (Annex A).
EQUIPMENT_CLASSES = [
    "ENGINE",
    "COMPRESSOR",
    "GENERATOR",
    "ALTERNATOR",
    "TURBINE",
    "TURBOEXPANDER",
    "EXPANDER",
    "PUMP",
    "BLOWER",
    "FAN",
    "EXCHANGER",
    "HEATER",
    "BOILER",
    "VESSEL",
    "WINCH",
    "TURRET",
    "SWIVEL",
    "TRANSFORMER",
    "MOTOR",
    "CONVERTER",
    "INVERTER",
    "SWITCHGEAR",
    "UPS",
    "CABLE",
    "SENSOR",
    "TRANSMITTER",
    "DETECTOR",
    "CONTROLLER",
    "VALVE",
    "NOZZLE",
    "FILTER",
    "STRAINER",
    "CRANE",
    "HOIST",
    "MIXER",
    "AGITATOR",
    "SEPARATOR",
    "RECTIFIER",
    "CHARGER",
]
ENDINGS = ("E", "S", "EN", "ER", "ES", "EM")  # common endings (PUMPE, PUMPEN, MOTORS)
NAME_BOOST = 2.0


# Abbreviations written with dots, letter by letter (H.P., R.P.M., A.C.): only single letters
# joined by dots, so E.PITTSBURGH or 0.57 stay as they are.
DOTTED = re.compile(r"(?<![A-Z0-9])[A-Z](?:\.[A-Z])+(?![A-Z])\.?")


def normalise(text: str) -> str:
    """Uppercase, superscripts to digits (m³ -> M3), punctuation to spaces except the
    characters units use (/ % ° - .), dotted abbreviations joined (H.P. -> HP), and a number
    glued to its unit split (62KW -> 62 KW)."""
    text = unicodedata.normalize("NFKC", text).replace("Δ", " ").replace("△", " ")
    text = re.sub(r"[^\w/%°.\-]+", " ", text.upper())
    text = DOTTED.sub(
        lambda m: m.group(0).replace(".", "") + " ", text
    )  # H.P. -> HP, R.P.M.4 -> RPM 4
    text = re.sub(r"(?<![A-Z\d.,])(\d+(?:[.,]\d+)?)(?=[A-Z])", r"\1 ", text)
    return " ".join(text.split())


def _stems(token: str) -> list[str]:
    return [token[: len(token) - len(e)] for e in ENDINGS if token.endswith(e)] + [token]


def _word_in(word: str, tokens: set[str]) -> bool:
    if len(word) <= 3:
        return word in tokens
    return any(stem == word or stem.endswith(word) for t in tokens for stem in _stems(t))


def _name_in(word: str, tokens: set[str], threshold: float = 0.75) -> bool:
    if _word_in(word, tokens):
        return True
    if len(word) < 5:
        return False
    return any(
        len(t) >= len(word) - 1
        and SequenceMatcher(None, word, t[: len(word) + 1]).ratio() >= threshold
        for t in tokens
    )


def unit_families(text: str) -> set[str]:
    found = set()
    tokens = set(re.split(r"[\s.]+", text))
    for family, pattern in UNIT_FAMILIES.items():
        rx = re.compile(rf"^(?:{pattern})$")
        if any(rx.match(t) for t in tokens):
            found.add(family)
    return found


def label_unit(label: str) -> str | None:
    m = re.search(r"\(([^)]+)\)", label)
    return LABEL_UNITS.get(m.group(1).strip().lower()) if m else None


@dataclass
class Evidence:
    ranking: list[tuple[str, float]]  # (type id, share), best first
    words_hit: dict[str, list[str]]
    units_hit: dict[str, list[str]]
    raw: dict[str, float]
    other_classes: list[str] = field(default_factory=list)

    @property
    def total(self) -> float:
        return sum(self.raw.values())

    @property
    def top(self) -> str | None:
        return self.ranking[0][0] if self.ranking and self.ranking[0][1] > 0 else None

    @property
    def tied(self) -> bool:
        return (
            self.top is not None
            and len(self.ranking) > 1
            and self.ranking[0][1] - self.ranking[1][1] < MARGIN
        )


class EvidenceScorer:
    def __init__(self, catalog: list[Kind], learned: dict[str, set[str]] | None = None):
        """learned: extra captions per type, learned from approved scans (learn.py)."""
        kinds = candidates(catalog)
        shared = shared_field_keys(kinds)
        self.words: dict[str, set[str]] = {}
        self.names: dict[str, set[str]] = {}
        self.units: dict[str, set[str]] = {}
        for kind in kinds:
            tid = str(kind["id"])
            fields = [f for f in kind["fields"] if f["field_key"] not in shared]
            name_words = [normalise(w) for w in re.split(r"[\s-]+", kind["name"]) if len(w) > 3]
            self.names[tid] = set(name_words[-1:])
            self.words[tid] = {w for f in fields for c in captions(f) if (w := normalise(c))} | set(
                name_words[:-1]
            )
            self.units[tid] = {u for f in fields if (u := label_unit(f["label"]))}
            self.words[tid] |= {w for c in (learned or {}).get(tid, ()) if (w := normalise(c))}
        n = len(kinds)
        self.word_weight = self._idf(self.words, n)
        self.name_weight = {w: NAME_BOOST * x for w, x in self._idf(self.names, n).items()}
        self.unit_weight = self._idf(self.units, n)
        heads = {normalise(re.split(r"[\s-]+", str(k["name"]))[-1]) for k in kinds}
        self.uncovered = [
            c
            for c in EQUIPMENT_CLASSES
            if not _name_in(c, heads) and not any(_name_in(w, {c}) for w in heads)
        ]

    @staticmethod
    def _idf(sets: dict[str, set[str]], n: int) -> dict[str, float]:
        df: dict[str, int] = {}
        for s in sets.values():
            for x in s:
                df[x] = df.get(x, 0) + 1
        return {x: math.log(1 + n / k) for x, k in df.items()}

    def score(self, ocr_lines: list[str]) -> Evidence:
        text = normalise(" ".join(ocr_lines))
        padded = f" {text} "
        tokens = set(text.split())
        seen = unit_families(text)
        scores: dict[str, float] = {}
        words_hit: dict[str, list[str]] = {}
        units_hit: dict[str, list[str]] = {}
        for tid in self.words:
            hits = [
                w
                for w in self.words[tid]
                if (f" {w} " in padded if " " in w else _word_in(w, tokens))
            ]
            name_hits = [w for w in self.names[tid] if _name_in(w, tokens)]
            uhits = sorted(self.units[tid] & seen)
            scores[tid] = (
                sum(self.word_weight[w] for w in hits)
                + sum(self.name_weight[w] for w in name_hits)
                + sum(self.unit_weight[u] for u in uhits)
            )
            words_hit[tid] = sorted(hits) + [f"name:{w}" for w in sorted(name_hits)]
            units_hit[tid] = uhits
        total = sum(scores.values()) or 1.0
        ranking = sorted(((t, s / total) for t, s in scores.items()), key=lambda x: -x[1])
        other = [c for c in self.uncovered if _word_in(c, tokens)]  # whole words only
        return Evidence(ranking, words_hit, units_hit, scores, other)


def reading_agreement(model_read: list[str], ocr_lines: list[str]) -> float | None:
    """Share of the words and numbers the vision model reported that OCR also found."""
    ocr = normalise(" ".join(ocr_lines))
    ocr_tokens = set(re.split(r"[\s/]+", ocr))
    squashed = ocr.replace(" ", "")
    wanted = []
    for item in model_read:
        for tok in re.split(r"[\s/=:]+", normalise(item)):
            tok = tok.strip(".-")
            if re.fullmatch(r"[A-Z]{2,}|\d[\d.,\-]*", tok):
                wanted.append(tok)
    if not wanted:
        return None
    return sum(t in ocr_tokens or (len(t) >= 4 and t in squashed) for t in wanted) / len(wanted)
