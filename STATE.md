# STATE.md — Pixorex V1

> Operator updates this after every task, in the same PR. The agent reads it at session start. Keep the task table's column order: `start-session.sh` reads Status from the 5th column.

## Current wave
- **Sprint:** S2 (Wks 3–4) · ends **Tue Oct 20, 2026** · 4 working days left after Oct 14
- **Wave goal:** a signed-in user lands in their own unit, sees only what their role allows, and the isolation is proven by tests.
- **Environment:** local Compose stack, synthetic data only (stated up front in the demo).

### Demo script (replaces the Sprint Deliverables S2 wording)
The Sprint Deliverables plan says "BU Admin via SSO" and "Reviewer role". PRD V3 removed both: admins sign in by email code, and there is no Reviewer role. Update the plan to:
1. EA signs in with an email code → sees units; creates unit "Plant 04" and invites its BU Admin.
2. BU Admin accepts the invite, signs in with an email code → sees only Plant 04; invites a technician.
3. Technician accepts on the phone with their name, signs in with an **email** code → lands on Home with the unit, can switch units (D-12: no phone numbers).
4. Role-gating: same seeded data shown as EA vs BU Admin vs technician.
5. Proof: run the isolation test suite live; 5 wrong codes → 30-minute lock + audit row.

Lanes: **FSD-A** Foundation · **FSD-B** API & Security · **Divya** web · **Flutter** mobile · **DevOps** stack + CI. D = demo-critical; S = may slip to S3.

**Plan change (16 Oct):** Vishnu owns the web end to end (dashboard and the API behind it), Iswarya owns Keycloak, Amrutha owns mobile. Task rows below still show the old lanes until reassigned.

## Task board

