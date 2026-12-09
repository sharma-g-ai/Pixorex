# Change request: data model for the offline capture pilot

| Item | Detail |
|---|---|
| Date | 7 December 2026 |
| Branch | `PX-OQ-T01-offline-queue-pilot` only; not for `main` until the pilot is accepted |
| Migration | `api/migrations/versions/0010_offline_capture_pilot.py` (forward-only, additive) |
| Source | Offline Capture and Asynchronous Extraction 0.3, section *Data architecture* |
| Review | RLS and grants are A0: an architect reviews them before the pilot runs on shared data |

The V1 data model (31 tables) is frozen. The pilot adds **4 tables** and changes **7**. Every
change is additive: existing rows keep working, and existing scans are marked
`capture_protocol = 1` (legacy), so they never receive receipts.

## New tables

| Table | Purpose | Isolation |
|---|---|---|
| `scan_photo_ocr` | The sealed ML Kit text for each photo slot: format version, declared JPEG SHA-256, layout (blocks, lines, boxes), barcodes, line and barcode counts. Kept in PostgreSQL so extraction never reads MinIO. Insert-only. | RLS through the parent `scan` |
| `scan_upload_receipt` | The server's receipts, one per track: `text` (first attempt, contract, declared digests, sealed-text digest) and `photos` (bound slots, completion time). Insert-only; a replay returns the stored receipt. | RLS through the parent `scan` |
| `extraction_delivery` | One reservation per claim of an OCR extraction job, keyed by job and lease generation, written **before** the provider call. Records `answered`, `timed_out`, `refused`, `unknown` or `not_sent`. Every billable call is accounted for. | RLS by tenant |
| `provider_circuit_state` | One row per provider and model: the shared breaker (state, consecutive and recent failures, cool-down, probe token, pause reason). Shared by every worker container. | Not tenant data: no RLS; worker reads and writes, API reads |

## Changed tables

| Table | Change |
|---|---|
| `scan` | `capture_protocol` (1 = V1, 2 = offline), `expected_photo_count`, `create_snapshot` (the create request, compared on every replay), `audit_photos_complete` |
| `extraction_attempt` | `input_kind` (`photos` or `ocr_text`), `model_id`, `prompt_id`, `legible_text`, `end_reason` |
| `ai_field_value` | `evidence` (the line IDs or barcode the value cites); flag reasons may also be `source_invalid` and `barcode_mismatch` |
| `outbox_event` | Status may be `parked`. Adds `lease_generation`, `lease_owner`, `lease_expires_at`, `delivery_count`, `last_error_class`, `retry_window_started_at`, `ambiguous_left`, `malformed_left`, `parked_reason`, `parked_at` |
| `field_definition` | `barcode_sources`: a JSON array, empty by default, naming the GS1 application identifiers and symbologies that may fill the field |
| `audit_log` | Category may be `capture` (text received, photos received, job redriven) |
| `scan_photo` | Unchanged columns. For protocol 2 the key is `tenant/unit/scan/slot/<sha256>.jpg` and the row is written once; a different photo for a bound slot is refused |

## Rules

- Receipts, sidecars and readings are insert-only (no UPDATE or DELETE grant).
- An identical replay succeeds; a conflicting one is refused with 409.
- Network, database and provider retries reuse the attempt. Only a technician's retry or an
  explicit re-extraction creates a new one.
- The worker sets the job's tenant before it reads any scan data.
- Every new tenant-owned table has an isolation test (tenant A cannot see tenant B; unit X
  cannot see unit Y): `api/tests/integration/test_offline_capture.py`.
