# Pixorex API for the mobile app

For the Flutter app (technician screens). Written 19 Oct 2026 by the API side. The machine-readable source of truth is `contracts/*.yaml`; this page is the guide.

**Team status and your task list:** [handover.md](handover.md).

**Who owns what.** The API and the contracts belong to the API side; `mobile/` belongs to the app. If a screen needs data the API doesn't give, ask the API side and we change the contract first, then the code. Don't work around it.

---

## 1. Run the backend on your laptop

Follow [local-setup.md](local-setup.md) (`docker compose up -d` from the repo root). Then:

| What | Address |
|---|---|
| API | `http://<host>:8000/api/v1` |
| Keycloak (sign-in) | `http://<host>:8080/realms/pixorex` |
| Mailpit (sign-in codes and other emails) | `http://localhost:8025` |

**Testing on a phone or emulator.** The phone can't use `localhost`. Put your laptop's network address in `.env` and restart:

```
KC_HOSTNAME=http://192.168.1.20:8080
```

This changes both the sign-in address and the token issuer the API checks, so they stay the same. Then use `http://192.168.1.20:8000/api/v1` for the API. If the phone can't connect, allow ports 8000 and 8080 through the laptop's firewall.

**Test accounts** (all in company "PPG", unit Plant 04):

| Email | Role |
|---|---|
| tech1@demo.local | Technician, active |
| tech2@demo.local | Technician, invited (email not verified yet) |
| dual@demo.local | Technician in Plant 04 and BU Admin in Plant 05 |

Everyone signs in with their email; the code goes to Mailpit. There are no phone numbers or SMS codes (D-12, 19 Nov 2026): activation asks for the name only.

---

## 2. Sign-in (Keycloak)

| Setting | Value |
|---|---|
| Client id | `pixorex-mobile` (public client, no secret) |
| Flow | Authorization Code + PKCE (S256) in the system browser (AppAuth) |
| Redirect URI | `com.pixorex.mobile:/oauth2redirect` |
| Sign-out redirect | `com.pixorex.mobile:/logout` |
| Optional scope | `offline_access` |

Keep tokens in secure storage (Keychain / Keystore). Refresh without asking the user. Five wrong codes lock sign-in for 30 minutes (Keycloak shows the lock).

**Sign-out:** call `POST /me/sign-out`, then end the Keycloak session.

The **token handling in the app is A0**: it needs architect sign-off (CONSTITUTION §5).

---

## 3. Every API call

| Header | When | Notes |
|---|---|---|
| `Authorization: Bearer <access token>` | Always, except invite preview and accept | Missing or expired → 401 |
| `X-Device-Id` | Every call, except invite preview and accept | Make it once per install and keep it. Missing → 400 |
| `Idempotency-Key: <uuid>` | Every create and every POST the contract marks | Keep one key per user action and reuse it on retry: for 24 hours the same key with the same request returns the first answer; with a different request → `409 idempotency-conflict`. For creating a scan it **must equal** `client_capture_id` |

**Errors** are `application/problem+json`. Read the `type`: `/problems/<code>`, e.g. `/problems/scan-attempts-used`. `detail` is a sentence you can show. Validation errors (400) also carry `errors: [{field, message}]`; some 409s carry `fields` (the labels to show).

**Timestamps** are ISO 8601 with a UTC offset, e.g. `2026-10-19T09:30:00Z`. A time without an offset is refused.

**Lists** are paged: `?limit=` (1–100, default 25) and `?cursor=` from `page.next_cursor` (null on the last page).

---

## 4. Endpoints the app uses

All of these are built and tested.