| Task ID | Title | Grade | Operator | Status | PR | Notes |
|---|---|---|---|---|---|---|
| PX-10-T01 | Compose stack: postgres16, keycloak, minio, vault dev, mailpit, api, worker | A1 | DevOps | todo | | D · day 1 · blocks all |
| PX-10-T02 | API skeleton: layering, problem+json, JSON logs, config, /health, /ready | A1 | FSD-B | todo | | D · **G2 baseline** · needs T01 |
| PX-10-T03 | Vault secret loading at startup + dev seed script | A0 | DevOps + architect | todo | | D · needs T01 |
| PX-10-T04 | CI: path-filtered workflows, tests on Compose, 80% changed-line coverage | A1 | DevOps | todo | | D |
| PX-10-T05 | CI: gitleaks, Semgrep/Bandit, dependency + container scan | A1 | DevOps | todo | | D |
| PX-10-T06 | CI: Spectral contract lint, PR size, task-ID title; branch protection; CODEOWNERS | A1 | DevOps | todo | | D |
| PX-10-T07 | AI review job | A1 | DevOps | todo | | S |
| PX-04-T01 | Migration: Domain 1 tables + location_hierarchy_version, tenant FKs, unique rules | A1 | FSD-A | todo | | D · **G2 baseline** · needs T02 |
| PX-04-T02 | DB roles, grants, RLS policies Domain 1 | A0 | FSD-A + architect | todo | | D · needs PX-04-T01 |
| PX-04-T03 | Isolation test harness (2 tenants × 2 units) + Domain 1 isolation tests | A0 (tests by agent) | FSD-A | todo | | D · demo proof |
| PX-07-T01 | Migration: audit_log (monthly partitions, insert-only grants) + outbox_event | A1 | FSD-A | todo | | D |
| PX-07-T02 | Audit writer + outbox enqueue (same transaction) | A1 | FSD-A | todo | | D |
| PX-07-T03 | Outbox worker + SMTP adapter (Mailpit) | A2 | FSD-A | todo | | D · invite emails |
| PX-01-T01 | Keycloak realm as code: clients, PKCE, no passwords, claim mappers, brute-force 5/30 | A0 | FSD-B + architect | todo | | D · **G2 baseline** |
| PX-01-T02 | OTP authenticator: email code | A0 | FSD-B | todo | | D · largest risk with T03 |
| PX-01-T03 | OTP authenticator: SMS code + request throttling | A0 | FSD-B | cancelled | | D-12: email codes only; the SMS path was removed from the SPI on 19 Nov 2026 |
| PX-01-T04 | Keycloak event listener → internal audit endpoint | A0 | FSD-B | todo | | D · lockout audit |
| PX-01-T05 | Request-context middleware: JWT, app_user, session, revocation ≤60 s, SET LOCAL | A0 | FSD-B + architect | todo | | D · needs PX-04-T02 |
| PX-04-T04 | Authorization helper require_role + role-boundary test generator from x-roles | A0 | FSD-B | todo | | D |
| PX-04-T05 | Tenant bootstrap CLI | A1 | FSD-A | todo | | D · needs P-1 decision |
| PX-04-T06 | Synthetic seed script | A2 | FSD-A | todo | | D |
| PX-01-T06 | GET /me, PUT /me/active-unit, POST /me/sign-out (1.1–1.3) | A1 | FSD-B | todo | | D · needs O-11 |
| PX-04-T07 | GET/POST /business-units, GET /business-units/{buId} (1.12–1.14) | A2 | FSD-A | todo | | D |
| PX-01-T07 | POST/GET /invites, resend, cancel (1.8–1.11) | A1 | FSD-B | todo | | D |
| PX-01-T08 | Invite preview + accept, Keycloak user creation (1.6–1.7) | A1 | FSD-B | todo | | D · unblocked: D-08, D-09 |
| PX-04-T08 | BU Admin list/assign/remove (1.15–1.17) | A1 | FSD-A | todo | | S |
| PX-04-T09 | Technician list/remove + lock state from Keycloak (1.18–1.19) | A1 | FSD-A | todo | | S · needs O-13 |
| PX-01-T09 | Phone change (1.4–1.5) | A0 | FSD-B | cancelled | | D-12: no phone numbers; contracts 1.4–1.5 removed |
| PX-01-T10 | Keycloak login theme matching MOB-01 / admin sign-in screens | A2 | Divya | todo | | D |
| PX-01-T11 | Web: Vite + TS scaffold, typed client + mock server from OpenAPI | A2 | Divya | in_review | | D · day 1 · TS pinned 5.9 (openapi-typescript needs TS 5); Prism run via npx (its deps fail npm audit) |
| PX-01-T12 | Web: OIDC PKCE sign-in, token refresh, sign-out | A0 | Divya + architect | in_review | | D · D-11; tested against a certified OIDC server, re-test on the Keycloak realm (PX-01-T01) |
| PX-01-T13 | Web: role-gated shell (EA vs BU Admin nav), unit switcher | A2 | Divya | in_review | | D · runs on the mock API until sign-in (PX-01-T12) |
| PX-04-T10 | Web: EA-01 units overview + create unit + invite BU Admin | A2 | Divya | in_review | | D · unit cards show facility instead of technician count (not in contract 1.12) |
| PX-04-T11 | Web: BU-01 staff and invites | A2 | Divya | in_review | | D · lock badge shows only if the API sends sign_in_locked_until (O-13) |
| PX-01-T14 | Mobile: Flutter scaffold, secure storage, X-Device-Id, API client | A2 | Flutter | todo | | D · day 1 |
| PX-01-T15 | Mobile: sign-in via system browser + PKCE (MOB-01), invite deep link | A0 | Flutter + architect | todo | | D |
| PX-01-T16 | Mobile: Home + unit switch (MOB-02) on /me and /me/active-unit | A2 | Flutter | todo | | D |
| PX-10-T08 | Demo runbook + phone-to-laptop network check | A3 | DevOps | todo | | D · do by Fri |

**Next tasks to start (Thu Oct 15 morning):** PX-10-T01 (DevOps), PX-01-T01 (FSD-B), PX-01-T11 (Divya), PX-01-T14 (Flutter). FSD-A starts PX-04-T01 as soon as PX-10-T02 merges; until then, write the isolation harness design.

## Gate status

| Gate | Scope | Status | Signed by | Date |
|---|---|---|---|---|
| G1 | SPEC-PX-01, 04, 07 (S2 part), 10 | pending | | |
| G2 | API skeleton (PX-10-T02) | pending | | |
| G2 | First migration + RLS (PX-04-T01/T02) | pending | | |
| G2 | Keycloak realm (PX-01-T01) | pending | | |
| G4 | Sprint 2 acceptance | pending | | |

## Decisions needed today (block S2 tasks)

