# Offline capture pilot: test checklist against proposal 0.3

Source: *Pixorex Offline Capture and Asynchronous Extraction*, version 0.3 (7 December 2026),
sections **Test plan** and **When things fail**. The proposal was read only and not changed.
Every row is one case the proposal names, in its own order.

Run on 8 December 2026: Realme phone (Android 14) over USB, the local stack (API, PostgreSQL,
MinIO, Keycloak) and the deterministic stub AI, unless a row says otherwise. Images are synthetic
labels or public Wikimedia Commons photos; no client data.

**Status:** ✅ passed · ⚠️ passed with a finding · ❌ failed · ⏸ not run (reason given)

**Where the evidence is**

| Short name | What |
|---|---|
| server | `api/tests/integration/test_offline_capture.py`, `api/tests/unit/test_ocr_pipeline.py`, `api/tests/unit/test_gs1.py`. Whole API suite: 394 pass; 1 fails (`test_staff.py::test_adding_one_unit_of_a_multi_unit_invite_cancels_the_whole_invite`), which fails the same way on the last commit without the pilot |
| phone unit | `mobile/test/` (226 tests pass) |
| Gate 1 run | `mobile/integration_test/offline_gate1_test.dart`, two phases on the phone, then database checks |
| Gate 2 run | `mobile/integration_test/offline_gate2_test.dart` on the phone, with the outage driven from the computer |
| e2e run | `mobile/integration_test/offline_e2e_test.dart`: the real screens on the phone |
| limits run | `mobile/integration_test/offline_limits_test.dart` on the phone |
| device run | `mobile/integration_test/offline_device_test.dart`: ML Kit on 144 synthetic and 27 real photos |

## Gate 1: one four-photo scan from shutter to review

| # | Case | Status | How it was tested | Evidence |
|---|---|---|---|---|
| 1.1 | App killed after photo 2; same capture ID and digests after the restart | ✅ | Gate 1 run: phase 1 saves scan A (photos 1–2) and B (1–3) offline; the run ends, which kills the app; phase 2 reopens offline | Same capture IDs and all digests after reopening |
| 1.2 | Extraction completes while the photos are still uploading (photo track throttled) | ✅ | Gate 1 run: 4 s delay on every photo upload | Fields ready with 0 of 4 photos uploaded. Server: `test_extraction_finishes_while_photos_are_still_uploading` |
| 1.3 | Photo track paused | ✅ | e2e run: the connection is cut right after the first text receipt; Gate 2: MinIO stopped for 2 minutes | The scan waited for its photos and finished on the next run; extraction was not held up |
| 1.4 | Photo binding interrupted; a retry of the same bytes completes it | ✅ | Gate 1 run: the `photos-complete` answer is lost once | Retry gave the receipt; same scan, one receipt |
| 1.5 | A 202 is lost; the repeat uses the same key | ✅ | Gate 1 run: the `ocr-extract` answer is lost once | Database: 1 attempt (attempt_no 1), 1 job, 1 delivery per scan |
| 1.6 | An expired worker returns late and changes no rows | ✅ | Server: `test_a_stale_worker_changes_nothing` (lease generation, ambiguous calls left, deliveries) | Not on the phone: needs a hang past the lease, done on the server |
| 1.7 | The stub receives text and no image | ✅ | Gate 1 run + stub request log; server: `test_payload_carries_text_and_barcodes_never_images` | Stub log: 3 requests, 0 with `has_image: true` |
| 1.8 | Files freed only after a matching photo receipt | ✅ | Gate 1 run | Files kept [true ×4] while the receipt was missing; deleted after it matched |
| 1.9 | A submission waits for the audit photos | ✅ | Server: `test_text_track_then_photo_track_with_receipts` | Submit gives 409 `audit-photos-pending` until the photo receipt |
| 1.10 | The stub's request log matches the call reservations | ✅ | Gate 1 run, database check | 3 stub requests = 3 `extraction_delivery` rows |
| 1.11 | Known-answer labels | ⚠️ | Device run: 144 synthetic labels (ML Kit found 95.8% of printed values) and 27 real photos with an answer key (65.9%) | ML Kit only; the stub's values are not a quality measure. Real-photo misses are worn, engraved or low-contrast plates |
| 1.12 | Synthetic GS1-128 labels for (10) and (17) | ✅ | Server: `test_gs1_128_element_string_with_fnc1`, `test_bracketed_human_form`, `test_barcode_sources_gate_the_field` | Unit tests; no GS1-128 image was scanned on the phone |
| 1.13 | A photo of a screen is only a negative fixture | ⏸ | Not run | No screen photo in the test sets |
| 1.14 | Pre-gate warning and override on a blurred photo and on one with no text | ✅ | Phone unit: `a flat image is not sharp, a white one is glare, an empty read has no text`, plus text size and cut-off; device run; Gate 2 run keeps warned photos with a reason | Override with a reason is stored with the photo |
| 1.15 | No extraction for a scan kept as unreadable | ✅ | e2e run (one scan kept as `cannot_get_closer`); server: `test_unreadable_scan_records_digests_without_a_job` | No attempt, no job, no AI call; ready to review. The call carries the digests, flag and reason, as section 4 of the flow says |
| 1.16 | A recognition that fails once | ✅ | Gate 1 run | Error raised once; the retry read the photo and the scan sealed |
| 1.17 | A photo whose digest differs stays unbound with no photo receipt | ✅ | Server: `test_text_track_then_photo_track_with_receipts` | 409 `photo-digest-mismatch`; no receipt |
| 1.18 | Raw photos deleted; no plain image file written during ML Kit | ✅ | Gate 1 run scans the app's support, documents and temp folders | No plain JPEG or PNG found |
| 1.19 | A lost photo receipt and two final uploads together give exactly one receipt | ✅ | Gate 1 run: scan C calls `photos-complete` twice at once | Both answers are the same receipt |
| 1.20 | Offline cold start from cached types and locations, tokens kept through network errors | ❌ | Phone, app launched with no connection | The app shows Sign in. `SessionController.restore` treats a network error as signed out. Client token handling is A0 (BC-01): not changed by an agent, raised to the lead |
| 1.21 | Storage fills during the 4th photo write after three were acknowledged | ✅ | Gate 1 run: `ENOSPC` on scan B's photo 4 | Reopened offline: original capture ID, 3 saved digests, no photo-4 file |
| 1.22 | ML Kit 15 s limit, retried once (open decision) | ⏸ | Not measured | Needs the natural-timing run; ML Kit took about 0.7 s per photo in the device run |

