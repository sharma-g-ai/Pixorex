# SeaStock database

PostgreSQL schema for SeaStock Data Models V2 (30 Oct 2026): 16 tables in 6 domains, in plain SQL.
SeaStock is its own application, so this database shares nothing with any other product.

## Files

| File | Holds |
| --- | --- |
| `migrations/0001_foundation.sql` | Roles and the shared checks every other file reuses |
| `migrations/0002` to `0007` | One file per V2 domain, with its tables, indexes and triggers |
| `migrations/0008_functions.sql` | The actions V2 names, plus the portal actions in `contracts/` |
| `migrations/0009_permissions.sql` | What `seastock_api` and `seastock_tablet` may do, and row-level security |
| `apply.sql` | Builds everything in one transaction |
| `tests/rules.sql` | Checks V2's rules against an empty database |

## Set up locally

Needs PostgreSQL 16 or later. SeaStock uses the local server on port 5432. Port 5433 is another
product's database, so leave it alone. Run this once in PowerShell, from this folder:

```
& "C:\Program Files\PostgreSQL\18\bin\psql.exe" -U postgres -h 127.0.0.1 -p 5432 -d postgres -f setup_local.sql
```

It asks for the superuser password and a new password for `seastock_owner`, then creates the
`seastock` database. Keep both passwords out of the repository.

## Test

`tests/rules.sql` leaves test rows and tables behind, so run it on a throwaway database as a
superuser, never on `seastock`. It prints passed, failed and total, then any failures:

```
psql -d seastock_test -f apply.sql
psql -d seastock_test -q -t -f tests/rules.sql
```

## Rules to keep

- Sign-in lives in the identity provider. `vessel.auth_subject` and `app_user.external_subject`
  hold its ID, and no password is stored here.
- Only hashes of enrolment codes, invite tokens and tablet credentials are stored. The API makes
  the code, shows it once and passes the hash.
- Reuse the shared helpers: `reject_change()` for anything insert-only or final, `write_audit()`
  for audit rows, `require_user()`, `require_ppg_admin()` and `require_vessel_access()` for who may
  act, `enrolment_state()` for whether a code can enrol.
- `is_valid_imo()` is the same rule as `isValidImo` in `web/src/data/queries.ts`. Change both together.
- A tablet request runs as `SET LOCAL ROLE seastock_tablet` with `SET LOCAL seastock.device_id`.

## Waiting on a decision

Built the way V2 and the contracts say today. Each is a small change if the answer differs.

| Point | Today |
| --- | --- |
| Article number format (SD-8) | Exactly 6 digits |
| Import columns (SD-8) | `customer_code`, `name`, `imo_number`; final once the PPG Excel files arrive |
| Who adjusts stock from the portal (SD-2) | PPG Admin or the vessel's Customer Admin |
| Who closes held events (SD-3) | PPG Admin |
| A wrong IMO on a delivery note (SD-19) | Accepted and flagged |
| Enrolment code validity | 72 hours |
| Invite expiry (SD-14) | Required, and the API sets the period |
| PPG Admin scope (SD-9) | All customers |

The audit log keeps every month it has a partition for. V2 states no retention period.

## Not here yet

The sync upload itself is API work: it decides, event by event, what to insert and what to hold as
`duplicate_dn_number`, `baseline_closed` and so on. The tables and triggers it writes to are here.
