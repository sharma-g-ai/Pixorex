"""Auto schema selection (experiment build, Nov 2026): the equipment type is chosen from the
photos first, before extraction, instead of by the technician.

Designed and measured in d:/pixorex/auto-schema-selection/experiment (pipeline v5): with the
local vision model, 59% of scans were picked automatically once a unit has approved scans
(38% at a new unit), with 1-2 wrong picks in 221 photos; the rest is asked or sent to
"Other equipment". Steps, all in the extraction worker (app/workers/extraction.py):

1. quality      OCR finds too little text: retake (nothing is guessed from a bad photo)
2. evidence     E1 the vision model reads and picks (classify.py) · E2 OCR evidence
                (evidence.py) · the reading check · E3 similar approved scans (exemplars.py)
3. fusion       one probability per type and one for "not listed" (fusion.py)
4. decision     auto / ask / not listed at the 1% wrong-pick bar
   (from 2 approved scans of a type, captions and a whole-type profile are learned from the
   unit's approved scans: learn.py)
5. post-check   do the extracted fields fit the type? (postcheck.py)

The verdict and the OCR text are kept as a JSON file next to the scan's photos in object
storage (no database change); see selection_key().
"""

from collections import Counter
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from app.services.schema_select import fusion
from app.services.schema_select.catalog import Kind, candidates, siblings
from app.services.schema_select.classify import Reading
from app.services.schema_select.evidence import EvidenceScorer, reading_agreement
from app.services.schema_select.exemplars import ExemplarIndex
from app.services.schema_select.learn import Approved, Learned, usable

MIN_CHARS = 20  # fewer well-read characters than this over all photos: retake
MIN_LINE_SCORE = 0.7


def selection_key(tenant_id: UUID, bu_id: UUID, scan_id: UUID) -> str:
    """Object key of a scan's selection record, next to its photos."""
    return f"{tenant_id}/{bu_id}/{scan_id}/type_selection.json"


@dataclass
class Quality:
    ok: bool
    chars: int
    reason: str


def quality(photos: list[dict[str, Any]]) -> Quality:
    """photos: OCR results ({"lines", "scores", "sharpness"}), one per photo."""
    chars = sum(
        len(t.strip())
        for p in photos
        for t, s in zip(p.get("lines") or [], p.get("scores") or [], strict=False)
        if s >= MIN_LINE_SCORE
    )
    if chars < MIN_CHARS:
        return Quality(
            False,
            chars,
            f"only {chars} readable characters: move closer, avoid glare, keep the plate in focus",
        )
    return Quality(True, chars, "readable")


@dataclass
class Selection:
    verdict: fusion.Verdict
    evidence: dict[str, Any] = field(default_factory=dict)


def select(
    catalog: list[Kind], reading: Reading, ocr_lines: list[str], approved: list[Approved]
) -> Selection:
    """Steps 2-4 once the model's reading and the OCR text are in. approved: the unit's
    approved scans (type id, OCR lines, verified values); a type's are used only once it has
    learn.MIN_APPROVED of them. Captions and type profiles are learned from them."""
    kinds = candidates(catalog)
    type_ids = [str(k["id"]) for k in kinds]
    names = {str(k["id"]): str(k["name"]) for k in kinds}
    bank = usable(approved)
    learned = Learned(catalog, bank) if bank else None
    ev = EvidenceScorer(catalog, learned.captions() if learned else None).score(ocr_lines)
    read = reading_agreement(
        [*reading.captions_seen, *([reading.title] if reading.title else [])], ocr_lines
    )
    sim = (
        ExemplarIndex([(t, " ".join(lines)) for t, lines, _ in bank]).scores(" ".join(ocr_lines))
        if bank
        else None
    )
    profile = learned.profile_scores(ocr_lines) if learned else None
    model = fusion.load("warm" if bank else "cold")
    case = fusion.build_case(
        type_ids, reading.type_id, reading.runner_up, reading.confidence, read, ev, sim, profile
    )
    p = fusion.probs(model, case)
    verdict = fusion.decide(model, case, p, siblings(catalog), names)
    top = [(names.get(t, t), round(s, 2)) for t, s in ev.ranking[:3] if s > 0]

    def best(scores: dict[str, float] | None) -> list[tuple[str, float]]:
        ranked = sorted((scores or {}).items(), key=lambda x: -x[1])[:3]
        return [(names.get(t, t), round(s, 2)) for t, s in ranked]

    evidence = {
        "mode": model.mode,
        "model_pick": names.get(reading.type_id or "", None),
        "model_runner_up": names.get(reading.runner_up or "", None),
        "model_confidence": reading.confidence,
        "title": reading.title,
        "ocr_evidence": top,
        "ocr_tied": ev.tied,
        "reading_check": None if read is None else round(read, 2),
        "other_equipment_named": ev.other_classes,
        "approved_used": {names.get(t, t): n for t, n in Counter(t for t, _, _ in bank).items()},
        "similar_scans": best(sim),
        "similar_type_profiles": best(profile),
        "learned_captions": {
            names.get(t, t): sorted(c)[:12]
            for t, c in (learned.captions() if learned else {}).items()
        },
    }
    return Selection(verdict, evidence)


# PREVIOUS VERSION (before learning from approved scans, 1 Dec 2026): the bank was compared
# plate by plate only, from the first approved scan of a type.
# def select(
#     catalog: list[Kind], reading: Reading, ocr_lines: list[str], bank: ExemplarIndex | None
# ) -> Selection:
#     """Steps 2-4 once the model's reading and the OCR text are in."""
#     kinds = candidates(catalog)
#     type_ids = [str(k["id"]) for k in kinds]
#     names = {str(k["id"]): str(k["name"]) for k in kinds}
#     ev = EvidenceScorer(catalog).score(ocr_lines)
#     read = reading_agreement(
#         [*reading.captions_seen, *([reading.title] if reading.title else [])], ocr_lines
#     )
#     sim = bank.scores(" ".join(ocr_lines)) if bank is not None and len(bank) else None
#     model = fusion.load("warm" if sim else "cold")
#     case = fusion.build_case(
#         type_ids, reading.type_id, reading.runner_up, reading.confidence, read, ev, sim
#     )
#     p = fusion.probs(model, case)
#     verdict = fusion.decide(model, case, p, siblings(catalog), names)
#     top = [(names.get(t, t), round(s, 2)) for t, s in ev.ranking[:3] if s > 0]
#     evidence = {
#         "mode": model.mode,
#         "model_pick": names.get(reading.type_id or "", None),
#         "model_runner_up": names.get(reading.runner_up or "", None),
#         "model_confidence": reading.confidence,
#         "title": reading.title,
#         "ocr_evidence": top,
#         "ocr_tied": ev.tied,
#         "reading_check": None if read is None else round(read, 2),
#         "other_equipment_named": ev.other_classes,
#         "similar_scans": (
#             [
#                 (names.get(t, t), round(s, 2))
#                 for t, s in sorted(sim.items(), key=lambda x: -x[1])[:3]
#             ]
#             if sim
#             else []
#         ),
#     }
#     return Selection(verdict, evidence)