| Ref | Question | Proposed | Owner | Decision |
|---|---|---|---|---|
| P-1 | Tenant + first EA creation | Operator CLI (ARCHITECTURE §4.6) | Owner + TA | |
| O-11 | Active unit: session vs token | `user_session.active_bu_id` + `X-Device-Id` | Manager / TA | |
| O-12 | Activation and phone-change codes | Keycloak required actions, same authenticator and lock counter; API learns via event listener | Manager / TA | **D-08** (16 Oct): as proposed |
| O-13 | Lock state in BU-01 | Keycloak attack-detection admin API | Manager / TA | Built 2026-11-02 as proposed in docs/keycloak.md 5.3 (Vishnu); **needs Manager / TA confirmation** |
| O-23 | Multi-unit activation, primary unit | Accept all pending invites for the email; primary = oldest invite's unit | You + Divya | **D-09** (16 Oct): as proposed, same role only |
| P-10 | bu_admin_user_id vs user_unit_role | Role row authoritative; checked by constraint trigger | TA | |
| P-3 | SMS provider | Existing account — confirm DLT sender + OTP template approved | You | Closed by D-12 (19 Nov 2026): no SMS |
| — | Email provider | SMTP adapter now (Mailpit); choose SES or SendGrid before a shared environment | TA | |
| — | Sprint Deliverables S2 demo text | Replace "SSO" and "Reviewer role" per the demo script above | You + Suchith | |

## Recently merged (last 5)
- none yet (contracts v0.3.0 added to `contracts/`, pending PR; Spectral: 0 errors)

