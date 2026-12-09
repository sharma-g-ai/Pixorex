# Offline capture pilot: API and sealed-text format

Readable companion to `contracts/slice-oq-offline-capture.yaml`. V1 capture (contracts
2.21–2.27) is unchanged; these endpoints sit beside it, and their scans carry
`capture_protocol = 2`.

## Calls, in order

| # | Call | What the server does | Repeat-safe how |
|---|---|---|---|
| 0 | `GET /business-units/{buId}/offline-types` (while online: sign-in, resume, unit switch) | The unit's published types, each with its active `contract_id` and its fields (with `barcode_sources`). The phone caches it so it can start a scan offline and pin the contract | Read only |
| 1 | `POST /business-units/{buId}/offline-scans` (Idempotency-Key = `client_capture_id`) | Creates the scan with the contract **chosen offline**, `expected_photo_count`, and stores the create request | A replay must equal the stored request; otherwise 409 `idempotency-conflict` |
| 2 | `POST /scans/{scanId}/ocr-extract` | One transaction: sidecars, attempt 1, extraction job, audit row, text receipt; answers **202** | Same bytes return the same receipt; different bytes 409 `sealed-text-conflict` |
| 3 | `PUT /scans/{scanId}/audit-photos/{photoNo}` with `Content-Digest` | Photo must match the digest the text declared; written once at `tenant/unit/scan/slot/<sha256>.jpg` | Same bytes again: 204 |
| 4 | `POST /scans/{scanId}/photos-complete` | Under a lock on the scan, checks every slot and issues the photo receipt once | Replay returns the same receipt |
| 5 | `GET /scans/{scanId}/receipts` | Both receipts, for a phone that lost a response | Read only |

The phone frees its photo files only after the photo receipt matches its sealed digests slot by
slot. A technician can submit the scan for review only after the photo receipt
(409 `audit-photos-pending` before it), so an approved record always has its photos.

## Repair codes (the phone holds the scan under Needs action; the photos stay)

| Code | When | Phone's repair path |
|---|---|---|
| `contract-not-authorised` | The contract chosen offline was withdrawn, or the type is no longer published | Re-pick the type from the cache |
| `location-not-published` | The location is not in the unit's published tree | Re-pick the location |
| `forbidden` | The technician's access to the unit changed | Discard, or escalate |
| `contract-mismatch`, `photo-count-mismatch` | The sealed text disagrees with the created scan | A phone bug: report it |

A 401 pauses the phone's whole queue until sign-in; a 409 holds only that scan.

## Sealed text (format version 1)

```json
{
  "format_version": 1,
  "contract_id": "…",
  "photos": [
    {
      "photo_no": 1,
      "jpeg_sha256": "<64 hex>",
      "width": 1600, "height": 1200,
      "blocks": [
        { "id": "p1b1", "box": [0.1, 0.1, 0.6, 0.3],
          "lines": [ { "id": "p1l1", "text": "Batch No. SF6610", "box": [0.1, 0.1, 0.6, 0.15] } ] }
      ],
      "barcodes": [ { "id": "p1c1", "symbology": "ean13", "raw": "8901860810018", "box": [0.2, 0.6, 0.8, 0.8] } ],
      "pre_gate": { "scores": { "blur": 0.12 }, "kept_reason": null }
    }
  ],
  "unreadable": false,
  "unreadable_reason": null
}
```

- Boxes are `[left, top, right, bottom]`, each from 0 to 1 of the photo.
- Entry ids (blocks, lines, barcodes) are unique across the scan; the model cites them.
- Photos are numbered 1..n with no gap, and n equals `expected_photo_count`.
- Symbology names are ML Kit's, in lower case (`ean13`, `upca`, `ean8`, `code128`,
  `datamatrix`, `qr`, …). The server parses GS1 content itself.
- Limits (settings `PIXOREX_OCR_SIDECAR_*`): 64 KiB per photo, 128 KiB per scan, 400 lines and
  32 barcodes per photo, 1,024 characters per entry. Over a limit: 413 `sealed-text-too-large`.
- The phone persists the sealed bytes before sending them, so a retry sends identical bytes.

### Kept as unreadable

When the technician keeps a scan as unreadable, the phone sends the same call with
`"unreadable": true` and `unreadable_reason` (`label_damaged`, `cannot_get_closer`,
`reflective_surface`, `other`). The server records the declared digests with **no extraction
job and no attempt** (`attempt_no` is null in the receipt), and the scan moves to
`ready_to_review` without values. The photo track then works as usual, so the reviewer gets the
audit photos.

## Extraction outcomes (worker, outbox event `extraction.ocr_run`)

| Situation | Job | Attempt |
|---|---|---|
| Valid reading | done; scan `ready_to_review` | succeeded |
| Valid reading, every field empty, enough text | done; type correction or review | succeeded (`end_reason all_empty`) |
| Too little legible text, or no text at all | done; scan `failed` (or `retake_required` after 3) | **failed, counts** (`too_little_text`) |
| 429, 5xx, network error | retried: 2 s doubling to 30 s with jitter, Retry-After wins | unused |
| Timeout while the provider is healthy | retried; uses one of 2 unclear-call allowances, then parks | unused |
| Timeouts during an outage (breaker open) | retried after the cool-down; one probe call first | unused |
| Malformed answer | one free retry, then parks | unused |
| Truncated answer, 400 / 413 / 422 | parks | unused |
| Key, billing or model problem (401 / 403 / 404) | provider paused; jobs wait; `ocr_redrive.py --resume` | unused |
| 4-hour retry horizon passes | parks; redriven automatically when the breaker closes | unused |
| Parked after 2 unclear calls | needs an operator: `ocr_redrive.py <event-id> "reason"` | unused |
