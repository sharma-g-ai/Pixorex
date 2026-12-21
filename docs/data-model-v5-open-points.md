# Data Models v5: open points and answers

As of 10 Nov 2026, checked against Data Models v5 (SeaStock_Data_Models_v5.docx, Amrutha, 10 Nov, with
changes 1 to 7 from v4; it replaces the v5.1 draft). No data model point is open. The API contracts list
their own open points (SD-n) in `contracts/README.md`.

Checked against: Data Models V2, V3, v4, the v5 drafts and v5; BRD v1.3; the delivery plan (23 Oct); the
screens comparison with Geet's answers; the meeting notes of 5, 6 and 9 Nov; the PPG master list.

## Settled

| Question | Answer | Source |
| --- | --- | --- |
| P0: only 5 error codes could be held, so a malformed event (e.g. a check-in with line 2 twice) failed every later sync of that vessel | Seven codes: `invalid_line_no` and the catch-all `invalid_payload` added. A single event is never rejected; rejected only means the whole upload cannot be trusted | v5 change 7 |
| Are DN numbers unique across all customers? | Yes. v5's unique `dn_number` is correct | Vishnu, 10 Nov |
| A scanned article differs from the note line | Treated as an edge case that will not happen; no change | Vishnu, 10 Nov |
| Paint arrives before the note reaches the tablet | Not expected: the crew checks in once the note has synced to the app; no change | Vishnu, 10 Nov |
| Cancelling a wrong delivery note | A wrong note raises a popup and the admin handles it; no cancel column needed | Vishnu, 10 Nov |
| Is the IMO number required on a vessel? | Yes, always: portal, Excel import and database (`NOT NULL`, not blank). A note with a blank or unreadable IMO stores null and is flagged | Vishnu, 10 Nov; v5 change 6 |
| Where is the delivery note read? | On the server, from the PDF; the PDF is kept in object storage. BRD v1.4 must record this (BRD v1.3 FR-01 and D-07 say otherwise) | Meetings 6 and 9 Nov; v4, v5 |
| What if the IMO on a note matches no vessel? | Second extraction pass; if still no match, alert on the PPG Admin dashboard and PPG resends the note | Geet, 9 Nov offline-flow call |
| Does a flagged note leave the Overview once assigned? | Yes: flagged = no vessel yet | v5 change 3 |
| Vessel ID vs IMO | Separate columns; IMO format is outside our control | Meetings 6 and 9 Nov |
| Does the vessel password stay? | Yes, with reset at crew change | Comparison doc row 13 |
| Regions | A required column on customer (EMEA, APAC, USCA); no table; all admins global | Meeting 5 Nov |
| Imports | Vessels only, PPG Admin only; customers and first users are seeded | Meetings 5 and 6 Nov |
| Product name, shade, component type | Name = article description; shade and component type optional | Meeting 6 Nov |
| Non-paint items (about 354) | Loaded as misc; only article number and description required | Meeting 6 Nov |
| Units | Liters only; gallons converted at load (US gallon) | Meeting 6 Nov; v4 |
| Enrolment codes | 6 random digits, stored as a hash; table kept for audit; unused expired codes deleted daily | Meetings 6 and 9 Nov |
| Check-in storage | Two tables: check-in event and tally lines | Meetings 6 and 9 Nov |
| Product edit and retire | PPG Admin only; Retire is inside Edit | Meeting 5 Nov |
| Customer Admin invites colleagues | Yes for now; PPG control still to discuss | Meeting 5 Nov; row 18 |
| Customer Admin sees the audit log | Yes, own vessels only | Meeting 5 Nov; row 19 |
| Label schema | Deferred until PPG confirms it is needed | Meeting 5 Nov |

## v5 cosmetic notes

- The document title property still says "Data Models v4"; the heading correctly says "v5".
- The vessel diagram does not yet say `imo_number` is required (the text and SQL do).

## Master list facts

From PPG PMC Article Numbers Master List 10.6.26 (18,641 rows, read from the real .xlsx, not the Drive text
export):

- Article numbers have 5 to 8 digits: 186 / 13,528 / 2,866 / 2,061 rows. No duplicates, no leading zeros.
- The digits carry no meaning (no product, size or check digit); numbers were issued in sequence.
- 3,079 rows in gallons, 354 with no volume unit, 513 with zero volume.
- The 354 rows with no unit: 346 machine parts in the 600 block, 4 empty cans, 4 Restokrete.
- The 600 block has 359 rows; 13 are real paint with liters (e.g. 60028515 STELPANT PU THINNER, 10 L).
  v5's misc rule ("starts with 600 or no volume") classes those 13 as misc.

## Our follow-up work for v5

Not questions; work for us once the data model is final.

- `database/`: new migration for v5 (device takes the vessel pairing, `vessel_device_assignment` and
  `credential_hash` dropped, `delivery_note` rebuilt for server intake, the two check-in tables replace
  `delivery_note_line`, `imo_check` dropped, `external_subject` dropped, IMO required). Update
  `tests/rules.sql`.
- `api/`: `auth.py` (portal users without `external_subject`; tablets by signed sync with `public_key`),
  `core.py`, routers `devices`, `receiving`, `tablet_sync`, `transactions`; tests. The portal must store the
  IMO in its clean form, or the database refuses it.
- `contracts/`: done 10 Nov. Rewritten for v5 as `common.yaml` plus one file per domain (53 operations);
  open points SD-1 to SD-29 in `contracts/README.md`. Still to do: the API contract document.
- `web/`: screens to v5 (delivery note PDF view, flagged notes to assign).
