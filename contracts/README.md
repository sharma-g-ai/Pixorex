# SeaStock MVP API contracts (v5)

OpenAPI 3.1 contracts for the whole MVP: the tablet, every screen of the web portal, and the delivery
note intake. Written in the same shape as the Pixorex V1 contracts, but split by the **six domains
of SeaStock Data Models v5** instead of by sprint slice.

**Sources:** SeaStock Data Models v5 (file SeaStock_Data_Models_v5.docx, Amrutha, 10 Nov 2026, with
changes 1 to 7 from v4; 16 tables in 6 domains; it replaces the earlier v5.1 draft), BRD v1.3
(21 Oct 2026), the 5 Nov screens, and the decisions of 5, 6, 9 and 10 Nov 2026 recorded in
`docs/data-model-v5-open-points.md`. Where the BRD and v5 differ, v5 is followed.

Every endpoint carries `x-roles`, `x-brd` (BRD v1.3 requirement IDs), `x-ticket` and `x-sprint`.
`x-ticket: none` means no Jira ticket covers it yet; `x-sprint: To confirm` means the sprint is not
known. No point is open; each decision and its source is listed below.

## Files

| File | Data model domain | Covers | Endpoints |
|---|---|---|---|
| `common.yaml` | Shared | Auth (portal token, tablet signature, intake key), RFC 9457 errors, paging, Idempotency-Key, shared types; `/health` | 1 |
| `domain-1-customers-vessels-users.yaml` | 1. Customers, vessels and users | Me, users and invites (incl. invite preview and accept), customers, vessels, vessel Excel import, vessel password reset | 17 |
| `domain-2-tablets-enrolment-sync.yaml` | 2. Tablets, enrolment and sync | Tablet list, prepare to retire, retire now, revoke, enrolment codes, enrolment, sync sessions, held sync events | 13 |
| `domain-3-article-master.yaml` | 3. Article master | Master item list, add, edit and retire, bulk load, tablet download | 5 |
| `domain-4-delivery-notes.yaml` | 4. Delivery notes | PDF intake from the ERP, notes, assigning flagged notes, PDF links, the tablet's notes to check in; the check-in event | 7 |
| `domain-5-stock-ledger.yaml` | 5. Stock ledger | Stock and consumption roll-ups, one vessel's stock, transactions, portal adjustment, unrecognised scans, tablet stock and transactions; the item and adjustment events | 10 |
| `domain-6-audit.yaml` | 6. Audit | Audit log | 1 |
| **Total** | | | **54** |

## End-to-end flow

0. Setup: an admin issues a 6-digit enrolment code (`POST /vessels/{vesselId}/enrolment-codes`); the
   tablet checks it (`POST /tablet/enrolment/check`), the crew confirms the vessel, and it enrols
   (`POST /tablet/enrolment`, sending its P-256 public key), then downloads the master list
   (`GET /tablet/articles`).
1. Server: a delivery note PDF arrives (`POST /delivery-notes/intake`); the server reads it and
   assigns it to the active vessel with that IMO, or, after a second extraction pass, flags it for a
   PPG Admin (`GET /delivery-notes?status=unassigned`, `POST /delivery-notes/{deliveryNoteId}/assign`).
2. Tablet, online: downloads its notes (`GET /tablet/delivery-notes`).
3. Tablet, offline: the crew checks the note in, scans cans out, records baseline or adjustments.
4. Tablet, online: `POST /tablet/sync-sessions` → `POST /tablet/sync-sessions/{sessionId}/events`
   (one or more) → `POST /tablet/sync-sessions/{sessionId}/complete`.
5. Server: each event is applied (posts ledger rows; unknown article numbers are held as
   unrecognised scans), duplicate, or quarantined (held for an admin with one of seven codes; the
   catch-all is `invalid_payload`). A single event is never rejected; rejected means the whole
   upload cannot be trusted, which fails the session. A succeeded session moves the vessel's last
   sync.
6. Portal: `GET /stock?group_by=…`, `GET /vessels/{vesselId}/stock`, `GET /consumption`,
   `GET /transactions`, `GET /delivery-notes`; review with `GET /unrecognised-scans` →
   `POST /unrecognised-scans/{scanId}/match`, and `GET /quarantined-events` →
   `POST /quarantined-events/{eventId}/close`.
7. Tablet: `GET /tablet/stock` and `GET /tablet/transactions` refresh its offline copy.

## Rules

1. Base path `/api/v1`. UUIDs, UTC times, dates `YYYY-MM-DD`. Volumes in liters only.
2. Three callers: portal users with a Keycloak token (`ppg_admin` sees every customer; all PPG
   Admins are global; `customer_admin` sees one customer); tablets, which sign every call with their
   P-256 key pair (`seastock_tablet`; the vessel is the one on the device row); and the delivery note
   intake (`system`, intake key). Crew have no accounts; tablet rows name the tablet, never a person.
3. Scope comes from the caller, never the request. Another customer's vessel is 404; asking for
   another customer in a filter is 403.
