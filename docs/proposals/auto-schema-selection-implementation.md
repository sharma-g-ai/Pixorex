# Auto schema selection: experiment build in the app (30 Nov 2026)

Branch `PX-03-auto-schema-selection`. The equipment type (schema) is now selected from the
photos first, instead of being chosen by the technician before capture. The pipeline was
designed and measured outside the app first (`../experiment`, explainer page "Auto Schema
Selection v5").

This build is an experiment: it uses a **local vision model** (no OpenAI key), changes **no
existing document** (PRD, ARCHITECTURE, STATE, CONSTITUTION and the existing contracts stay as
they were, as the reference; the new endpoints are described in a new file,
`contracts/slice-s3-auto-schema-selection.yaml`), and keeps **all replaced code commented out**
with the marker `OLD PIPELINE (before auto schema selection)`. The existing endpoints still
behave exactly as their contract says, so the old flow keeps working next to the new one.

## Flow

```
Phone: photos -> location -> submit            (no type picker)
API:   POST /business-units/{buId}/scans/auto-type (createScanAutoType): createScan with the
       unit's "Other equipment" type (the catch-all); upload and upload-complete as before
Worker, first attempt (or a retry of it):
  1 quality gate    OCR finds < 20 readable characters -> retake_required
  2 evidence        local Qwen3-VL reads the label and picks a type (by short id)
                    + OCR evidence (units, captions, type names) + reading check
                    + equipment named on the plate that no type covers
                    + similar approved scans of the unit (once there are some)
  3 fusion          one probability per type and one for "not listed"
  4 decision        auto (>= bar for 1% wrong picks, no near-duplicate type)
                    | ask (at least 3 types + siblings) | not listed
  5 extract         auto: the scan moves to that type and contract, extracted with it in the
                    same attempt; ask / not listed: extracted as Other equipment
  6 post-check      "check type" when the fields do not fit the automatic pick
Phone: GET /scans/{scanId}/type-selection (getScanTypeSelection)
       ask / not listed / check type -> "Choose the equipment type" dialog
       -> the existing re-extract with the chosen type, or keep Other equipment
```

The verdict, the evidence and the OCR text are stored as `type_selection.json` next to the
scan's photos in MinIO (`{tenant}/{bu}/{scan}/type_selection.json`). **No database change.**
`GET /scans/{scanId}/type-selection` returns it (without the OCR text); 404 when the
technician chose the type.

## Files

| File | Change |
|---|---|
| `local_ai/server.py`, `pyproject.toml`, `README.md` | New: local Qwen3-VL (OpenVINO) in OpenAI chat format, plus `/v1/ocr` (RapidOCR) |
| `docker-compose.local-ai.yml` | New override: AI proxy -> local server, longer timeout, one scan at a time |
| `api/app/services/schema_select/` | New: catalog, evidence, exemplars, fusion (+ `weights/` from the experiment), classify, postcheck |
| `api/app/repositories/type_selection.py` | New: unit catalog, catch-all type, approved scans, attempt contract update |
| `api/app/workers/extraction.py` | Select-then-extract path for scans on "Other equipment"; retake on unreadable photos |
| `api/app/services/ai_proxy.py` | New `classify()`, `read_text()`; extraction also reads bare values (old parser commented) |
| `api/app/services/type_selection.py`, `api/app/routers/type_selection.py` | New: createScanAutoType (reuses createScan with the catch-all) and getScanTypeSelection |
| `api/app/main.py` | Registers the new router (2 lines) |
| `contracts/slice-s3-auto-schema-selection.yaml` | New contract file for the 2 new endpoints (Spectral: 0 errors) |
| `api/scripts/seed_type_selection.py` | New: "Other equipment" in every unit, optionally a catalog of types |
| `api/tests/unit/test_schema_select.py` | New: 10 tests |
| `api/tests/integration/test_type_selection.py` | New: 7 tests (endpoints and the worker path, model faked) |
| `api/tests/integration/test_staff.py` | Fix of an existing failing test (it also counted another invite's row; old line commented) |
| `mobile/.../new_scan_screen.dart` | Type picker commented out; note "chosen from the photos" |
| `mobile/.../capture_models.dart`, `scan_uploader.dart`, `scan_repository.dart` | No type chosen -> createScanAutoType; `typeSelection()` |
| `mobile/.../scan_models.dart`, `review_screen.dart` | `TypeSelection`; "Choose the equipment type" dialog |
| `mobile/test/*` | Picker tests commented out; 11 new tests for the new flow |

## What differs from the documents (not updated on purpose)

| Document | Says | This build |
|---|---|---|
| PRD flow 2, FR-3.6 | Technician picks the type before capture | Selected from the photos |
| PRD FR-4.4, FR-4.8 | Contract pinned at creation; type changes only on the technician's approval | An automatic pick switches the scan to that type's contract within attempt 1 |
| `contracts/slice-s3-capture-extraction.yaml` | Scans are created with a type | Unchanged and still true for createScan; the new flow uses the new createScanAutoType (new contract file) |
| ARCHITECTURE §2/§7 | OpenAI | Local model through the same proxy calls |

## Test status (30 Nov 2026)

- API with the Compose database: ruff and mypy clean; **all 364 tests pass** (17 new: 10 unit,
  7 integration); contract lint 0 errors (the 14 known warnings).
  `test_the_extraction_container_makes_several_ai_calls_at_once` is timing-sensitive: it failed
  once while the GPU was busy and passes when run alone.
- End to end in the running stack (Load Plant 02, local model on the GPU, scans queued as the
  phone would): synthetic motor -> ask, Electric Motor first (0.55: the unit's own motor type
  has no field descriptions, so OCR found no captions and tied); synthetic generator -> not
  listed (0.969, GENERATOR named on the plate); real gearbox -> ask, Gearbox first (0.820
  against the 0.821 bar). 100-290 s per scan.
- Port check: on the experiment's 221 photos the app's selection gives the experiment's
  probabilities (max difference 1e-7) and the same decision on 221 of 221.
- Mobile: `flutter analyze` clean for the changed files; all 205 tests pass.

## Roll back

1. Search for `OLD PIPELINE (before auto schema selection)` and restore each commented block
   (and remove the `AUTO SCHEMA SELECTION` lines next to it).
2. Or keep the code and let the phone call createScan with a type again (restore the picker in
   `new_scan_screen.dart`): createScan and getScan are unchanged, and a scan with a chosen type
   runs the old extraction path.
3. Drop `docker-compose.local-ai.yml` from the compose command to go back to OpenAI.

## Known limits

- The fusion weights and bars were learned with Qwen3-VL-4B on synthetic and public photos.
  Another model (or prompt) needs them measured again with the experiment's harness.
- Two model calls per scan on a laptop GPU: 1-2 minutes per scan, not the 15 s target.
- The missing-types page for BU Admins (group, draft, review) is not built yet.

## Update 1 Dec 2026: learning from approved scans

Measured in the experiment first (`experiment/results/report_growth_*.md`, 293 photos incl. 72
plates printed with captions the schemas do not list), then ported:

- **Dotted abbreviations** (H.P., R.P.M., K.W.) are read as units (`evidence.normalise`).
- **Learned captions:** each approved scan's verified values (`revision.values_json` of the
  current approved decision) are found on its OCR text, and the captions printed with them join
  that type's captions for the OCR evidence (`schema_select/learn.py`). Identity fields and
  origin footers are never learned.
- **Whole-type profiles:** a new plate is also compared with all approved plates of each type
  together, not only the single most similar plate.
- **At least 2 approved scans per type** before a type's bank is used (one plate made automatic
  picks rarer in the experiment).
