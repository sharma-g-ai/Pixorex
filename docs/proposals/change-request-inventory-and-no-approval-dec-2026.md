# Change request: Inventory key, and no approval step

| | |
|---|---|
| Date | 14 Dec 2026 |
| Status | **Built on 17 Dec 2026 at the raiser's instruction, before sign-off. Approval from the owner and the Technical Architects is still outstanding.** Not committed or deployed beyond a local stack |
| Raised by | Divya Amrutha Yalla, from the Dec 2026 team meeting decisions |
| Needs approval from | The owner and the Technical Architects (Geetashish Sharma, Suchith Veeramalla) |
| Affects | Domain 3 (`field_definition`), Domain 4 (`scan`), Domain 5 (all six tables), Domain 6 (`audit_log`, `notification` checks); contracts S3–S5; web; mobile |

## 1. Decisions this implements

From the meeting:

1. A scan type can have one **primary key field**. Inventory groups the type's scans by that field's value and shows a count per value. The value can repeat.
2. **The BU Admin approval and rejection step is removed.** The technician's check before Submit is the only gate. BU Admins and Enterprise Admins can edit a scan's values directly, using its photos.
3. **Delegation is removed** from the web app (it only existed to share approvals).
4. Inventory is filtered by **location and a date range**. No "site sweep" concept, so nothing is stored for it.
5. The primary key must be filled before Submit. When it is empty, the phone offers the key values already used for that type (an online lookup).

Agreed afterwards with the raiser:

- Inventory counts **every submitted scan** of the type (no approval needed). Drafts and discarded scans are not counted.
- "Submit anyway" stays for other required fields; it is blocked only while the **primary key** is empty.
- The key lookup is online only.
- Enterprise Admin sees Inventory for all units and locations; a BU Admin sees their own unit.
- BU Admin and Enterprise Admin scan screens show a **timeline** of each scan's actions (captured, read by AI, submitted, edited by an admin, retaken, discarded).

## 2. Database changes

### 2.1 Add (Domain 3)

| Table | Change |
|---|---|
| `field_definition` | **Add** `is_primary_key boolean NOT NULL DEFAULT false` |
| `field_definition` | **Add** `CHECK (NOT is_primary_key OR (is_required AND data_type IN ('text', 'number')))` |
| `field_definition` | **Add** `CREATE UNIQUE INDEX uq_field_definition_primary_key ON field_definition (type_version_id) WHERE is_primary_key` (at most one per type version; none is allowed) |

The existing freeze trigger already locks it at publish. Existing published types keep `false` and can't change (types can't be edited after publish), so a new type is needed to use Inventory. Testing will use a new "Paint can (universal)" type.

No new index on `revision.values_json` is proposed now; the Inventory query reads one type in one unit at a time. Add an expression index later only if measured slow.

### 2.2 Remove (Domain 5): approval, delegation, escalation

| Object | Change | Why |
|---|---|---|
| `review_decision` | **Drop table**, with trigger `trg_review_decision_not_own_scan` and function `block_self_decision()` | No approve or reject |
| `review_batch` | **Drop table** | No delegation |
| `review_assignment` | **Drop table** | No delegation |
| `escalation` | **Drop table** | Nothing waits for approval, so nothing escalates |
| `user_unit_role.is_trusted_reviewer` | **Drop column** | Only chose delegation targets |
| `revision.resubmit_to_user_id` | **Drop column** | No rejection to resubmit |
| `revision.origin` | Allowed values `technician_review`, `rejection_fix` → **`technician_review`, `admin_edit`** | Admin edits become a new revision (see 2.4) |
| `revision.submitted_by` | Meaning widens from "the scan's own technician" to "the person who saved this revision" | Admin edits |

Kept: `revision` and `revision_field` (the record of what was submitted and what the technician changed), `ai_field_value`, `audit_log`.

### 2.3 Status and check values

| Column | Today | Proposed |
|---|---|---|
| `scan.review_status` | draft, waiting_for_approval, approved, rejected, closed, discarded | **empty (null) until submitted; then submitted, closed or discarded.** The column becomes nullable and loses its default |
| `notification.kind` | 17 kinds | Remove `scan_waiting_1d`, `scan_waiting_1w`, `scans_escalated`, `escalation_reminder`, `batch_delegated`, `batch_no_progress`, `batch_reminder`, `batch_reassigned`, `batch_taken_back`, `scan_removed_from_batch`, `scan_approved`, `scan_rejected`, `decision_overridden`, `ea_delegated_in_unit`. **Keep** `unit_no_bu_admin`, `invite_expired`, `export_ready` |
| `audit_log.category` | includes `review`, `override`, `escalation` | Keep `review` (submit and admin edit); stop writing `override` and `escalation`. Old audit rows keep them, so the check keeps all values (audit is insert-only evidence) |