4. Errors: RFC 9457 `application/problem+json`; the `type` URI is the error code.
5. Retries are safe: `Idempotency-Key` on portal creates; client-made IDs on tablet uploads
   (`client_sync_id`, `client_event_id`, `client_txn_id`).
6. The stock ledger and check-ins are insert-only. Corrections are new adjustments. Liters are a
   snapshot at posting.
7. Negative stock is allowed and surfaced (`GET /stock?group_by=vessel_article&negative_only=true`),
   never blocked.
8. Unknown article numbers are held as unrecognised scans, never quarantined or rejected; only a PPG
   Admin matches them. Misc items have cans and no liters (null, never 0).
9. Region is a label and filter on customers only; roll-ups are vessel, customer and PPG level.
10. CSV export: list and roll-up endpoints return `text/csv`, unpaged, with `Accept: text/csv`.
11. Articles are never deleted; a PPG Admin edits and retires them, and retired articles still match.
    The label schema is deferred until PPG confirms it is needed, so it has no endpoints.
12. A vessel has one active tablet; a tablet is enrolled once. A new tablet enrolls only after the
    old one has retired or been revoked.
13. Imports are all-or-nothing, PPG Admin only, and re-runs add only new rows. Customers and the
    first users are seeded, not imported. A vessel's customer cannot change; its IMO is required,
    stored in one clean form, and only a PPG Admin corrects it.
14. An enrolment code is shown once, when issued; only a keyed hash is stored.
15. Delivery note numbers are unique across all customers (confirmed 10 Nov).

## Tools and checks

```bash
python contracts/check.py                                                              # refs, labels, path params, unique operationIds
npx @stoplight/spectral-cli lint contracts/common.yaml contracts/domain-*.yaml --ruleset contracts/.spectral.yaml
npx @stoplight/prism-cli mock contracts/domain-2-tablets-enrolment-sync.yaml           # mock server on :4010
```

Checked on 10 Nov 2026:

- `check.py`: 54 operations in 7 files, no errors.
- Spectral with `.spectral.yaml` (the Pixorex rules: x-roles, x-brd, kebab-case paths,
  problem+json): 0 errors. The 36 warnings are all "unused component", for parts of the shared
  files used from other files, as in the Pixorex set.
- A further script resolved every `$ref` and discriminator mapping, checked every `required` name
  exists, checked each path's security against its roles, searched for V2 terms left behind, and
  validated all 27 examples against their schemas: 0 errors. It was confirmed to catch an injected
  bad enum, an extra V2 field and a broken `$ref`.
- Prism mock servers started on all six domain files and answered as expected, including refusing
  a customer without a region, a vessel sent with `receiving_mode`, a non-6-digit enrolment code, an
  edit to `article_number`, and a stock roll-up without `group_by`.

## Coverage check (10 Nov)

Every v5 table, every function a caller triggers, every status move, every item in v5's "Screens"
column, and every read and action of the 5 Nov portal screens maps to an endpoint:

| Domain | Tables | Functions and screens covered |
|---|---|---|
| 1 | customer, vessel, app_user, invite | customers add, edit, filter by status and region; vessels add, edit, import (`import_vessels`), reset password (`record_vessel_password_reset`), opening stock and last sync shown; user admin, invites and set password |
| 2 | device, device_enrolment_code, sync_session, quarantined_event | issue and cancel code (`issue_enrolment_code`), check and enrol (`check_enrolment_code`, `enrol_device`), Tablets tab (`request_device_retirement`, `retire_device`, revoke), sync and the tablet's final sync, review queue |
| 3 | article | Products add, bulk load, edit, retire; tablet first-sync download |
| 4 | delivery_note, delivery_note_checkin, delivery_note_checkin_line | intake, Overview flagged notes and assign, Activity, note detail with PDF, tablet notes to check in and PDF, check-in (`record_checkin`), CSV per line and reports by article |
| 5 | inventory_transaction, vessel_stock, unrecognised_scan | Sea Stock and consumption views, roll-ups, negative-stock alerts, transaction history, portal adjustment, review queue (`match_unrecognised_scan`), tablet check-out, baseline, inventory, transactions |
| 6 | audit_log | Activity, audit log tab (Customer Admin: own vessels) |

The coverage check added three things the first draft lacked: the Overview's "Late or no sync"
filter (`synced_before` on `GET /vessels`), reports by article on check-in lines (`article_id` and
`rows=lines` on `GET /delivery-notes`, `article_id` on `GET /transactions`), and the matched
article on a delivery note line (`unrecognised_scan` on each check-in line). No endpoint is needed
for background jobs: `ensure_audit_log_partitions()`, the daily enrolment-code cleanup and the
notification e-mails.

## Changes from the V2 contract set (0.2.0)