| Screen area | Endpoint | Contract |
|---|---|---|
| Activation | `POST /invites/preview`, `POST /invites/accept` | 1.6, 1.7 |
| Home, unit switch | `GET /me`, `PUT /me/active-unit` | 1.1, 1.2 |
| Sign-out | `POST /me/sign-out` | 1.3 |
| Location picker (cache it) | `GET /business-units/{buId}/locations/published` | 2.9 |
| Equipment types (cache them) | `GET /business-units/{buId}/equipment-types?include=fields`, `GET /equipment-types/{typeId}` | 2.10, 2.12 |
| Pick the type from the label (auto schema selection) | `POST /business-units/{buId}/schema-matches` | 2.28 |
| Capture | `POST /business-units/{buId}/scans` | 2.21 |
| Photos | `PUT /scans/{scanId}/photos/{photoNo}` | 2.22 |
| Upload done | `POST /scans/{scanId}/upload-complete` | 2.23 |
| Results | `GET /scans/{scanId}` | 2.24 |
| Scan details, history | `GET /scans/{scanId}/history` | 3.28 |
| Retry, type mismatch | `POST /scans/{scanId}/retry-extraction`, `POST /scans/{scanId}/re-extract` | 2.25, 2.26 |
| Discard | `POST /scans/{scanId}/discard` | 2.27 |
| My Scans | `GET /me/scans` | 3.1 |
| Submit, fix and resubmit | `POST /scans/{scanId}/revisions` | 3.2 |
| Delegated review | `GET /me/review-batches`, `GET /review-batches/{batchId}`, `GET /scans/{scanId}/review`, `POST /scans/{scanId}/decisions` | 3.15, 3.11, 3.4, 3.5 |
| Notifications | `GET /me/notifications`, `POST /me/notifications/{id}/read`, `POST /me/notifications/read-all` | 3.19–3.21 |

---

## 5. Capture, step by step

1. **On the phone:** make `client_capture_id` (a UUID) when the photo is taken, and keep it with the queued scan. The offline queue lives only on the phone.
1a. **Pick the type from the label** (auto schema selection, standup 26 Nov 2026): the technician no longer chooses an equipment type. After the photos, read each one on the phone with ML Kit text recognition and send the texts, in photo order: `POST /business-units/{buId}/schema-matches` `{ocr_texts: [...]}` (1–4).
   - **200** `{equipment_type_id, equipment_type_name, outcome, match_confidence, detected_label}`: use `equipment_type_id` to create the scan. `outcome` is `matched` (an existing type fitted at 0.75 or more) or `created` (no type fitted, so the API made and published a new one from the label; show it as new).
   - **422** `label-not-read`: nothing was read, or the AI couldn't tell what the label is. Ask for closer photos.
   - **503** `ai-unavailable`: try again later.
   - Don't ask again for the same photos: a second call for a new kind of label makes a second new type.
   - A retake keeps the old scan's type and skips this call, but still sends the OCR text in step 4.
2. **Create the scan** with `client_capture_id`, `equipment_type_id`, `location_node_id`, `photo_count` (1–4), `captured_at`, and `retake_of_scan_id` for a retake. Send `Idempotency-Key` = `client_capture_id`.
   - **201:** new scan, `processing_status: "uploading"`, with its `record_no`, 10 digits, e.g. `1000000040` (show it as `100 000 004 0`).
   - **200:** the same capture was sent before; this is the same scan. Safe after a lost connection, and never counted twice.
   - **409:**
     - `idempotency-conflict`: same id, different details;
     - `type-not-published`;
     - `location-not-published`;
     - `invalid-state`: a retake target that isn't yours, or isn't rejected, failed or "retake required".
3. **Upload each photo**: `PUT /scans/{scanId}/photos/1` … with header `Content-Type: image/jpeg`, the raw JPEG bytes as the body, and header `Content-Digest: sha-256=:<base64 of the SHA-256>:` (RFC 9530).
   - Max 2 MB (2 × 1024 × 1024 bytes).
   - Sending the same number again replaces it.
   - **400:**
     - `photo-too-large`;
     - `digest-mismatch`;
     - `validation`: not a JPEG, or a photo number outside 1–4.
4. **Confirm**: `POST /scans/{scanId}/upload-complete` with body `{ocr_texts: [...]}` (the same texts as step 1a) → **202** `{attempt_no: 1, processing_status: "extracting"}`.
   - With `ocr_texts` the AI fills the fields from the text, not the photos. Retry and re-extract reuse the same text. Without a body the photos are read, as before.
   - Safe to repeat.
   - **409** `photos-missing`: a photo number is missing.
   - **409** `invalid-state`: already confirmed, for example a repeat after a lost answer once extraction has moved on. Not an error: read `GET /scans/{scanId}` and carry on from its `processing_status`.
5. **Wait for the AI:** poll `GET /scans/{scanId}` until `processing_status` is `ready_to_review`, `failed` or `retake_required`. There is no push.
   - Pace: every 2 seconds for the first 20 seconds, then every 5 seconds.
   - After about 30 seconds, show "taking longer than usual" and keep polling. A busy queue or a retry on the backend can keep the scan in `extracting` longer than that.
   - `failed`: the technician can retry (step 7). `retake_required`: all 3 attempts are used, so only a retake is left (step 2, `retake_of_scan_id`).
