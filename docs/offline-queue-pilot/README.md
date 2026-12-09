# Offline capture and asynchronous extraction: pilot implementation

Branch: `PX-OQ-T01-offline-queue-pilot`. Source design: *Pixorex Offline Capture and
Asynchronous Extraction*, version 0.3 (7 December 2026), built on *Pixorex V1 Architecture* 1.0.
This folder holds the pilot's own documents. No existing document in the repo is changed by
the pilot; everything it adds is additive and lives on this branch.

| File | What |
|---|---|
| `README.md` | This file: scope, build order, status, how to run |
| `change-request-data-model.md` | The tables and columns the pilot adds (the V1 model is frozen) |
| `api.md` | The new endpoints and the sealed-text format the phone sends |
| `ai-provider.md` | How the pilot reaches a model: stub first, then the free key |
| `../../contracts/slice-oq-offline-capture.yaml` | OpenAPI 3.1 contract for the new endpoints |

## What the pilot proves

A technician captures scans with or without a connection. The phone runs ML Kit on every photo,
seals the text with each photo's SHA-256, and sends **the text first**: the server commits the
extraction job at once (202), so extraction finishes even if the phone goes offline again. The
**audit photos follow** on a slower track, are checked against the declared digests, stored
write-once, and acknowledged by a photo receipt; only then does the phone free its copies.
The model receives text and barcodes only, never photos.

## Build order and status

| # | Part | Where | Status |
|---|---|---|---|
| 0 | Pilot documents, contract, data-model change request | `docs/offline-queue-pilot/`, `contracts/slice-oq-offline-capture.yaml` | written |
| 1 | Migration 0010: new tables and columns, RLS, grants | `api/migrations/versions/0010_offline_capture_pilot.py` | applied and tested on PostgreSQL 18; needs architect review (RLS is A0) |
| 2 | Capture API: offline create, text track (including kept-as-unreadable), photo track, receipts | `api/app/routers/offline_capture.py`, `services/offline_capture.py`, `repositories/offline_capture.py` | integration-tested |
| 3 | GS1 barcode parser | `api/app/services/gs1.py` | written; unit-tested |
| 4 | Text-only AI proxy, deterministic stub with request log and fault switches | `api/app/services/ai_text_proxy.py` | written; unit-tested |
| 5 | OCR extraction worker: lease-generation fencing, call reservations, hold retry policy, parking, shared breaker, auto and operator redrive | `api/app/workers/ocr_pipeline.py`, `repositories/ocr_jobs.py`, `scripts/ocr_redrive.py` | integration-tested (stale worker, outage, parking, redrive) |
| 6 | Review check: submission waits for the audit photos | `api/app/services/my_scans.py` | integration-tested |
| 7 | Integration tests against PostgreSQL (endpoints, worker, isolation of the new tables) | `api/tests/integration/test_offline_capture.py` | 12 tests pass; the full suite passes except one V1 staff test that also fails without the pilot |
| 7a | Offline type cache: published types with the contract to pin | `GET /business-units/{buId}/offline-types` | integration-tested |
| 8 | Phone engine: SQLCipher draft store, AES-GCM vault, ML Kit reader and sidecar, pre-gates, capture limits, type check, seal, undo/discard, repair, two-track sender with a shared lease, WorkManager task | `mobile/lib/features/offline/` | written; 16 engine tests against a fake server (ffi SQLite) |
| 8a | Phone screen: Saved on this phone (Needs action, waiting, text received, sent) | `mobile/lib/features/offline/offline_queue_screen.dart` | written; widget-tested |
| 8b | Phone: the engine behind the existing capture screens (Submit saves to the queue; Home cloud button opens Saved on this phone) | `mobile/lib/features/scan/new_scan_flow.dart`, `features/offline/offline_save.dart`, `app.dart`, `main.dart` | widget-tested; end-to-end on an Android 14 phone (below) |
| 9 | Gate 1, then the prompt-variant comparison, Gate 2, Gate 3 | `api/tests/`, device | after 8 |

Not yet built from proposal 0.3: the stale-review check (a revision naming the attempt the
reviewer saw) needs a change to V1's revision contract and waits for a decision.

## Phone behaviour to build (proposal 0.3, updated 7 December 2026)

- Before confirming, the technician can delete or reorder photos, and the app asks
  "Is this the right type?" when the text shows none of the type's captions or barcodes.
- After confirming, the scan can still be undone or discarded until the server's text receipt
  arrives (the server's discard already allows it while the scan is a draft).
- A scan kept as unreadable sends the text call with `unreadable` and the reason, then its
  photos (see `api.md`).
- Queue limits: 20 pending scans **per technician**, including drafts, with a warning at 15;
  a device-wide 1 GiB queue budget. The first limit reached controls admission, and queue
  pressure never evicts an acknowledged photo.

## Decisions taken for the pilot

These are pilot defaults, recorded here instead of in `STATE.md` (which this branch does not edit).

- **Retry policy (O-20, P-12):** *hold* is the default. Provider trouble retries on the same
  attempt (2 s doubling to 30 s, with jitter; a longer Retry-After wins) and parks after a
  4-hour horizon with the attempt unused. The production 3-minute rule is available as
  `PIXOREX_OCR_RETRY_RULE=deadline` so Gate 2 can compare both.
- **AI provider:** the pilot never reads `PIXOREX_OPENAI_API_KEY`. It has its own settings
  (`PIXOREX_OCR_AI_*`) and starts on the deterministic stub. See `ai-provider.md`.
- **Who reviews:** unchanged from V1 until decided with PPG.
- **Separate paths:** the pilot adds new endpoints next to V1's (`/offline-scans`,
  `/audit-photos`). V1 capture keeps working unchanged; scans are told apart by
  `scan.capture_protocol` (1 = V1, 2 = offline pilot).