## Decisions made this wave
- 2026-10-14 — Monorepo; Keycloak-direct sign-in; email + SMS OTP; trunk-based, 80% floor; React + TS; Sonnet build / Opus review; local-only environments; demo on synthetic data stated up front.
- 2026-10-14 — PRD V3 baseline adopted: 3 roles, no Client Portal, no SAML, frozen 31-table model, two approvals per PR (constitution v1.2).
- 2026-10-16 — Python pinned to 3.12 instead of 3.11 (approved by the lead); CONSTITUTION v1.4.
- 2026-10-16 — D-08, D-09, D-11 (O-12, O-23, web session); reasoning in `docs/proposals/decisions-o12-o23.md`. O-7 (scan limit) stays open: not on the screens.
- 2026-11-02 — O-13 (Vishnu, to confirm with Manager / TA): the technicians list reads each lock from Keycloak's attack-detection API, cached 30 s; locked until = last failure + 30 min.
- 2026-11-02 — Keycloak event reconciliation (docs/keycloak.md 8.4) built in the worker, every 5 min, events since yesterday. Needs `view-events` on `pixorex-api-admin` (Iswarya) and architect review of `keycloak_admin.events` (A0).
- 2026-11-02 — Phone-change event format proposed in `docs/proposals/phone-change-event.md`; to agree with Iswarya before building.
- 2026-11-02 — AI calls go straight to OpenAI, not through Portkey (confirmed to Vishnu). `ai_proxy.py` stays the only path; settings `PIXOREX_OPENAI_API_KEY`, `PIXOREX_OPENAI_MODEL` (default `gpt-5.6-terra`, reasoning effort low, photos at "high" detail; test `gpt-5.6-luna` on real nameplates before switching). P-14 (US / zero retention) still open.
- 2026-11-05 — Scan IDs (`scan.record_no`) are 10 digits: a 9-digit counter per tenant from 100000001 plus a Luhn check digit; apps show them grouped (`100 000 004 0`). Asked for by the lead on 5 Nov (per Amrutha's commit 7f8c3ee). Migration 0004 renumbers existing `REC-n` once and adds a check constraint; no new column. Lead to confirm.
- 2026-11-12 — BU Home "approved this week" card links to a new Review queue tab "Approved this week" (Vishnu). Contract 3.3 gets `filter=approved_this_week`, the same rule as `counts.approved_this_week`. The canvas (BU 03) shows the cards without links and only a CSV export of approved scans (BU 12); this tab goes beyond the canvas.
- 2026-11-13 — Location setup becomes a guided flow (go-ahead reported by Vishnu; approver to be added). Plan, decisions D1–D7 and tasks: `docs/proposals/location-setup-flow-plan.md`; mock-ups: https://claude.ai/artifact/Aksmr3FLPxsY6DUQPzgpzv. Web only: existing contracts 2.1–2.9 are reused as they are (no API, contract, data-model or mobile change). Off levels are kept (PRD FR-2.1). An empty branch stays a warning, not a block. The screens differ from canvas EA 12 and EA 19.
- 2026-11-16 — O-21 (Amrutha): a rejection needs a category; when the category is "other" a note is required too (400 otherwise). Same rule on web, phone and API, for 3.5 decide and 3.7 override. O-9 (reviewer edits values) stays open.
- 2026-11-16 — Technician delegated review follows the prototype (T 14, T 74–77). Contracts 3.11 and 3.15 get additive fields (type, captured by, place, flags, thumbnail per scan; the technician's own decision and the admin's override; open / overridden counts). 3.15 also lists a completed batch while the technician has an override they have not seen, so T 77 stays reachable; "Got it" marks the `decision_overridden` notification read (3.21). Removed scans stay in the batch, greyed at the bottom of Done. No new tables or columns; one migration adds two `review_decision` indexes.
- 2026-11-16 — Geet's feedback (meeting notes, reported by Vishnu), web only, no API, contract or data-model change: (1) the scan page shows the location one place per line, indented, under the photo; (2) the location tree has no Status column: a place to fix is tinted and says why under its name; (3) the guided setup is one screen, not two (each part is kind + name); (4) kinds are picked from a standard menu of five, the levels named in PRD FR-2.1 (Facility, Building, Shop, Bin, Sub-bin), in the guide and in Edit kinds. A name saved earlier that isn't on the list stays selectable. Differs further from canvas EA 12 and EA 19.
- 2026-11-16 — Location setup is one screen (mock-up https://claude.ai/artifact/1LNGFPZHwk5SJiG9knb8Uf, seen by Geet: "Looks good"; reported by Vishnu). It replaces items (3) and (4) of the entry above: no setup guide and no kinds page. Places are added and renamed in the tree row ("+ Add inside": a kind and one or several names, a range like 01-20, at most 50); move and delete still ask first. Kinds are not typed: a standard kind (PRD FR-2.1) is saved the first time a place of it is added and removed when its last place is deleted; the EA marks a kind "can be skipped" by clicking it on the "Technicians will pick" line (required / optional stays the EA's choice, FR-2.1). "Off" is no longer offered; a level already off is kept and sent back unchanged. A unit whose kinds were typed earlier keeps them and is not offered new ones. The phone preview panel is removed. Review & publish is unchanged, and is also blocked while no place can be scanned at (the API allows that publish; the phone could not finish a pick). Web only: contracts 2.1–2.8 as they are, no API, data-model or mobile change. Differs from canvas EA 12 and EA 19.
- 2026-11-27 — Auto schema selection (Pixorex standup 26 Nov 2026; built by Amrutha on branch `Auto-Schema-Selection-GPT`). The technician no longer picks an equipment type. The phone reads every photo of the label with ML Kit and creates the scan **without a type** (2.21 `equipment_type_id` optional), then sends the text with `upload-complete` (2.23 `ocr_texts`). **One** AI call in the extraction worker gets only that text (no photos) with the unit's published types and their fields: a type matched with confidence 0.75 or more is used, otherwise the type the AI designs from the text is created and published, even for a single scan; the same answer fills the fields with a confidence each. The scan and the attempt then take that type's contract. Photos are still uploaded as review evidence. **Product rule change: technicians' scans now create and publish equipment types** (until now only a BU Admin could; contracts 2.11 and 2.19 stay BU Admin only). The new type is `created_via ai_assist`, its fields `ai_suggested`, and the audit names the technician. **Data model change request (agreed by Amrutha, 27 Nov 2026): migration 0010** makes `scan.equipment_type_id`, `scan.contract_id` and `extraction_attempt.contract_id` nullable "for now"; checks keep the type and contract set together and refuse a scan out of draft without a type. No new table or column; the label text rides in the `extraction.run` outbox payload. Open: the new prompt and the 0.75 threshold need human review (A1, CONSTITUTION BC-03); keeping label text in the outbox touches P-14; a BU Admin cannot yet rename, merge or retire a type made from a scan (editing a published type is out of V1). **Needs Manager / TA confirmation.**
- 2026-12-14 — Inventory key and no approval step (team meeting Dec 2026, raised by Amrutha): `docs/proposals/change-request-inventory-and-no-approval-dec-2026.md`. One field per type can be what Inventory counts scans by; it must be filled before Submit. Approve, reject, override, delegation and escalation are removed; admins edit a submitted scan directly. **Built at Amrutha's instruction; owner and TA sign-off still outstanding**, including the architect's review of dropping the `block_self_decision` trigger. Closes O-9, O-18, O-21 and replaces D-05.
- 2026-12-15 — Paint labels only (Amrutha): every scan takes the unit's most recently published type and the one tested prompt reads the phone's ML Kit text. No type picker, no auto schema selection, no re-extract (2.26). Replaces the 2026-11-27 entry.
- 2026-12-17 — Inventory built (contracts 3.29–3.31, S4 v0.5.0): web page for BU Admin and Enterprise Admin, and values already used offered on the phone and in the admins' edit form. No data-model change. Counted one type at a time, by every submitted scan; filters: type, location, capture days, search; no CSV export. Values match ignoring case and spaces (a hyphen counts), and number fields ignore trailing zeros.
- 2026-12-17 — Migrations 0012 and 0013: `review_status` empty until submitted, then submitted, closed or discarded; `review_decision`, `review_batch`, `review_assignment` and `escalation` dropped (28 tables). Contracts S4 v0.4.0.
- 2026-10-15 — Dashboard decisions D-01 to D-07, delegated by the lead to the dashboard team ("implement the best way possible"); detail and reasoning in `docs/proposals/web-dashboard-stack.md`:

| ID | Topic | Decision | Follow-up |
|---|---|---|---|
| D-01 | Web stack | Vite + React + strict TS, Tailwind, React Router, TanStack Query, openapi-typescript + openapi-fetch, Prism mock, oidc-client-ts, React Hook Form + Zod, Vitest + RTL, Playwright, ESLint + Prettier, npm | Web section in ARCHITECTURE.md |
| D-02 | Admin sign-in (Release Plan SAML vs PRD) | Email code in V1; SSO per tenant later via Keycloak identity brokering | none |
| D-03 | Runtime versions | PostgreSQL 18 (app database) and Node 24 LTS (constitution v1.3); approved by the lead Oct 15. Keycloak and its own database unchanged | CI workflows use the same versions |
| D-04 | Who invites whom (PRD item 5) | EA invites BU Admins and technicians into any unit; BU Admin invites technicians into units they run | Update contract 1.8 `x-roles`, SPEC-PX-01 REQ-01.10 |
| D-05 | Who overrides a decision (PRD item 6) | BU Admin in units they run; EA in any unit | Update contract 3.7 `x-roles` (S4) |
| D-06 | Audit log access | EA all units; BU Admin read + export for units they run (PRD wins for behaviour) | Update contracts 3.22, 4.1, SPEC-PX-07 REQ-07.01; unit-scoped RLS on `audit_log`; BU Audit log screen (S4) |
| D-07 | Screen IDs | PRD ↔ prototype mapping in `docs/design/README.md`; tasks cite both | none |
| D-08 | O-12: who sends and checks codes | Keycloak only (sign-in, activation, phone change); one brute-force counter, 5 wrong = 30 min temporary lock; API never stores codes; 1.4–1.5 deprecated in favour of a Keycloak application-initiated action | PX-01-T02/T03 prove wrong codes hit the counter; PX-01-T04 applies phone-change side effects |
| D-09 | O-23: multi-unit activation | Accepting one invite accepts every pending invite for that email and role in the tenant; primary unit = oldest invite's unit | PX-01-T08 |
| D-11 | Web session | OIDC code + PKCE via oidc-client-ts, tokens in sessionStorage, refresh tokens (no iframe), sign-out calls 1.3 then Keycloak; invite token in the URL fragment | Realm client `pixorex-web` in PX-01-T01 |
| D-12 | Phone numbers and SMS codes (change request from the lead, 19 Nov 2026) | Removed. Everyone, technicians included, signs in with a one-time code sent to their email; activation asks for the name only. `app_user.phone_number` and `phone_verified_at` dropped (migration 0009); contracts 1.4–1.5 removed, `phone_number` gone from 1.1 `Me` and 1.7 accept; Keycloak SPI email-only (identifier, lock check, code; no channel step); `phone_verified` claim and phone profile attributes removed from the realm. Supersedes the SMS parts of D-08, FR-1.5, FR-1.8 and CONSTITUTION v1.1 ("email + SMS OTP") | CONSTITUTION amendment to record; PRD FR-1.5/1.8, J02, MOB-01, AT-03 to reword. Existing technicians were removed for a fresh start |

## Open questions (not blocking S2)
- P-4 admin MFA · P-13 WAL-based RPO · P-14 OpenAI US/ZDR evidence · environment procurement (needed by S3–S4).

## Known issues / risks
- ~~**SMS by Oct 20**~~ no longer applies: sign-in is by email only (D-12).
- **Four working days** (Oct 15, 16, 19, 20) for 37 tasks across 5 people. S-tagged tasks move to S3 first if Friday's check is behind.
- Architect review time on Thu Oct 15 for the three G2 baselines.

## Carry-over from previous wave
- none (S1 was design)

## Notes for the next session
- Specs reference contract numbers (e.g. 1.8); the OpenAPI operation description starts with "Contract ref 1.8".
- Do not build anything marked BLOCKED or OPEN.