- **Retrained model:** `weights/fusion_warm.json` was trained and calibrated on banks of 1, 2, 4
  and all approved scans per type; `fusion_cold.json` on the 293 photos without a bank.

Experiment learning curve (automatic picks on catalog plates; wrong picks incl. no-schema plates):
approvals per type 0 / 1 / 2 / 4 / 8 / all -> before 64 / 58 / 71 / 77 / 81 / 83 %, now
64 / 64 (rule) / 74 / 81 / 82 / 84 %; wrong picks 2 / 4 / 3 / 2 / 2 / 2 before, 2 / 2 / 4 / 3 / 1 / 1 now.

Replay of Plant 04's approved scans (each against the others): all 3 motors now picked
automatically (two were asked before); the 2 compressors are still asked (only 1 other approved
compressor each, below the 2-scan rule).

Previous versions of `select()`, `_bank()` and `approved_scans()` are kept commented out
("PREVIOUS VERSION (before learning from approved scans)").

## Update 1 Dec 2026: speed-ups

- `local_ai/server.py` warms up (one OCR pass, one tiny model call) before it reports ready, so
  the first scan no longer pays ~30 s of loading.
- The worker runs the OCR (CPU) while the model classifies (GPU); an unreadable photo cancels
  the classification.
- On "ask" the fields are no longer read first as Other equipment: the technician's choice is
  extracted once (re-extract). "Keep as Other equipment" on the phone then reads Other
  equipment's fields (it recognises "nothing read yet": fields listed without values).
  Previous code kept commented ("PREVIOUS VERSION").
- Not done: caching the catalog part of the classification prompt. The photos come before the
  text in the model's input, so the catalog text is not a reusable prefix; reordering would
  change the model's answers and need a new calibration.

## Update 1 Dec 2026: audit and attempts

- **Audit of the automatic type change.** When the worker moves a scan to the type it picked,
  it writes an `audit_log` row in the same transaction: category `review`, action
  `scan.type_selected`, actor `system`, e.g. "Equipment type of 1000000107 set to Electric
  Motor from the photos (probability 0.979)".
- **The choice after "ask" uses no attempt.** New `POST /scans/{scanId}/type-selection/choice`
  (`chooseScanType`, in `contracts/slice-s3-auto-schema-selection.yaml`): allowed only when the
  scan's latest attempt asked (succeeded, no value saved). The scan takes the chosen type's
  contract and that same attempt is queued again; its outbox event carries `type_chosen`, so
  the worker extracts without selecting again (also when Other equipment is kept). The choice
  is audited as the technician's (`scan.type_chosen`). An asked scan now keeps all 3 attempts
  for retries. `reExtract` is unchanged and still used after not_listed and "check type"
  (their fields were already read, so that is a real second extraction).
- Mobile: the choose-type dialog calls `chooseType` after an "ask" (re-extract call kept,
  commented); "ask" is treated as open only while nothing has been read.
- Tests: 4 new integration tests (12 in `test_type_selection.py`), 2 new mobile tests (208).
