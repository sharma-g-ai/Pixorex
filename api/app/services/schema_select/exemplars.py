"""Similar approved scans (auto schema selection): how much a new plate looks like plates
already approved in this unit for each type. Grows with use; empty at a new unit (cold start).

TF-IDF over character 3-5-grams of the OCR text (robust to OCR typos and languages), cosine,
best match per type. Ported from experiment/schema_select/exemplars.py.
"""

import math
import re
from collections import Counter

from app.services.schema_select.evidence import normalise


def grams(text: str, lo: int = 3, hi: int = 5) -> Counter[str]:
    # Exactly as the experiment (no padding at the ends), so the calibrated weights apply.
    t = " ".join(f" {re.sub(r'[^A-Z0-9 ]+', ' ', normalise(text))} ".split())
    # Before 1 Dec 2026 (a porting difference, fixed): t = f" {t} "
    c: Counter[str] = Counter()
    for n in range(lo, hi + 1):
        for i in range(len(t) - n + 1):
            g = t[i : i + n]
            if g.strip():
                c[g] += 1
    return c


class ExemplarIndex:
    def __init__(self, bank: list[tuple[str, str]]):
        """bank: (type id, OCR text) of the unit's approved scans."""
        self.types = [t for t, _ in bank]
        counts = [grams(x) for _, x in bank]
        df: Counter[str] = Counter()
        for c in counts:
            df.update(c.keys())
        n = max(len(counts), 1)
        self.idf = {g: math.log((1 + n) / (1 + k)) + 1 for g, k in df.items()}
        self.vecs = [self._vec(c) for c in counts]

    def __len__(self) -> int:
        return len(self.types)

    def _vec(self, c: Counter[str]) -> dict[str, float]:
        v = {g: (1 + math.log(k)) * self.idf[g] for g, k in c.items() if g in self.idf}
        norm = math.sqrt(sum(x * x for x in v.values())) or 1.0
        return {g: x / norm for g, x in v.items()}

    def scores(self, text: str) -> dict[str, float]:
        q = self._vec(grams(text))
        best: dict[str, float] = {}
        for t, v in zip(self.types, self.vecs, strict=True):
            small, big = (q, v) if len(q) < len(v) else (v, q)
            s = sum(x * big.get(g, 0.0) for g, x in small.items())
            if s > best.get(t, -1.0):
                best[t] = s
        return best