| Area | 0.2.0 (Data Models V2) | 0.3.0 (Data Models v5) |
|---|---|---|
| Files | 10 files by area | 7 files: common plus one per data model domain |
| Endpoints | 47 | 54: customer import removed; invite preview and accept, article edit, delivery note intake, assign and PDF link, tablet delivery notes and PDF link added |
| Customers | No region; Excel import | Region required (EMEA, APAC, USCA); seeded, no import |
| Vessels | IMO is the vessel ID, 7 digits with check digit; receiving mode; PPG Admin adds | vessel.id is the key; IMO separate, required, clean form, no check digit, PPG Admin corrects it; no receiving mode; Customer Admin adds and edits own vessels; import PPG Admin only |
| Tablets | Server-issued credential (bearer); vessel_device_assignment | P-256 key pair only, signed calls; pairing on the device row; tablet_code (TAB-nnnn) |
| Enrolment code | 8 characters | 6 digits, keyed hash, 5 attempts per install_id per 15 minutes |
| Articles | 6 digits; product type, pack size, component 1K/base/hardener; never retired | 5 to 8 digits; item_class paint or misc; shade, component type and unit volume optional; edit and retire; all-or-nothing import |
| Delivery notes | Captured on the tablet, uploaded with lines; IMO check; no PDF | PDF intake; read and assigned by the server; flagged when unmatched; PDF kept; the tablet sends a check-in |
| Ledger | received_at; source dn_scan; liters required | created_at; source checkin; liters null for misc items |
| Held events | Included unknown_article and duplicate_dn_number | Seven codes with the catch-all invalid_payload; a single event is never rejected; unknown articles always go to unrecognised scans |
| Audit | Vessel only | Vessel and customer; system actor for the server |

## Decision-pending

Nothing is open. All points were decided by 10 Nov.

Decided on 10 Nov (the source is given for each):

| # | Point | Decision | Source |
|---|---|---|---|
| SD-23 | How delivery notes reach the server | `POST /delivery-notes/intake`: the ERP posts the file with the intake key; PDF for now. Built to take more later: other file types join the accepted list (else 415), and other channels (e-mail inbox, file drop) become adapters calling the same intake. A file whose DN number cannot be read is refused (422), as v5 stores no note without one | Vishnu, 10 Nov |
| SD-1 | Tablet signature format | ECDSA P-256 / SHA-256; headers X-Device-Id, X-Timestamp, X-Signature over method, path, timestamp and body hash; the timestamp is not checked against the server clock (tablet clocks drift; uploads carry client IDs) | P-256 is the curve both Android Keystore and the iOS Secure Enclave support |
| SD-3 | Who closes held sync events | PPG Admins only | 5 Nov screens: `close-held-events` |
| SD-4 | When `baseline_closed` applies | A baseline line from another `client_batch_id` after the first baseline has posted | v5: `baseline_batch_id` is set once, at the first baseline |
| SD-6 | CSV | `Accept: text/csv`, unpaged | Our choice |
| SD-7 | Events per upload call | 200 | Our choice |
| SD-10 | Customer Admins and the review queues | They see their own vessels' items, but cannot match or close | 5 Nov screens: `view-review` for both roles |
| SD-14 | Invite period | 7 days | 5 Nov screens |
| SD-15 | Vessel password | At least 12 characters; the admin who resets it gives it to the crew | 5 Nov screens |
| SD-16 | Master item import | All-or-nothing; new numbers added; existing articles left as they are; missing ones stay | PPG's file (18,641 rows) has no row breaking the rules; v5 vessel import is all-or-nothing; portal edits must not be undone |
| SD-22 | Re-sent check-in | Same device = duplicate; another device = `checkin_exists` | One active tablet per vessel |
| SD-24 | Assigning notes | PPG Admins only; active vessels only | Geet 9 Nov (PPG Admin dashboard); v5 matches only active vessels |
| SD-25 | Editing a vessel's IMO | A PPG Admin may correct it; it stays required, unique and clean | v5 keeps the IMO separate because formats vary |
| SD-26 | Enrolment attempt limit | 5 per install_id per 15 minutes | v5's own example |
| SD-27 | Portal password | At least 8 characters | 5 Nov screens |
| SD-29 | Vessel import | Template customer_code, imo_number, name; existing vessels left as they are | No PPG vessel file exists |

Settled before 10 Nov: SD-2 (PPG Admin and the vessel's Customer Admin adjust stock), SD-8 (5 to 8
digits), SD-9 (all admins global), SD-11 (own set-password screen), SD-12 (users seeded), SD-13
(article edit with Retire inside), SD-18 (a retired tablet can no longer sync), SD-19 (a wrong IMO
leaves the note unassigned and flagged), SD-20 (unlisted tablet is a warning), SD-21 (seven
held-event codes). Not contract questions, so dropped: SD-5 (which Jira story holds sync) and
SD-17 (Customer Admin invites: kept for now, parked by Geet on 5 Nov).

## Not covered

Signing in itself (Keycloak does that). Nothing from Phase 2 (forecasting, thresholds, stock-take).

## Review

The contracts need to be reviewed and agreed by the Backend Lead, the Flutter developers and the
portal developers before dependent work starts.