6. **Results** (`GET /scans/{scanId}`):
   - `fields`: each with `ai_value`, `confidence` and `flag_reasons`.
   - `latest_attempt`: holds `detected_label` and `suggested_type_id` for the type mismatch screen.
   - `photos[].view_url`: signed, valid 15 minutes. Fetch a new one after that.
7. **Then one of these:**
   - **Retry**, only when `failed`;
   - **Re-extract** as another type, only when `ready_to_review`;
   - **Discard**, only before submitting.

   Retry and re-extract need the scan still unsubmitted. **3 attempts** in total, then `409 scan-attempts-used`: retake only.

**Status names** (`processing_status`): `uploading`, `extracting`, `ready_to_review`, `failed`, `retake_required`. `queued_on_phone` exists only on the phone. `review_status`: `draft`, `waiting_for_approval`, `approved`, `rejected`, `closed` (replaced by a retake), `discarded`.

**Sending a backlog.** When the network returns, send the queued scans oldest first, and no more than 2 at a time (steps 2 to 4 for one scan, then the next). The AI works through scans in the order they are confirmed, so one large burst makes every other scan wait, including one the technician is watching. Every call in steps 2 to 4 is safe to repeat after a lost connection.

---

## 6. Self-review and submit (`POST /scans/{scanId}/revisions`)

Allowed when the scan is a draft that's `ready_to_review`, or when it was `rejected` (fix and resubmit). Send `Idempotency-Key`.

```json
{
  "fields": [
    {"field_key": "serial", "verification_state": "corrected", "value": "SN-1077"},
    {"field_key": "barcode", "verification_state": "unreadable", "unreadable_reason": "label_worn"},
    {"field_key": "model", "verification_state": "accepted"}
  ],
  "submit_anyway": false
}
```

**Rules:**
- Every field the AI flagged (non-empty `flag_reasons`) needs an entry, else `409 flags-not-reviewed`.
- `accepted` keeps the AI value. Fields you don't send are kept as the AI read them.
- `corrected` needs `value`.
- `unreadable` needs `unreadable_reason` (`label_worn`, `not_on_nameplate`, `covered_or_unreachable`, `other`). `other` needs a `note`.
- A **required** field that ends with no value is empty. Marked unreadable doesn't count as empty.
  - Empty without `submit_anyway: true` → `409 required-fields-empty`, with the labels in `fields`.
  - With it, send those fields as `left_empty`; they're listed in `empty_required_fields`.
- **201:** the scan is now `waiting_for_approval`. After a rejection, the fix goes back to whoever rejected it.

Progress before submitting stays on the phone.

---

## 7. My Scans (`GET /me/scans`)

Your own scans, newest change first. Filters: `bu_id`, `tab`, `review_status`, `equipment_type_id`, `from`, `to` (dates, on the capture time), `q`.

| Tab | Contains |
|---|---|
| `needs_action` | Drafts that are `ready_to_review`, `failed` or `retake_required`, and any `rejected` scan |
| `in_progress` | Drafts that are `uploading` or `extracting`, and `waiting_for_approval` |
| `approved` | `approved` |
| `all` (or none) | Everything except discarded (ask for those with `review_status=discarded`); closed ones are listed |

`q` searches the type name, the submitted values (serial etc.) and the location path.

---

## 8. Not ready yet, or different from what you might expect

| Item | What it means for the app |
|---|---|
| AI extraction runs in the worker (21 Oct) | After upload-complete, poll `GET /scans/{scanId}`: usually `ready_to_review` in seconds, or `failed` (retry) / `retake_required` after 3 attempts. Needs `PIXOREX_OPENAI_API_KEY` in the backend's `.env`. |
| Invite link opens the web page `/activate#token=…` | How a technician's link opens the app (deep link or app link) is **not decided**. Agree it with the API side before building T 03–05. |
| Phone number change (1.4, 1.5) | Removed (D-12, 19 Nov 2026): no phone numbers. |
| Photo link name | `view_url` in `GET /scans/{scanId}`, `url` in `GET /scans/{scanId}/review`, as each contract says. |
| `photo_count` | Not stored (no database column yet). Upload-complete checks photos 1..n have no gap. Send exactly the photos you said. |
| Monthly scan limit (402) | Counted, never refused yet: where the limit lives is undecided. |
| Rate limit (429) | Not built yet. |
| Photo upload route (O-17) | Through the API, as above. If it changes to direct-to-storage links, the contract changes first. |