## Not in this pilot

iPhone, push notifications, version negotiation between phone and server builds, hosting
changes, root detection, duplicate detection across technicians, more than four photos per
scan, operator dashboards (the pilot has a redrive script instead), and an API to edit
`barcode_sources` (seeded by SQL before a type is published).

## Running it

1. Start Docker Desktop, then `docker compose up -d` from the repo root.
2. `cd api; uv run alembic upgrade head` applies migration 0010 (Compose's `migrate` service
   also does this).
3. The extraction worker runs the pilot's jobs next to V1's. With no extra settings it uses the
   stub provider, so no key is needed and nothing leaves the machine.
4. Tests: `uv run pytest tests/unit` (no database), and with the stack up
   `PIXOREX_TEST_ADMIN_URL="postgresql://postgres:local-only@localhost:5433/postgres" uv run pytest tests/integration/test_offline_capture.py`.
5. Redrive a parked job: `uv run python scripts/ocr_redrive.py <event-id> "reason"`.

## Phone engine notes (mobile/lib/features/offline/)

| File | What |
|---|---|
| `offline_models.dart` | Cached types, the sealed-text shape (format 1), receipts, local stages |
| `vault.dart` | AES-256-GCM files; associated data binds a file to its capture and slot. Keys in the platform secure store (**A0: needs human review**) |
| `draft_store.dart` | SQLCipher tables `capture`, `photo`, `lease`, `cache`; one sender lease shared by the app and WorkManager |
| `ocr_reader.dart` | ML Kit via `InputImage.fromBitmap` on RGBA decoded in memory; sidecar IDs `p<n>b<i>l<j>`, boxes 0..1, trimmed to the server's limits; pre-gate sharpness and glare (pilot heuristic) |
| `capture_service.dart` | 20 open scans per technician (warning from 15), 1 GiB device budget, "Is this the right type?", seal, undo/discard until the text receipt, repair of a held scan |
| `sender.dart` | Oldest first; create → text → photos → complete; files freed only when the photo receipt matches. Offline or captive portal: stop. 401: the whole queue waits. 429/5xx: that scan backs off. Other refusals hold only that scan |
| `background_sender.dart` | WorkManager periodic task (15 min, connected). Uses the stored access token only while it is valid; never refreshes it (refresh stays in the app) |

## On a real phone (Android 14, 7 December 2026, local stack, stub AI)

- `integration_test/offline_device_test.dart`: ML Kit, SQLCipher, Keystore and vault on 144
  synthetic and 27 real (Wikimedia Commons) labels. 95.8% of the printed synthetic values were in
  the phone's text; about 0.7 s per photo; the database and photo files are encrypted on disk.
  Scored with `integration_test/score_ocr.py`.
- `integration_test/offline_e2e_test.dart`: the real screens, offline capture of 3 scans (one kept
  as unreadable), a captive portal (nothing sent), a cut right after the first text receipt (that
  scan waits for its photos), then back online: all three received with both receipts, extraction
  run (the unreadable one skips the model).
- Found on the phone and fixed: the WorkManager task runs in the app's process; sharing the app's
  database connection, it closed it when done. It now opens its own (test:
  `test/offline_connections_test.dart`).

Still open on the phone: iOS (`fromBitmap` is read as RGBA on Android only), and the real AI
(the stub matches only "Label: value" on one line, so its values are not a quality measure).

## On a real phone, 8 December 2026 (live AI for 2 calls, then stub)

- **Live AI, 2 calls** (`gpt-5.6-terra`, effort low, prompt `ocr-text-v1`), through the e2e test:
  synthetic compressor label 4.6 s, 2,589 / 313 tokens, 6 of 6 printed values right (ML Kit's
  "0STRAVA" kept at 0.72 and flagged `low_confidence`); real K2LOK plate 5.8 s, 3,311 / 496
  tokens, every value right (0.9 MPa read as 9 bar), flow left empty (156 m³/h not converted).
  Every value cited existing line IDs. The unreadable scan made no call.
- **Real photos answer key** (27 Wikimedia Commons photos, values a person can read): ML Kit
  found 162 of 246 (65.9%), against 95.8% on the synthetic set; 5 of 27 read completely.
  Misses are mostly worn, engraved or low-contrast plates.
- **Limits and queue screen**: warning at 15, 21st refused at 20, Discard deletes the scan and
  its encrypted photo. **Fixed**: Undo left the scan as a draft no screen listed, still counted
  against the 20; drafts now show under "Not sent yet" with Send (type check again, or a new
  type) and Discard.
- **Pre-gates**: **added** the proposal's text-size and cut-off-edge checks (`text_px` median
  line height, `cut_lines` lines touching the edge). Thresholds from the 171-image run: under
  10 px (every synthetic label is 11 px or more and reads at 96%), any cut line. They flag 2 of
  27 real photos and none of 144 synthetic ones; worn or low-contrast plates still pass.
- **Contract**: `x-brd` added (US-016, US-017, from FR-4.3 in the PRD); Spectral 0 errors.
- **Open, A0 (client token handling, BC-01), not changed:**
  - Launching with no connection shows Sign in (`SessionController.restore` sets `signedOut` on a
    network error); the proposal says the app opens signed in from cached tokens.
  - The background task never refreshes the token (access token 5 min, periodic send 15 min);
    the proposal has WorkManager refresh it under the shared lease.
- **OS**: on this Realme phone a WorkManager job runs while the app's process is alive, but
  never starts the app once its process has ended. The PRD allows this ("background sync where
  the OS permits, with foreground reconciliation as the mandatory fallback"); reopening the app
  sent the waiting scans within 6 s.
