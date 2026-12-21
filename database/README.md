# SeaStock database

PostgreSQL schema for SeaStock Data Models v5 (10 Nov 2026, changes 1 to 7): 16 tables in 6
domains, in plain SQL. SeaStock is its own application, so this database shares nothing with any
other product. The API contracts it serves are in `contracts/`.

## Files

| File | Holds |
| --- | --- |
| `migrations/0001_foundation.sql` | Roles and the shared helpers every other file reuses, including `clean_imo()` |
| `migrations/0002` to `0007` | One file per v5 domain, with its tables, indexes and triggers |
| `migrations/0008_functions.sql` | The actions v5 names, plus the portal and intake actions in `contracts/` |
| `migrations/0009_permissions.sql` | What `seastock_api` and `seastock_tablet` may do, and row-level security |
| `migrations/0010_api_support.sql` | Portal adjustment idempotency, the daily enrolment-code cleanup, and the API keeping `device.app_version` current |
| `apply.sql` | Builds everything in one transaction |
| `tests/rules.sql` | Checks v5's rules against an empty database (186 checks) |

## Set up locally

Needs PostgreSQL 16 or later. SeaStock uses the local server on port 5432. Port 5433 is another
product's database, so leave it alone. Run this once in PowerShell, from this folder:

```
& "C:\Program Files\PostgreSQL\18\bin\psql.exe" -U postgres -h 127.0.0.1 -p 5432 -d postgres -f setup_local.sql
```

It asks for the superuser password and a new password for `seastock_owner`, then creates the
`seastock` database. Keep both passwords out of the repository.

A `seastock` database built from the earlier V2 migrations must be dropped and created again,
because 0001 to 0010 were rewritten for v5 (drop the `seastock` database and the
`seastock_owner`, `seastock_api` and `seastock_tablet` roles, then run the setup above).

## Test

`tests/rules.sql` leaves test rows and tables behind, so run it on a throwaway database as a
superuser, never on `seastock`. It prints passed, failed and total, then any failures:

```
psql -d seastock_test -f apply.sql
psql -d seastock_test -q -t -f tests/rules.sql
```

## Rules to keep

- Sign-in lives in SeaStock's Keycloak. The API matches a portal user to `app_user` by e-mail
  (unique, lower case); `vessel.auth_subject` holds the vessel's sign-in account. No password is
  stored here.
- A tablet's key pair is its only credential: `device.public_key` verifies its signed calls. Only
  keyed hashes of enrolment codes and invite tokens are stored.
- `clean_imo()` is the one IMO rule: the vessel check, the delivery note intake and the API all use
  it. No check-digit rule (v5).
- Reuse the shared helpers: `reject_change()` for anything insert-only or final, `write_audit()`
  for audit rows (it fills the customer from the vessel), `require_user()`, `require_ppg_admin()`
  and `require_vessel_access()` for who may act, `enrolment_state()` for whether a code can enrol.
- Delivery notes, check-ins and the ledger are written only through `receive_delivery_note()`,
  `assign_delivery_note()`, `record_checkin()` and the ledger triggers. `record_checkin()` returns
  the outcome; the API holds a quarantined check-in in `quarantined_event` with the code given.
- A tablet request runs as `SET LOCAL ROLE seastock_tablet` with `SET LOCAL seastock.device_id`.

## Decided points built in

| Point | Built |
| --- | --- |
| Article number | 5 to 8 digits; never deleted, number never changes; retire and back |
| Article import | All-or-nothing; gallons converted (3.785411784 L); misc = starts 600 or no volume; existing articles left as they are |
| Vessel import | PPG Admin only; all-or-nothing; keyed on the clean IMO; existing vessels left as they are |
| Held events | Seven codes; `invalid_payload` is the catch-all |
| Baseline | After the first baseline posts, a baseline from another batch is refused (`baseline_closed`) |
| Assigning notes | PPG Admin only, active vessels only, until checked in |
| Re-sent check-in | Same device = duplicate; another device = `checkin_exists` |
| Enrolment codes | 72 hours; unique keyed hash across the table; unused expired or cancelled codes deleted by `cleanup_enrolment_codes()` |

## Scheduled jobs (run by the owner)

- `select ensure_audit_log_partitions();` monthly. The migration creates the current month plus 17.
- `select cleanup_enrolment_codes();` daily.

## Not here

Customers and the first users are seeded by a migration from PPG's lists (v5); no PPG customer list
is in hand yet, so no seed file is included. The audit log keeps every month it has a partition
for; v5 states no retention period.