Existing rows move once, in the same migration:

- `waiting_for_approval`, `approved` → `submitted`
- `draft` → empty (not submitted yet)
- `rejected` → empty: the technician checks and submits it again; it is not counted in Inventory until then
- Notifications of removed kinds are deleted (bell-panel items, not evidence)

Why `draft` goes: a scan that is not submitted yet has an empty review status, and its processing status (`ready_to_review`, `failed`, `retake_required`) already says what the technician has to do. Why the other two stay (neither is counted in Inventory):

- `discarded`: the technician threw the scan away (wrong item, bad photos) instead of submitting it.
- `closed`: the original of a retake. A scan that failed or needed a retake is replaced by a new scan and closed (`retake_of_scan_id` is kept).

My Scans tabs: Needs action = `ready_to_review`, `failed`, `retake_required`; In progress = `queued_on_phone`, `uploading`, `extracting`; **Submitted** (was Approved) = `submitted`.

### 2.4 Admin edit (rule, not a new column)

An admin edit inserts a new `revision` (`origin = 'admin_edit'`, `submitted_by` = the admin) and writes an `audit_log` row (`review` category) in the same transaction. Revisions stay insert-only, so every earlier value stays visible.

### 2.5 Scan timeline (index only)

The timeline is built from rows that already exist: the scan's `extraction_attempt`, `revision` rows (submitted, admin edits) and its `audit_log` rows (`object_type = 'scan'`, `object_id` = the scan). One index makes the audit lookup fast:
`CREATE INDEX ix_audit_log_object ON audit_log (object_type, object_id, occurred_at)`. No new column.

### 2.6 Table count

32 → **28** tables (minus `review_decision`, `review_batch`, `review_assignment`, `escalation`).

### 2.7 Already in the database, missing from the V3.1 document

Approved earlier and migrated, but the V3.1 document (8 Dec 2026) still shows the old shape. It is corrected in the same update:

| Migration | Change |
|---|---|
| 0007 | `field_definition.description` added (≤ 500 characters, sent to the AI) |
| 0008 | `field_definition.format_rule` and `is_critical` dropped |
| 0009 | `app_user.phone_number` and `phone_verified_at` dropped (sign-in by email only) |
| 0010 | `scan.equipment_type_id`, `scan.contract_id` and `extraction_attempt.contract_id` may be null until the AI picks the type; only a draft, discarded or closed scan may have no type. After this change: only a scan not yet submitted (empty), discarded or closed |

## 3. Order of work (no broken build at any step)

Inventory is built first (decided 15 Dec 2026): it needs only the new column and touches no approval code.

| Step | What | Database |
|---|---|---|
| 1 | Add the primary key (2.1), contract S3 + generated types, BU Admin field setting, mobile key rule, online lookup, Inventory page (contracts 3.29–3.31): **done** | Migration 0011 (add only): done |
| 2 | Stop using approval and delegation: API routes, worker jobs (24 h escalation, batch alerts), web screens (Review queue, Delegations, Escalated scans), mobile review batch; Submit sets `submitted`; admin edit and scan timeline added: **done** | Migration 0012, done: new `submitted` and `admin_edit` values allowed and existing rows moved (2.3), audit index (2.5) |
| 3 | Drop the four tables, two columns and old values once no code reads them (2.2, 2.3): **done** | Migration 0013: done |
| 4 | `docs/api-contracts.md`, STATE.md decisions: **done**. The V3.1 data model document and the PRD wording: **still to do** | none |

Inventory counts scans whose review status is `submitted`.

## 4. Data that is lost

Step 3 deletes every approve/reject decision, override, delegated batch and escalation. Today these exist only on local test stacks (synthetic data). Export them first if anyone needs them:

```sql
COPY (SELECT * FROM review_decision) TO STDOUT WITH CSV HEADER;
COPY (SELECT * FROM escalation)      TO STDOUT WITH CSV HEADER;
```

## 5. Rules and grades touched

- CONSTITUTION §2 rule 3 (frozen model): this request.
- §2 rule 4 (immutable evidence): `revision` and `audit_log` stay insert-only; the approval record (`review_decision`) is removed with the step it recorded.
- BC-08 (A1) is retired; dropping its trigger needs the architect's review.
- RLS policies and grants on the four dropped tables go with them (`DROP TABLE` removes policies). The grants file `08_roles_grants.sql` and `09_rls.sql` are A0: the baseline files are not edited; the migration only drops tables. Architect co-signs.

## 6. Open points for the approvers

1. Existing `rejected` scans become not submitted (empty), so the technician sends them again (proposed). Confirm.
2. Keep the four tables empty and unused instead of dropping them (no data loss, less work now, a later cleanup)?
3. PRD and BRD stories for review, delegation and escalation (FR-5) need marking as removed by the product owner.