## Beside Gate 1: text-only prompt variants

| # | Case | Status | Reason |
|---|---|---|---|
| B.1 | Flat against layout-aware text, with and without barcodes, every arm on every scan, repeated | ⏸ | Out of scope for this pilot (decided 8 December): the pilot shows the pipeline works; accuracy needs 168–504 live calls on the 1 December PPG benchmark |
| B.2 | Wrong auto-accepts, correct abstentions, valid line citations, p95 latency against 11.5 s | ⏸ | Same. The pipeline check with 2 live calls: every value cited existing line IDs; 4.6 s and 5.8 s |

## Gate 2: a 20-scan backlog through a ten-minute GPT outage

**How it ran.** The phone captured 20 scans of 4 photos offline (80 distinct synthetic JPEGs).
It then went online with photo uploads slowed to 8 s each, one lost `ocr-extract`
acknowledgement and one replayed text upload. From the computer: a 10-minute outage of
mixed 503, 502, 500, 429 (Retry-After 5 s), network errors, timeouts and a 75 s hang every
2 minutes; MinIO stopped for 2 minutes at +90 s; the extraction worker restarted at +5 minutes.
The same faults ran under each rule. Script: `run_gate2.sh` (kept outside the repo).

**Runs.**

| Run | Rule | Result |
|---|---|---|
| 1 (12:05) | hold | **Stopped; found a bug.** The sender finished each scan's photos before the next scan's text, so on the slow link only about one text reached the server every 35 s. Fixed in `mobile/lib/features/offline/sender.dart` (all texts first, then photos; test updated in `offline_engine_test.dart`). The run then stalled when the app was closed on the phone; its 3 waiting scans were sent at the start of run 2 |
| 2 (12:49) | hold | ✅ passed, fixed sender |
| 3 (13:08) | deadline (production's 3-minute rule) | ✅ passed; ran after the API fix for MinIO (row 2.5) |

**Reconciliation** (database, per run's 20 scan IDs)

| Check | Hold (run 2) | Deadline (run 3) |
|---|---|---|
| Capture IDs | 20 of 20, distinct | 20 of 20, distinct |
| Photos and digests | 80 rows, 80 distinct digests | 80 rows, 80 distinct digests |
| Receipts | 20 text + 20 photo = 40 | 20 text + 20 photo = 40 |
| All texts on the server | about 30 s after going online | same |
| Phone uploads done | 13.5 min, 7 runs, queue empty | 13.4 min, 7 runs, queue empty |
| Lost acknowledgement | repeated with the same key: 1 attempt | same |
| Replayed text | same sealed SHA-256 as the receipt | same |
| Attempts | 20 × attempt 1, all succeeded | 18 × attempt 1 succeeded, **2 × attempt 1 timed out** |
| Scan status at the end | **20 ready to review** | **18 ready to review, 2 failed** |
| AI calls (reservations) | 27: 20 answered, 6 refused, 1 timed out | 25: 18 answered, 6 refused, 1 timed out |
| Stub log | 57 requests since Gate 1 = 57 reservations; 0 with an image | 25 requests = 25 reservations; 0 with an image |

3 hold and 3 deadline scans read every field as empty: the stub reads only "Label: value" lines,
so this is not an accuracy figure.

| # | Case | Status | Evidence |
|---|---|---|---|
| 2.1 | 20 capture IDs, 80 digests and 40 receipts reconcile, nothing lost or duplicated | ✅ | Table above, both rules |
| 2.2 | Under hold, all 20 reach review on their own with no extra attempts | ✅ | 20 ready to review, every scan on attempt 1 |
| 2.3 | …while their photos are still uploading | ⚠️ | 3 of 20 were read before their photo receipt (2 of 18 under deadline). The 10-minute outage outlasted most of the photo uploads, so the outage, not the photos, held the others. Gate 1 (row 1.2) shows a scan reaching review with 0 of 4 photos uploaded |
| 2.4 | Hold against production's rule, on the same faults | ✅ | Hold: 0 scans charged. Deadline: 2 scans failed with an attempt used and need the technician to retry. Evidence for open decisions O-20 and P-12 |
| 2.5 | MinIO outage stalls only the photo track | ✅ after a fix | Run 2: photo uploads got **500** while texts, replays and receipts carried on. **Fixed** in `api/app/services/offline_capture.py`: storage errors now give 503 `service-unavailable` (contract updated). Run 3: 503, the phone backed off and finished. Server test `test_photo_storage_down_is_a_503_and_stalls_only_the_photo_track` (added today) |
| 2.6 | Injected 429s, 503s and hangs | ✅ | Runs 2 and 3: refused calls and the hang used no attempt under hold |
| 2.7 | Starved photo link, dropped acknowledgement, replayed text | ✅ | Runs 2 and 3 |
| 2.8 | Worker restart | ✅ | Runs 2 and 3: `docker compose restart` mid-outage; no duplicate attempts or receipts |
| 2.9 | Graceful worker stop with no ambiguous call, against a hard kill that adds one | ⚠️ | Graceful restart covered (2.8). Hard kill not run on the stack; the expired-lease path that counts as ambiguous is covered by `test_a_stale_worker_changes_nothing` |
| 2.10 | Ambiguous-call allowance | ✅ | Server: `test_a_stale_worker_changes_nothing` (`ambiguous_left`), and 2.13 |
| 2.11 | Redrive windows | ✅ | Server: `test_malformed_answers_park_and_a_redrive_resumes` (a new window, audited, idempotent); `test_outage_parks_at_the_horizon_and_comes_back_when_the_breaker_closes` (auto redrive) |
| 2.12 | Server-side failures | ✅ | Stub 500, 502, 503 and network faults in runs 2 and 3: retried on the same attempt |
| 2.13 | One scan with timeouts more than 60 s apart opens the breaker rather than parking | ✅ | Server: `test_timeouts_more_than_60_s_apart_open_the_breaker_rather_than_park` (added today; the code already did this) |
| 2.14 | Wrong-type reading against one with too little text | ⚠️ | Too little text uses an attempt: `test_too_little_text_is_the_only_case_that_uses_an_attempt`. Every field empty with enough text ends `all_empty` and goes to review (6 scans in runs 2 and 3). Type correction on the phone not run |
| 2.15 | A 401 pauses the whole queue; a 409 holds one scan while the rest finish | ✅ | Phone unit: `a 401 pauses the whole queue`, `a 409 holds only that scan; the next one is sent` |
| 2.16 | Captive Wi-Fi page | ✅ | e2e run on the phone (nothing sent, counted as offline); phone unit test |
| 2.17 | Provider key error pauses the configuration until an operator resumes it | ✅ | Server: `test_no_credit_pauses_the_provider_and_uses_no_attempt` |

## Gate 3: live GPT

| # | Case | Status | Reason |
|---|---|---|---|
| 3.1 | Accuracy threshold on approved evaluation images, p50/p95 latency, tokens and cost | ⏸ | Out of scope for this pilot (decided 8 December). Needs live GPT, PPG-approved images and the threshold agreed with PPG first |
| 3.2 | Wrong auto-accept rate on review fields, mean corrections per scan | ⏸ | Same |

## Sizing exercise

| # | Case | Status | Reason |
|---|---|---|---|
| S.1 | 1,000 simulated phone uploaders, one scan then 20 four-photo scans each | ⏸ | Not run: needs a load rig; comes after Gate 2 in the plan |
| S.2 | Peak device storage on a physical target phone | ⏸ | Not measured separately |

## When things fail

| # | Situation | Status | Evidence |
|---|---|---|---|
| F.1 | App killed, phone offline or a response lost: resume from the last step, same key | ✅ | Gate 1 rows 1.1, 1.5; e2e run (cut mid-send) |
| F.2 | Photo upload interrupted, or MinIO unavailable: only the photo track waits | ✅ after a fix | Gate 2 row 2.5 (500 became 503); Gate 1 row 1.4 |
| F.3 | Rate limit, 5xx, network error or timeout: wait on the same attempt | ✅ | Gate 2 run 2: all 20 on attempt 1; server: `test_an_outage_uses_no_attempt_and_opens_the_breaker`, `test_backoff_doubles_to_the_cap_and_retry_after_wins` |
| F.4 | Key, billing or model configuration problem: calls stop, jobs stay queued, resume with one probe | ✅ | Server: `test_no_credit_pauses_the_provider_and_uses_no_attempt`, `test_no_credit_is_a_configuration_problem_not_load` |
| F.5 | Malformed answer: one free retry, a second parks the job | ✅ | Server: `test_malformed_answers_park_and_a_redrive_resumes` |
| F.6 | Cut off at the token limit, or 400/413/422: park for repair | ✅ | Server: `test_a_cut_off_answer_or_a_refused_request_parks_at_once` (added today; `truncated`, `400`, `413`, `422` each park at once, attempt unused) |
| F.7 | 4-hour horizon, or two ambiguous calls in one window: park, attempt unused; outage parks redriven when the breaker closes | ✅ | Server: `test_outage_parks_at_the_horizon_and_comes_back_when_the_breaker_closes`, `test_a_stale_worker_changes_nothing` (ambiguous calls left) |
| F.8 | Too little legible text: uses one of three attempts | ✅ | Server: `test_too_little_text_is_the_only_case_that_uses_an_attempt` |
| F.9 | Every field empty but enough text: type correction or review, never a retake | ⚠️ | Server: the job saves the detected label and suggested type. The phone's type-correction screen was not run on the phone |

## Open items found by this checklist

- **Fixed today (pilot code):** the sender let a slow photo link delay later scans' text
  (Gate 2 run 1); a MinIO outage returned 500 instead of 503 (row 2.5).
- **Existing V1 failure, not the pilot:** `test_staff.py` multi-unit invite cancellation.

- **A0, not changed by an agent:** offline cold start shows Sign in (row 1.20); the background
  task never refreshes the access token. Need the lead or architect.
- **Out of scope (decided 8 December):** Beside Gate 1 and Gate 3 accuracy runs with live GPT.
- **Not run:** screen-photo negative fixture, ML Kit natural-timing run, sizing exercise, iOS.
