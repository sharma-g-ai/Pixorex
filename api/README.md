# SeaStock API

FastAPI service for `contracts/*.yaml` (Data Models v5, 54 operations in 6 domains), over the
database in `database/`. SeaStock is its own application: this service depends on nothing outside
this repository.

## Layout

| File | Holds |
| --- | --- |
| `seastock_api/config.py` | Every setting, read from the environment |
| `seastock_api/core.py` | Connection, errors, scope, paging, CSV, and the JSON fragments every router reuses |
| `seastock_api/auth.py` | Who is calling: a portal user (Keycloak token), a tablet (signed call), or the intake (key) |
| `seastock_api/errors.py` | Turns every failure into `application/problem+json`; maps each database rule to its problem type |
| `seastock_api/schemas.py` | Request bodies, one per contract request schema |
| `seastock_api/routers/` | One file per contract domain file |
| `seastock_api/services/` | Outside services and security helpers, each behind a `provide_*()` dependency |

| Service module | Does |
| --- | --- |
| `identity.py` | Checks Keycloak access tokens (realm keys, issuer, audience, expiry); sets passwords through the Keycloak admin API |
| `signatures.py` | Verifies tablet signatures (ECDSA P-256, SHA-256, DER base64) |
| `codes.py` | 6-digit enrolment codes, invite tokens, their HMAC-SHA256 hashes, and the enrolment attempt limit |
| `storage.py` | Delivery note files in S3-compatible storage, and short-lived download links |
| `extraction.py` | Calls the extraction service that reads a delivery note, and checks its answer |
| `mailer.py` | Invite and flagged-note e-mails over SMTP with STARTTLS |
| `uploads.py` | File size limit, reading `.xlsx` and `.csv` imports, and running an all-or-nothing import |

## Run

Needs Python 3.12 or later. Run from this folder:

```
python -m venv .venv
.venv\Scripts\python -m pip install -e .[test]
.venv\Scripts\python -m pytest
```

The tests build their own throwaway Postgres on port 55433 and remove it afterwards, so they never
touch a real server. The outside services are replaced by fakes in `tests/conftest.py`; tablet
calls are really signed with P-256 keys.

To serve it, set the settings below outside the repository, then:

```
.venv\Scripts\python -m uvicorn seastock_api.main:app --port 8010
```

## Settings

All are environment variables. Only the database is needed to start. An endpoint that needs a
missing service answers `503 /problems/<service>-not-configured` and records nothing.

| Variable | For |
| --- | --- |
| `SEASTOCK_DATABASE_URL` | A login that acts as `seastock_api` |
| `SEASTOCK_CODE_SECRET` | The HMAC key for enrolment codes and invite tokens. Changing it voids every open code and invite |
| `SEASTOCK_KEYCLOAK_URL`, `SEASTOCK_KEYCLOAK_REALM`, `SEASTOCK_KEYCLOAK_AUDIENCE` | Checking portal tokens. Tokens must carry `email` and `email_verified: true` |
| `SEASTOCK_KEYCLOAK_ADMIN_CLIENT_ID`, `SEASTOCK_KEYCLOAK_ADMIN_CLIENT_SECRET` | A service account allowed to manage users, for accepting invites and vessel password resets |
| `SEASTOCK_STORAGE_BUCKET`, `SEASTOCK_STORAGE_ENDPOINT`, `SEASTOCK_STORAGE_REGION` | Delivery note files. Credentials come from the host's standard AWS settings |
| `SEASTOCK_LINK_SECONDS` | How long a document link lasts (default 300) |
| `SEASTOCK_EXTRACTION_URL` | The extraction service (interface in `services/extraction.py`) |
| `SEASTOCK_INTAKE_KEY` | The ERP side's key for `POST /delivery-notes/intake` |
| `SEASTOCK_SMTP_HOST`, `SEASTOCK_SMTP_PORT`, `SEASTOCK_SMTP_USER`, `SEASTOCK_SMTP_PASSWORD`, `SEASTOCK_MAIL_FROM`, `SEASTOCK_PORTAL_URL` | Invite e-mails, which link to `<portal>/set-password#token=...` |
| `SEASTOCK_SUPPORTED_MODELS` | Comma-separated tablet models on the supported list; others enrol with a warning |
| `SEASTOCK_MAX_UPLOAD_MB` | Largest uploaded file (default 25) |

## Rules to keep

- Scope comes from the caller, never the request: another customer in a filter is 403, another
  customer's row is 404 (`core.scope()`, `core.vessel_in_scope()`).
- Every write goes through the database's own actions (`database/migrations/0008_functions.sql`)
  where one exists, and every admin action writes an audit row (`core.audit()`).
- A tablet request runs as `seastock_tablet` for its device, so row-level security keeps it to its
  vessel. It switches to `seastock_api` only to call `record_checkin()` and to read.
- Each sync event is handled in its own savepoint; anything that cannot be applied is held in
  `quarantined_event`, never rejected.
- An outside service is called last in a request, so a refusal there rolls everything back.
- Add a delivery note file type in `ACCEPTED` (`routers/delivery_notes.py`); add an intake channel
  as an adapter that calls the same intake with its own `source`.

## Open points (need an owner's decision)

| Point | Today |
| --- | --- |
| Idempotency for creates | v5 has no idempotency table. A portal adjustment replays and detects a changed body; other creates rely on their unique rules (a retry gets 409), and a retried enrolment code replaces the earlier one |
| Attempt limit across instances | Counted in memory per API instance; needs a shared store (for example Redis) before running more than one |
| Vessel sign-in name in Keycloak | Not in v5; created on the first password reset as `vessel-<imo>` and kept in `vessel.auth_subject` |
| Vessel `last_sign_in_at` | The vessel signs in on the tablet, and tablet calls carry no sign-in token, so the API never sets it |
| Extraction service interface | Defined in `services/extraction.py`; to confirm with its owner |
