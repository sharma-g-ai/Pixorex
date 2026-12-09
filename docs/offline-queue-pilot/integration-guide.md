# Offline scan queue: how the pilot was built, and how to integrate it

For the engineers moving the offline capture pilot into the Pixorex application on a new branch.
It says which documents the pilot was built from, what was built, what was decided, what was
tested, and what has to happen before it can merge. Written 9 December 2026.

**Where the pilot is now:** branch `PX-OQ-T01-offline-queue-pilot`, in the working tree, **not
committed**. It was built on `ad141b1` (the tip of `PX-03-schema-discovery-prompt`, 19 November
2026), which already contains the production commit the proposal builds on (`48565b2`,
`PX-02-T16-with-location-setup`).

## 1. Documents the pilot was built from

None of these was changed by the pilot.

| Document | Where | What the pilot took from it |
|---|---|---|
| **Pixorex Offline Capture and Asynchronous Extraction, v0.3** (7 Dec 2026) | [Google Doc](https://docs.google.com/document/d/1WKaIRlX7OJUb6TacnDwg5FrWF-hC5OB9L0cgzc862s0/edit) | The design: two tracks (text first, photos after), sealed ML Kit text, receipts, the worker's retry and breaker rules, "When things fail", and the test plan (Gates 1–3, sizing) |
| Pixorex V1 Architecture 1.0 | [Google Doc](https://docs.google.com/document/d/1voMoGmjV9jK9TRHDCq4GNoOLUCJlwficWC6G9Kvf4uQ/edit) | The system the pilot extends: FastAPI, Keycloak, PostgreSQL with RLS, MinIO, outbox, worker |
| PRD | `docs/PRD.md`, FR-4.3 | The requirement: encrypted offline queue. Traced to US-016 and US-017 (`x-brd` in the contract) |
| Constitution and repo rules | `CONSTITUTION.md`, `CLAUDE.md` | A0 areas are human-only; the data model is frozen; contract first; audit and outbox in one transaction; task and branch naming |
| Architecture and state | `ARCHITECTURE.md`, `STATE.md` | Layering (routers → services → repositories), RLS context, open decisions. `STATE.md` was **not** edited; pilot decisions are in `README.md` here |
| Data model (frozen) | `docs/data-model.md` | The base tables; every addition is in `change-request-data-model.md` |
| Mobile API rules | `docs/mobile-api.md` | Headers (`X-Device-Id`), errors (RFC 9457), idempotency |
| Production extraction flow, step 3 | `docs/extraction-flow.md` | Production's 3-minute retry rule, built as the `deadline` option to compare with `hold` |
| ML Kit capture design | [Google Doc](https://docs.google.com/document/d/1DtesYuYb8vL0mUWWOWqhuOCmqPbbYzN6A8fQhLJlr94/edit) | The photo pre-gates (focus, glare, text size, cut-off edges) |
| 1 December benchmark | [artifact](https://claude.ai/artifact/JSaJENDaaPz3Ey8K41EfMA) | Text-only scored 81.7% against 94.0% for photos: the accuracy risk. Not rerun (out of scope) |

**Documents the pilot wrote** (all in `docs/offline-queue-pilot/` unless noted):

| File | What |
|---|---|
| `README.md` | Scope, build order, pilot decisions, phone results. Note: its sender line predates the 8 December fix (section 4) |
| `change-request-data-model.md` | Every new table and column. **Needs approval before integration** |
| `api.md` | The endpoints in call order, repair codes, the sealed-text format (version 1), extraction outcomes |
| `ai-provider.md` | Stub first, then a real key; settings and billing |
| `test-checklist.md` | Every test in the proposal's plan with status and evidence |
| `contracts/slice-oq-offline-capture.yaml` | OpenAPI 3.1 contract for the 6 new operations |

## 2. How the pipeline works

1. **On the phone, offline.** The technician picks a type and location and takes 1–4 photos.
   Each photo is encrypted (AES-256-GCM) and saved with its SHA-256 before it is acknowledged.
   ML Kit reads text and barcodes on the phone; pre-gates warn on blur, glare, no text, small text
   and cut-off edges. Confirming **seals** the scan: the text of every photo, with each photo's
   digest, frozen into one document.
2. **Text track.** When online: `POST /business-units/{buId}/offline-scans` creates the scan
   (idempotent on the capture ID), then `POST /scans/{scanId}/ocr-extract` sends the sealed text.
   The server stores it, writes the text receipt, attempt 1, the extraction job and an audit row
   in one transaction, and answers 202.
3. **Extraction.** The worker sends **text only** to the AI and saves fields with the line IDs they
   cite. Provider trouble retries on the same attempt (hold rule), behind a shared breaker; every
   call is reserved in the database first. Bad answers park for an operator.
4. **Photo track.** `PUT /scans/{scanId}/audit-photos/{photoNo}` with `Content-Digest`; each photo
   must match its declared digest and is stored write-once. `POST /scans/{scanId}/photos-complete`
   returns the photo receipt, and only then does the phone delete its copies.
5. **Review.** A scan can't be submitted until its audit photos are complete
   (409 `audit-photos-pending`).

V1 capture is untouched: scans carry `capture_protocol` 1 (V1) or 2 (offline).

## 3. What was built

About 5,000 lines of new code and 1,800 lines of tests.

**New files, server** (`api/`)

| File | Lines | What |
|---|---|---|
| `migrations/versions/0010_offline_capture_pilot.py` | 214 | New tables and columns, RLS, grants (`down_revision = "0009"`) |
| `app/routers/offline_capture.py` | 137 | The 6 endpoints |
| `app/services/offline_capture.py` | 423 | Create, text track, photo track, receipts, offline type cache |
| `app/repositories/offline_capture.py` | 243 | Its SQL |
| `app/services/ocr_sidecar.py` | 160 | Parses and checks the sealed text |
| `app/services/gs1.py` | 240 | GS1 barcode parser (check digits, (10), (17), Digital Link) |
| `app/services/ai_text_proxy.py` | 444 | Text-only AI call; the stub with request log and fault switches |
| `app/workers/ocr_pipeline.py` | 653 | The extraction worker: leases, reservations, retry rules, breaker, parking, redrive |
| `app/repositories/ocr_jobs.py` | 290 | Its SQL |
| `scripts/ocr_redrive.py` | 61 | Operator redrive of a parked job |

**New files, phone** (`mobile/lib/features/offline/`): `draft_store.dart` (SQLCipher),
`vault.dart` (encrypted photos), `ocr_reader.dart` (ML Kit and pre-gates), `capture_service.dart`
(limits, type check, seal, undo, repair), `sender.dart` (two tracks), `background_sender.dart`
(WorkManager), `offline_queue_screen.dart` ("Saved on this phone"), plus `offline_models.dart`,
`offline_api.dart`, `offline_runtime.dart`, `offline_save.dart`, `offline_sync.dart`,
`offline_scan_repository.dart`, `offline_queue_button.dart`. About 2,400 lines.

**Tests:** `api/tests/integration/test_offline_capture.py`, `api/tests/unit/test_ocr_pipeline.py`,
`api/tests/unit/test_gs1.py`, `mobile/test/offline_*.dart`, and the device tests in
`mobile/integration_test/` (Gate 1, Gate 2, e2e, limits, ML Kit).

**Existing V1 files changed** (13). These are where merge conflicts will be:

| File | Change |
|---|---|
| `api/app/main.py` | Registers the offline router |
| `api/app/services/my_scans.py` | Submit waits for audit photos on protocol 2 |
| `api/app/workers/runner.py` | Runs the OCR jobs in the worker loop |
| `api/app/workers/settings.py` | `PIXOREX_OCR_*` settings (provider, model, retry rule, breaker, limits, stub log and faults) |
| `docker-compose.yml` | OCR settings for `extraction-worker`; **the OCR key falls back to `PIXOREX_OPENAI_API_KEY`** |
| `mobile/pubspec.yaml`, `pubspec.lock` | 10 packages: ML Kit (text, barcode), SQLCipher, cryptography, WorkManager, connectivity, path_provider, and test packages |
| `mobile/lib/core/config.dart` | `OFFLINE_QUEUE` flag, **on by default** |
| `mobile/lib/core/api_client.dart` | Unauthenticated `/health`, raw-bytes POST |
| `mobile/lib/main.dart`, `app.dart` | Opens the offline runtime, WorkManager, the queue screen |
| `mobile/lib/features/home/home_screen.dart` | "Saved on this phone" button |
| `mobile/lib/features/scan/new_scan_flow.dart` | Submit saves to the offline queue |

## 4. Fixes made during testing (8 December)

All in the pilot's own code, each with a test. Integrate the current files, not an older copy.

- **Sender order:** all texts are sent before any photos, so a slow photo link never delays
  extraction (`sender.dart`).
- **MinIO down:** photo upload now answers 503 `service-unavailable`, not 500
  (`services/offline_capture.py`, contract).
- **Undo:** an undone scan stays listed under "Not sent yet" with Send and Discard.
- **Pre-gates:** added text-size and cut-off-edge checks.
- **Contract:** `x-brd: [US-016, US-017]` on every operation.

## 5. Decisions

**Taken for the pilot** (recorded in `README.md`, not in `STATE.md`):

- Retry rule **hold** by default; `PIXOREX_OCR_RETRY_RULE=deadline` gives production's rule.
- The pilot has its own AI settings (`PIXOREX_OCR_AI_*`) and defaults to the stub.
- New endpoints beside V1's; who reviews is unchanged.

**Still open, needed for integration:**

| Decision | Evidence from the pilot | Who |
|---|---|---|
| O-20 / P-12: does provider trouble use an attempt? | Gate 2, same 10-minute outage: hold 20 of 20 to review, none charged; deadline 18 to review, 2 failed and charged | Manager and TA |
| Data model change request | `change-request-data-model.md` | Architect |
| Stale-review check (a revision names the attempt the reviewer saw) | Not built; needs a change to V1's revision contract | Lead |
| Where unreadable scans go | Built to go straight to review with no AI call | Lead, PPG |
| Text-only accuracy threshold | Not measured (out of scope) | PPG |

## 6. What was tested

54 cases from the proposal's test plan: **40 passed, 5 passed with a note, 1 failed, 8 not run**.
Details in `test-checklist.md`.

- Real Android phone (Realme, Android 14), local stack, stub AI; 2 real AI calls on 8 December.
- Gate 1 (one scan through every interruption) and Gate 2 (20 scans through a 10-minute outage,
  both retry rules) passed and reconcile in the database.
- 226 phone tests and 394 of 395 server tests pass. The failure
  (`test_staff.py::test_adding_one_unit_of_a_multi_unit_invite_cancels_the_whole_invite`) also
  fails without the pilot.
- **Failed:** opening the app with no internet shows Sign in (A0, below).
- **Not run:** accuracy with the real AI (Beside Gate 1, Gate 3: out of scope), the 1,000-phone
  sizing exercise, a photo of a screen, and ML Kit's natural timing.

## 7. Integrating on a new branch

1. **Save the pilot first.** It exists only as uncommitted files. Commit it on
   `PX-OQ-T01-offline-queue-pilot` (and push) so the integration branch can take it from a
   commit, not from a working tree.
2. **Agree the base branch** with the lead. The pilot sits on `PX-03-schema-discovery-prompt`;
   the local copy of `origin/main` is from September, so fetch first and check what the team
   merges into now.
3. **Create the branch** by the repo's convention, for example
   `PX-OQ-T02-offline-queue-integration`, from that base.
4. **Bring the code over** by merging or cherry-picking the pilot commit, then resolve the
   13 shared files above against whatever the base has changed since 19 November.
5. **Migration:** if the base already has a `0010` or later, renumber the pilot's migration and
   set its `down_revision` to the base's latest. Run `uv run alembic upgrade head` on a fresh
   database.
6. **Split into reviewable tasks.** The repo rule is at most 5 files and 200 lines per task and
   a PR diff of at most 300 lines; the pilot is far larger. A possible split:
   1. Migration and change request (A0 review of RLS and grants)
   2. Contract only
   3. GS1 parser and sealed-text parser
   4. Capture API (create, text track, photo track, receipts)
   5. Text-only AI proxy
   6. Extraction worker, then redrive script
   7. Review check in `my_scans.py`
   8. Phone storage and vault (A0 review of key storage)
   9. ML Kit reader and pre-gates
   10. Capture service
   11. Sender and background task
   12. Queue screen and the hook into the existing capture screens
7. **Decide what stays pilot-only:**
   - The stub's request log and fault switches (`PIXOREX_OCR_AI_STUB_LOG`, `_STUB_FAULTS`): test tools.
   - `OFFLINE_QUEUE` on by default: decide whether production starts with it off.
   - The Compose fallback from the OCR key to `PIXOREX_OPENAI_API_KEY`: decide which key production uses.
   - Device tests in `mobile/integration_test/`: they need a phone and a signed-in technician, so they stay out of CI.
8. **Run the checks** before each PR:
   - API: `uv run ruff check . && uv run ruff format --check . && uv run mypy && uv run pytest`, with `PIXOREX_TEST_ADMIN_URL` set
   - Mobile: `flutter analyze` and `flutter test`
   - Contracts: `npx @stoplight/spectral-cli lint common.yaml slice-*.yaml` (baseline 0 errors, 14 warnings)

## 8. Needs a person before production (A0 and other gaps)

| Item | Why it matters |
|---|---|
| **Offline sign-in (A0).** `SessionController.restore` treats a network error as signed out, so the app shows Sign in when opened offline | The proposal requires opening signed in from cached tokens; it is the one failed test |
| **Background token refresh (A0).** The WorkManager task uses the stored access token (5 minutes) and never refreshes it | Background sends after 5 minutes get 401 and wait for the app |
| A0 reviews: migration RLS and grants; vault keys in the secure store | Human-only areas by the Constitution |
| Background start on Realme/ColorOS | The OS won't start a closed app; reopening the app sends within seconds. The PRD allows this |
| iOS | Not built or tested |
| Operator tools | A redrive script only, no dashboard; `barcode_sources` seeded by SQL, no API |
| Accuracy and sizing | Gate 3 and the 1,000-phone exercise not run |
