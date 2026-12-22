# **Pixorex V1 — API Contracts (Slices \= Sprints 2–5)**

Oct 13, 2026 · @vishnu

## **How to read this doc**

This doc lists every API endpoint Pixorex V1 needs, grouped into 4 slices that follow Release Plan v2 Sprints 2 to 5\. Sprint 1 (setup) and Sprint 6 (E2E gate) add no endpoints.

| Slice | Sprint | Ends | Theme |
| :---- | :---- | :---- | :---- |
| 1 | Sprint 2 | 20 Oct 2026 | Auth \+ RBAC: who you are, your units, invites, users |
| 2 | Sprint 3 | 3 Nov 2026 | AI layer \+ schema: locations, equipment types, scan upload, extraction |
| 3 | Sprint 4 | 17 Nov 2026 | Workflow: My Scans, self-review and submit, admins' scans and edits, alerts, audit |
| 4 | Sprint 5 | 1 Dec 2026 | Portal \+ integration: CSV export, Client Portal |

Sources, in this order:

1. **Pixorex V3 data model** (31 tables, 13 Oct; 28 since the Dec 2026 change request) — every field, status and rule.  
2. **UI screens of 13 Oct** — Enterprise Admin (EA 01–73), BU Admin (BU 01–35), Technician app (T 01–80). Screen numbers are in the last column of each table.  
3. **Release Plan v2** — only to place an endpoint in a sprint.

When the release plan asks for something V3 and the screens do not have, the endpoint is still listed in its slice and marked **OPEN O-n**. The numbered list in "Open decisions" says what has to be decided. Nothing marked OPEN should be built until it is decided.

The same 61 endpoints are in the OpenAPI 3.1 files, laid out like the earlier contract set: common.yaml, one slice-\*.yaml per sprint, README.md and .spectral.yaml. Each operation's description starts with its number here ("Contract ref 2.21").

**Change of Dec 2026 (change request "Inventory key, and no approval step"):** there is no approval step. A submitted scan counts at once; a BU Admin or the Enterprise Admin corrects its values directly (3.5). Review queue, decisions, override, delegation and escalation (3.3, 3.6–3.17) are removed.

## **Conventions**

Every endpoint is REST with JSON over HTTPS under /api/v1. The team has no API conventions yet, so the rows below are standard defaults; change any row and the endpoints follow.

| Topic | Rule |
| :---- | :---- |
| Files | common.yaml \+ one OpenAPI 3.1 file per slice (slice-s2-auth-rbac.yaml, slice-s3-capture-extraction.yaml, slice-s4-workflow-review.yaml, slice-s5-portal-export.yaml), README.md and .spectral.yaml, same layout as the earlier contract set. |
| Base URL | https\://\<host\>/api/v1 |
| Paths | kebab-case segments, camelCase path parameters (/business-units/{buId}/scans). |
| Body format | JSON, UTF-8, field names in snake\_case. AI-assist image uses multipart/form-data; photos are raw image/jpeg. |
| Sign-in | The apps sign in with **Keycloak directly** (manager decision, option 1). This API has **no** sign-in, code or lockout endpoints. |
| Auth on every call | Authorization: Bearer \<Keycloak access token\>. Missing or expired token → 401\. The only calls without a token are the 2 invite-link calls (1.6–1.7) and /health, /ready. |
| Tenant | Taken from the token. Never sent in a URL or body. A row of another tenant is never returned (404). |
| Roles (x-roles) | enterprise\_admin, bu\_admin, field\_technician (V3 user\_unit\_role.role), or public. |
| Unit in the path | Unit-scoped calls carry {buId}. The API checks the caller has an active role in that unit, else 403\. Enterprise Admin passes for every unit of the tenant. |
| Active unit | The app sends X-Device-Id; the API reads and writes user\_session.active\_bu\_id for that user \+ device. Release Plan puts it in the token instead → **OPEN O-11**. |
| IDs | UUID for every id. Display numbers from V3: scan record\_no (10 digits: a 9-digit counter per tenant from 100000001 plus a Luhn check digit, e.g. 1000000040; apps show it as 100 000 004 0), batch batch\_no (B-15). |
| Dates | UTC, RFC 3339, e.g. 2026-10-13T09:30:00Z. Date-only filters use YYYY-MM-DD. |
| Lists | ?limit= (default 25, max 100\) and ?cursor=. Response: {"items": \[...\], "page": {"next\_cursor": "..." or null}}. |
| Errors | RFC 9457 application/problem+json: {"type": "/problems/locked-after-publish", "title", "status", "detail", "correlation\_id"}. The type URI is the stable code; list in the last section. |
| Repeat-safe create | Creates carry Idempotency-Key. Same key \+ same body → the first result; same key \+ different body → 409 idempotency-conflict. For scans the key equals client\_capture\_id. |
| Concurrency | No If-Match / ETag: V3 tables have no row\_version. Wrong state → 409\. Adding row\_version is a decision for the data model. |
| Status changes | Always actions (POST .../publish, .../discard), never PATCH status. |
| Locked things | Changing a published location tree or a published equipment type → 409 locked-after-publish. |
| Audit | Every write marked **Audit** writes its audit\_log row in the same database transaction (V3 Domain 6). |
| Files | Photos are stored in MinIO; responses carry signed URLs valid 15 minutes (Release Plan S3). Export files: link valid 1 hour (V3). |
| Labels per endpoint | x-roles, x-brd (BRD stories, reused from the earlier contract set; \[none\] for 17 V3-only features), x-sprint, x-decision-pending (O-n). Checked by .spectral.yaml. |

## **Slice 1 — Sprint 2: Auth \+ RBAC (19 endpoints)**

Slice 1 gives every surface the signed-in user, their units and roles, unit switching, invites and user management. Sign-in itself is Keycloak; these endpoints start after the app holds a token.

### **1A. Me and my units**

| \# | Endpoint | Who | Request | Response | Rules | Screens |
| :---- | :---- | :---- | :---- | :---- | :---- | :---- |
| 1.1 | GET /me | All roles | — | user {id, full\_name, email, status}; tenant {name}; units \[{bu\_id, name, role, is\_primary, assigned\_by\_name}\]; active\_bu\_id; last\_bu\_id | Sets app\_user.last\_active\_at. tenant.name is the read-only Customer header in the mobile picker. | T 13–15, BU 03, EA 03 |
| 1.2 | PUT /me/active-unit | All roles | {bu\_id} | Same body as 1.1 | Caller must hold an active role in bu\_id (403). Updates user\_session.active\_bu\_id and app\_user.last\_bu\_id. No new sign-in. | T 19–20, 28; BU 28–30 |
| 1.3 | POST /me/sign-out | All roles | — | 204 | Sets user\_session.revoked\_at for this device. The app also ends the Keycloak session. **Audit** (sign\_in). | T 29 |
| 1.4 | ~~POST /me/phone-change~~ | | | | **Removed** (D-12, 19 Nov 2026): no phone numbers; everyone signs in by email. | |
| 1.5 | ~~POST /me/phone-change/verify~~ | | | | **Removed** (D-12, 19 Nov 2026). | |

### **1B. Invite links (no token)**

| \# | Endpoint | Who | Request | Response | Rules | Screens |
| :---- | :---- | :---- | :---- | :---- | :---- | :---- |
| 1.6 | POST /invites/preview | Anyone holding the link | {token} — from the link, sent in the body so it never sits in a URL | {role, email, units \[{bu\_id, name}\], invited\_by\_name, expires\_at} | Looks up invite.token\_hash. The web link carries the token in the URL fragment (/activate#token=…), so it never reaches a server log (D-11). Expired, used or cancelled → 409 invite-expired, invite-used, invite-cancelled. | T 03–04, BU 01 |
| 1.7 | POST /invites/accept | Anyone holding the link | {token, full\_name} | 201 {user\_id, next\_step: "verify\_email"} | Single use. Creates or re-activates app\_user and one user\_unit\_role per invite row with the same hash. Also accepts every other pending invite for the same email and role in the tenant; the primary unit is the oldest invite's unit (D-09). Creates the Keycloak user with the email not yet verified; Keycloak emails a code and checks it at the first sign-in, then the account becomes active (D-08). Everyone, technicians included, signs in by email (D-12); a phone\_number sent by an older app is ignored. A blank name → 400. Technicians never get dashboard access. **Audit** (users). | T 03, 05; BU 01, 33 |

### **1C. Invites (admins)**

| \# | Endpoint | Who | Request | Response | Rules | Screens |
| :---- | :---- | :---- | :---- | :---- | :---- | :---- |
| 1.8 | POST /invites | bu\_admin (role field\_technician), enterprise\_admin (role bu\_admin) | {role, email, bu\_ids\[\]} | 201 {invite\_ids\[\], expires\_at, email\_sent} | One invite row per unit, same token\_hash, expires\_at \= now \+ 24 h. BU Admin: only units they run (403). EA: only units with no BU Admin, else 409 unit-has-bu-admin. The email is sent before the answer; email\_sent false means the invite is saved but the email did not go out (use 1.10). **Audit** (users). | BU 26, EA 14 |
| 1.9 | GET /invites | bu\_admin, enterprise\_admin | ?status=pending,expired\&bu\_id= | List of {invite\_id, email, role, units, invited\_by\_name, created\_at, expires\_at, status} | BU Admin sees technician invites of their units; EA sees BU Admin invites. Rows past expires\_at show expired. | BU 25, EA 13 |
| 1.10 | POST /invites/{inviteId}/resend | Same as 1.9 | — | {expires\_at, email\_sent} | Pending or expired only. New token, new 24 h; the old link stops working. email\_sent as in 1.8. **Audit** (users). | BU 25, EA 13 |
| 1.11 | POST /invites/{inviteId}/cancel | Same as 1.9 | — | 204 | Status → cancelled. "Remove" on an expired invite uses this call too. **Audit** (users). | BU 25, EA 13 |

### **1D. Units and BU Admins (Enterprise Admin)**

| \# | Endpoint | Who | Request | Response | Rules | Screens |
| :---- | :---- | :---- | :---- | :---- | :---- | :---- |
| 1.12 | GET /business-units | enterprise\_admin, bu\_admin | ?no\_bu\_admin=true | List of {bu\_id, name, facility\_name, bu\_admin {user\_id, full\_name} or null, technician\_count, scans\_this\_month, vacant\_since, previous\_bu\_admin, locations\_status} | EA: every unit. BU Admin: only units they run (for the unit switcher). | EA 03, 10; BU 28 |
| 1.13 | POST /business-units | enterprise\_admin | {name, facility\_name, bu\_admin: {invite\_email} or {user\_id}} | 201 {bu\_id, …, invite\_email\_sent} | Creates business\_unit, its default business\_process (is\_default \= true) and its location\_hierarchy\_version (not\_published). user\_id must be an existing BU Admin; invite\_email runs 1.8; invite\_email\_sent says whether it went out (null with user\_id). **Audit** (users). | EA 11 |
| 1.14 | GET /business-units/{buId} | enterprise\_admin | — | {bu\_id, name, facility\_name, bu\_admin, technician\_count, scans\_this\_month, vacant\_since, previous\_bu\_admin, locations\_status} | vacant\_since and previous\_bu\_admin are set only while the unit has no BU Admin. | EA 25–28, 67 |
| 1.15 | GET /bu-admins | enterprise\_admin | — | List of {user\_id, full\_name, email, units \[{bu\_id, name}\], status, last\_active\_at} | Pending invites come from 1.9. | EA 13 |
| 1.16 | PUT /bu-admins/{userId}/business-units | enterprise\_admin | {bu\_ids\[\]} | Same row as 1.15 | A unit run by someone else → 409 unit-has-bu-admin. Adding a unit that has a pending BU Admin invite cancels that invite (the whole invite, every unit it covers). Sets business\_unit.bu\_admin\_user\_id. **Audit** (users). | EA 15 |
| 1.17 | POST /bu-admins/{userId}/remove | enterprise\_admin | {bu\_ids\[\], replacement\_invite\_email (optional)} | 200 {invite\_email\_sent} | Sets user\_unit\_role.removed\_at; units get bu\_admin\_user\_id \= null ("No BU Admin"). Account and history kept. All units removed → every session revoked at once. Optional email runs 1.8 for those units; invite\_email\_sent is null without one. **Audit** (users). | EA 16–18, 70–73 |

### **1E. Technicians (BU Admin)**

| \# | Endpoint | Who | Request | Response | Rules | Screens |
| :---- | :---- | :---- | :---- | :---- | :---- | :---- |
| 1.18 | GET /business-units/{buId}/technicians | bu\_admin | — | List of {user\_id, full\_name, email, status, sign\_in\_locked\_until or null, units, scans\_this\_month, last\_active\_at} | Lock state lives in Keycloak → **OPEN O-13**. | BU 25 |
| 1.19 | POST /business-units/{buId}/technicians/{userId}/remove | bu\_admin | — | 204 | Sets user\_unit\_role.removed\_at; revokes the user's sessions for that unit (checked within 60 s, US-051). Scans keep their name. **Audit** (users). | BU 27 |

**Release Plan items in Sprint 2 not covered by V3 or screens:** 6 roles (**O-1**), SAML login and MFA for admins (**O-2**), role change endpoint (**O-16**). Session timeout and JWT lifetime are Keycloak settings, not endpoints.

## **Slice 2 — Sprint 3: AI layer \+ schema (27 endpoints)**

Slice 2 lets the Enterprise Admin build and publish locations, lets the BU Admin build and publish equipment types, and lets the technician upload a scan and get the AI result. The AI Inference Proxy is internal: apps never call it.

### **2A. Locations (Enterprise Admin)**

| \# | Endpoint | Who | Request | Response | Rules | Screens |
| :---- | :---- | :---- | :---- | :---- | :---- | :---- |
| 2.1 | GET /business-units/{buId}/locations | enterprise\_admin | — | {version\_id, status, levels \[{level\_id, level\_name, level\_order, requirement}\], nodes \[{node\_id, parent\_id, level\_id, name, is\_placeholder, child\_count}\]} | One location\_hierarchy\_version per unit. | EA 12, 19 |
| 2.2 | PUT /business-units/{buId}/locations/levels | enterprise\_admin | {levels \[{level\_id or null, level\_name, requirement}\]} top to bottom | Same body as 2.1 | Replaces the whole list; order \= position. Top level is always required (400). Quick start (2–5 levels) sends a list. A new level above existing locations starts optional. Published → 409 locked-after-publish. **Audit** (locations). | EA 12, 19 |
| 2.3 | POST /business-units/{buId}/locations/skeleton | enterprise\_admin | — | Same body as 2.1 | Builds one placeholder node per level (is\_placeholder \= true), the top one named facility\_name. Tree not empty → 409\. **Audit** (locations). | EA 12 |
| 2.4 | POST /business-units/{buId}/locations/nodes | enterprise\_admin | {parent\_id, level\_id, names\[\] (1–50)} | 201 {nodes\[\]} | "Add one" sends 1 name, "Add several" a range of up to 50\. level\_id must sit below the parent's level; optional levels may be skipped. Name unique among siblings → 409 duplicate-name. Published → 409\. **Audit** (locations). | EA 19 |
| 2.5 | PATCH /location-nodes/{nodeId} | enterprise\_admin | {name} or {parent\_id} | The node | Rename clears is\_placeholder. Move only to a parent at the same level as the old parent (400 wrong-level). Published → 409\. **Audit** (locations). | EA 19 |
| 2.6 | DELETE /location-nodes/{nodeId} | enterprise\_admin | — | 204 | Deletes the node and everything inside it. The top location → 400 (it can only be renamed). Published → 409\. Screen shows **Restore** on deleted rows → **OPEN O-19**. **Audit** (locations). | EA 19 |
| 2.7 | GET /business-units/{buId}/locations/publish-check | enterprise\_admin | — | {counts per level, placeholders\_left, empty\_branches \[{node\_id, path}\], sample\_path, can\_publish} | Feeds the Review & publish dialog. | EA 19 |
| 2.8 | POST /business-units/{buId}/locations/publish | enterprise\_admin | — | {status: "published", published\_at} | Refused with 409 publish-checks-failed while placeholders are left ("names can't change after publishing"). Saves tree\_snapshot, published\_by, published\_at. Already published → 409\. **Audit** (locations). | EA 19 |
| 2.9 | GET /business-units/{buId}/locations/published | field\_technician (of the unit), admins | — | {levels, tree\_snapshot, published\_at} | The phone caches it for offline use. Not published → 404 locations-not-published. | T 24, 41–45 |

### **2B. Equipment types (BU Admin)**

| \# | Endpoint | Who | Request | Response | Rules | Screens |
| :---- | :---- | :---- | :---- | :---- | :---- | :---- |
| 2.10 | GET /business-units/{buId}/equipment-types | bu\_admin; field\_technician gets published only | ?status=\&include=fields | List of {type\_id, name, status, created\_via, field\_count, published\_at, fields\[\] when asked} | The phone caches published types with fields for offline capture. | BU 24; T 21–22, 30–31 |
| 2.11 | POST /business-units/{buId}/equipment-types | bu\_admin | {name, created\_via: "blank", "copy" or "ai\_assist", copied\_from\_type\_id (copy), fields\[\] (ai\_assist: the ticked suggestions)} | 201 the type | Creates equipment\_type (not\_published) and its equipment\_type\_version (version\_no 1). Copy copies the source's fields. AI fields get origin \= ai\_suggested. Name unique in the unit → 409 duplicate-name. **Audit** (equipment\_types). | BU 24 |
| 2.12 | GET /equipment-types/{typeId} | bu\_admin; field\_technician if published | — | {type\_id, name, status, version\_no, published\_at, fields \[...\] in sort\_order} | — | BU 24 |
| 2.13 | PATCH /equipment-types/{typeId} | bu\_admin | {name} | The type | Published → 409 locked-after-publish. **Audit** (equipment\_types). | BU 24 |
| 2.14 | DELETE /equipment-types/{typeId} | bu\_admin | — | 204 | Published → 409\. **Audit** (equipment\_types). | BU 24 |
| 2.15 | POST /equipment-types/{typeId}/fields | bu\_admin | {label, data\_type: text, number, date, dropdown or boolean; options\[\]; is\_required; description (optional text, max 500; blank = none); is\_unique\_in\_unit; flag\_below\_confidence} | 201 the field | Added at the end. field\_key made by the server from label. Label unique in the type → 409\. Dropdown needs 2+ options → 400\. flag\_below\_confidence 0–1, default 0.85. description is sent to the AI with every scan of the type; over 500 characters → 400. is\_critical and format\_rule were removed on 18 Nov 2026 (change request): they are ignored if sent, and every field answer still carries is\_critical: false (deprecated) for older phone builds. Published → 409\. **Audit** (equipment\_types). | BU 24 |
| 2.16 | PATCH /equipment-types/{typeId}/fields/{fieldId} | bu\_admin | Any field of 2.15 | The field | Same rules as 2.15. | BU 24 |
| 2.17 | DELETE /equipment-types/{typeId}/fields/{fieldId} | bu\_admin | — | 204 | Published → 409\. **Audit** (equipment\_types). | BU 24 |
| 2.18 | PUT /equipment-types/{typeId}/field-order | bu\_admin | {field\_ids\[\]} | The fields | Must list every field once (400). Published → 409\. | BU 24 |
| 2.19 | POST /equipment-types/{typeId}/publish | bu\_admin | — | {status: "published", published\_at, contract\_id} | Needs 1+ field (409 no-fields). Sets type published, version published\_by / published\_at, creates the extraction\_contract with the current prompt\_version. **Audit** (equipment\_types). | BU 24 |
| 2.20 | POST /business-units/{buId}/equipment-types/ai-suggest | bu\_admin | multipart: image, name | {suggested\_fields \[{label, data\_type, description}\]} | Calls the AI proxy. Each field comes with a short description the AI writes in general words (never the value read from the photo); the admin can change it. Nothing is saved; the admin ticks fields and calls 2.11. Whether the photo or the AI cost is kept → **OPEN O-15**. | BU 24 |

### **2C. Scans and extraction (Technician)**

| \# | Endpoint | Who | Request | Response | Rules | Screens |
| :---- | :---- | :---- | :---- | :---- | :---- | :---- |
| 2.21 | POST /business-units/{buId}/scans | field\_technician | {client\_capture\_id, equipment\_type\_id (deprecated and ignored: every scan, retakes too, takes the unit's most recently published type; no type picker since 15 Dec 2026), location\_node\_id, photo\_count (1–4), captured\_at, retake\_of\_scan\_id (optional)}; header Idempotency-Key \= client\_capture\_id | 201 {scan\_id, record\_no, processing\_status: "uploading"}; same client\_capture\_id again → 200 same scan | The unit must have a published type (else 409 type-not-published); node must be in the unit's published tree. Pins the type's active contract and saves location\_path\_snapshot. Retake: original must be the caller's, not submitted, and failed (retries left or not); it becomes closed. | T 32–46, 65–66, 71–72 |
| 2.22 | PUT /scans/{scanId}/photos/{photoNo} | field\_technician (own scan) | image/jpeg body; header Content-Digest (SHA-256, RFC 9530\) | 204 | photoNo 1 to photo\_count. Stored at /{tenant}/{bu}/{scan}/{photo\_no}. Over 2 MB (Release Plan S2), digest mismatch or not JPEG → 400\. Upload route → **OPEN O-17**. | T 38–40, 52 |
| 2.23 | POST /scans/{scanId}/upload-complete | field\_technician (own scan) | {ocr\_texts \[1–4\]} (needed; a missing body is accepted and attempt 1 fails) | 202 {processing\_status: "extracting"} | All photos present, else 409 photos-missing. Creates attempt 1 (trigger \= first) and an outbox\_event for the proxy. Answers within 500 ms (Release Plan S3). The AI reads only ocr\_texts (the phone's ML Kit OCR per photo) with the tested prompt and fills the scan's type; photos are never sent. Without ocr\_texts the attempt fails. A retry sends the same text again. Auto schema selection was removed on 15 Dec 2026. | T 46, 52, 78 |
| 2.24 | GET /scans/{scanId} | Own technician; admins of the unit | — | {scan\_id, record\_no, processing\_status, review\_status, equipment\_type, location\_path, photos \[{photo\_no, url (15 min)}\], attempts\_used, latest\_attempt {status, detected\_label, suggested\_type\_id, suggestion\_confidence}, fields \[{field\_key, label, data\_type, is\_required, description, is\_critical (deprecated, always false), ai\_value, confidence, flag\_reasons\[\]}\]} | review\_status is null until the scan is submitted. | T 53–54, 57, 68–69, 78–79 |
| 2.25 | POST /scans/{scanId}/retry-extraction | field\_technician (own scan) | — | 202 {attempt\_no} | Only when failed. 3 attempts used → 409 scan-attempts-used (retake only). Same contract, trigger \= retry. | T 63–64 |
| 2.26 | ~~POST /scans/{scanId}/re-extract~~ | — | — | — | Removed 15 Dec 2026: every scan has its unit's one type, so there is no type mismatch. | — |
| 2.27 | POST /scans/{scanId}/discard | field\_technician (own scan) | — | 204 | Only before submit (409 otherwise). review\_status \= discarded. | T 55–56 |

**Release Plan items in Sprint 3 not covered by V3 or screens:** location depth 1–6 (**O-5**), editing a published type, clone and deactivate (**O-4**), what a proxy refusal (injection 400, quota 402, rate limit 429\) does to the 3 attempts (**O-20**).

## **Slice 3 — Sprint 4: Workflow (14 endpoints)**

Slice 3 closes the loop from the technician's check to a submitted scan, with the admins' view and edits, alerts and the audit log. The API enforces every status move; a move not allowed gets 409 invalid-state.

### **3A. My Scans and self-review (Technician)**

| \# | Endpoint | Who | Request | Response | Rules | Screens |
| :---- | :---- | :---- | :---- | :---- | :---- | :---- |
| 3.1 | GET /me/scans | field\_technician | ?bu\_id=\&tab=all, needs\_action, in\_progress or submitted\&review\_status=\&equipment\_type\_id=\&from=\&to=\&q= | List of {scan\_id, record\_no, equipment\_type, location\_path, processing\_status, review\_status, attempts\_used, retake\_of\_scan\_id, updated\_at, captured\_at, thumbnail\_url} | thumbnail\_url: signed link to photo 1 (15 min). Tabs: Needs action \= ready\_to\_review, failed, retake\_required; In progress \= uploading, extracting (both only until the scan is submitted); Submitted \= submitted. review\_status is null until submitted. All (no tab) leaves out discarded scans; ask for them with review\_status=discarded. q searches name, serial and bin. The phone-only offline queue is not in this list. | T 14, 26, 47–51, 56, 62–64, 67, 70, 73 |
| 3.2 | POST /scans/{scanId}/revisions | field\_technician (own scan only) | {fields \[{field\_key, verification\_state: accepted, corrected, unreadable or left\_empty, value, unreadable\_reason, note}\], submit\_anyway} | 201 {revision\_id, revision\_no, review\_status: "submitted"} | Scan must be ready\_to\_review and not submitted yet. It counts at once: nobody approves it. Every flagged field needs a verdict, else 409 flags-not-reviewed (the self-review gate). Required field empty without submit\_anyway \= true → 409 required-fields-empty; with it, the field is left\_empty and listed in empty\_required\_fields. The field scans are counted by (is\_primary\_key) must have a value: submit\_anyway and unreadable don’t get past it → 409 count-field-empty. unreadable needs a reason; other needs a note. Progress before submit stays on the phone. **Audit** (review). | T 57–61, 69–70, 80 |

Retake after a failed extraction (retries left or not) uses POST /scans with retake\_of\_scan\_id (2.21).

### **3B. Scans for admins**

| \# | Endpoint | Who | Request | Response | Rules | Screens |
| :---- | :---- | :---- | :---- | :---- | :---- | :---- |
| 3.3 | ~~GET /business-units/{buId}/review-queue~~ | | | | **Removed** (17 Dec 2026): no approval step. Use 3.18. | |
| 3.4 | GET /scans/{scanId}/record | bu\_admin of the unit, enterprise\_admin | — | {scan\_id, record\_no, bu\_id, equipment\_type\_id, equipment\_type\_name, location\_path, captured\_by\_name, captured\_at, processing\_status, review\_status, revision\_no, photos (15-min URLs), fields \[{field\_key, label, data\_type, options, is\_required, is\_primary\_key, ai\_value, confidence, flag\_reasons, value, verification\_state, unreadable\_reason, note}\]} | value is the current one: the technician's submit, or the latest admin edit after it. revision\_no and value are null before the first submit. Was GET /scans/{scanId}/review. | BU 07; EA 05 |
| 3.5 | POST /scans/{scanId}/edits | bu\_admin of the unit, enterprise\_admin | {revision\_no, fields \[{field\_key, value or null}\]}; header Idempotency-Key | 201 {revision\_id, revision\_no, origin: "admin\_edit", empty\_required\_fields\[\], review\_status} | Only a submitted scan, else 409 invalid-state. revision\_no is the one the admin was looking at; 409 invalid-state when someone saved a newer one. Saves a new revision; earlier ones never change. Only the fields sent change. Emptying the field scans are counted by → 409 count-field-empty. Nothing changed → 400. **Audit** (review, scan.edited). Was POST /scans/{scanId}/decisions. | none yet |
| 3.18 | GET /scans | bu\_admin (units they run), enterprise\_admin (every unit) | ?bu\_id=, ?review\_status=not\_submitted, submitted, closed or discarded (repeatable; left out: every status), ?equipment\_type\_id= and ?captured\_by= (repeatable), ?from= and ?to= (YYYY-MM-DD, Indian days, both included; the day of capture), ?q= (up to 200 characters), ?sort=newest\_first (default) or oldest\_first | List of {scan\_id, record\_no, bu\_id, bu\_name, equipment\_type\_name, captured\_by\_name, location\_path, processing\_status, review\_status, captured\_at, submitted\_at, edited\_by\_name, edited\_at} | A BU Admin asking for a unit they don't run → 403. q searches the scan ID (with or without its spaces), the equipment type, the technician and the current values. edited\_by\_name and edited\_at are set when the current values are an admin's. from after to → 400. | EA 20, 38–50, 68; BU 05, 08, 10 |

### **3B2. Inventory**

Submitted scans of one equipment type, counted per value of its count field (is\_primary\_key). Nothing is stored: each count is read from the scans' current values, so a submit or an admin edit shows at once. Values match ignoring case and spaces; for a number field 17 and 17.0 are the same.

| \# | Endpoint | Who | Request | Response | Rules | Screens |
| :---- | :---- | :---- | :---- | :---- | :---- | :---- |
| 3.29 | GET /business-units/{buId}/inventory | bu\_admin of the unit, enterprise\_admin | ?equipment\_type\_id= (left out: the most recently published type with a count field), ?location\_node\_id= (places inside it count too), ?from= and ?to= (Indian days of capture, both included), ?q=, ?sort= (count\_desc default, count\_asc, last\_scanned\_desc, last\_scanned\_asc, value\_asc, value\_desc) | {types \[{equipment\_type\_id, name, count\_field\_label}\], equipment\_type\_id, columns \[{field\_key, label}\], values\_total, scans\_total, not\_submitted, items \[{value, also\_written\[\], count, details, varies\[\], places \[{location\_path, count}\], last\_scanned\_at}\]} | Biggest count first unless ?sort= says otherwise; ties go by the value, and a cursor only works with its own sort. columns: the type's first three other fields; details: their values on the latest scan that has one; varies: the ones its scans disagree on. not\_submitted scans are not counted. q searches the value and the columns and keeps whole groups. No type with a count field → equipment\_type\_id null and no items. A type or place of another unit → 404. | Inventory |
| 3.30 | GET /business-units/{buId}/inventory/scans | bu\_admin of the unit, enterprise\_admin | ?value= (any spelling), and equipment\_type\_id, location\_node\_id, from, to as in 3.29 | List of {scan\_id, record\_no, value, location\_path, captured\_by\_name, captured\_at} | The scans behind one count, newest first. value: as written on that scan. | Inventory |
| 3.31 | GET /equipment-types/{typeId}/count-values | Anyone with a role in the type's unit; enterprise\_admin | ?q= (what is typed so far), ?limit= (1–20, default 5) | {items \[{value, count}\]} | Values already used, from submitted scans, most used first. For the phone's check screen and the admins' edit form. A type without a count field → no items. | T 57; BU 07 |

### **3C and 3D. Delegation and escalation**

**Removed** (17 Dec 2026): 3.6–3.17 (technician decisions, override, review batches, escalations). Nothing waits for approval, so there is nothing to delegate or escalate.

### **3E. Alerts and audit log**

| \# | Endpoint | Who | Request | Response | Rules | Screens |
| :---- | :---- | :---- | :---- | :---- | :---- | :---- |
| 3.19 | GET /me/notifications | All roles | ?unread=true | List of {notification\_id, kind, title, body, bu\_id, object\_type, object\_id, created\_at, read\_at, emailed\_at} | 3 kinds: unit\_no\_bu\_admin, invite\_expired, export\_ready. Bell panel and email; no push. body is the grey second line under the title (null when there is none). emailed\_at is set once the email went out; the panel shows "also emailed" only then. | EA 24; BU 04; T 68, 77 |
| 3.20 | POST /me/notifications/{notificationId}/read | All roles | — | 204 | Sets read\_at. | EA 24, BU 04 |
| 3.21 | POST /me/notifications/read-all | All roles | — | 204 | — | EA 24, BU 04 |
| 3.22 | GET /audit-log | enterprise\_admin | ?bu\_id=\&category=\&from=\&to= | List of {occurred\_at, actor\_type, actor\_name, bu\_name, category, summary, action, object\_type, object\_id, details} | Read only; no write endpoint exists. summary is the readable sentence written with the row (audit\_log.summary) and shown as "What happened"; action is the machine code. Categories: sign\_in, users, locations, equipment\_types, review (submit and admin edit), override, escalation, export, retention. Nothing writes override or escalation since Dec 2026; old rows keep them. | EA 22, 51–66, 69 |

### **3F. Quota and retention (Release Plan only)**

| \# | Endpoint | Who | Request | Response | Rules | Screens |
| :---- | :---- | :---- | :---- | :---- | :---- | :---- |
| 3.23 | GET /business-units/{buId}/quota | bu\_admin, enterprise\_admin — **OPEN O-7** | ?month= | {period\_month, scans\_used, limit, alert\_level\_sent} | V3 stores scans\_used per unit per month but has no limit column. | None |
| 3.24 | PUT /business-units/{buId}/quota | bu\_admin, enterprise\_admin — **OPEN O-7** | {limit} | Same as 3.23 | Release Plan: BU Admin sets limits, per BU and business process. | None |
| 3.25 | GET /retention-config | enterprise\_admin — **OPEN O-8** | ?bu\_id= | List of {data\_kind, keep\_days, bu\_id} | V3 table exists; defaults seeded at tenant setup. | None |
| 3.26 | PUT /retention-config | enterprise\_admin — **OPEN O-8** | {items \[{data\_kind, keep\_days, bu\_id}\]} | Same as 3.25 | Below the floor → 400 (V3). Release Plan: Super Admin only. **Audit** (retention). | None |
| 3.27 | Quota alerts at 80, 95, 100% | System | — | — | Scheduled job; alert\_level\_sent stops repeats. No endpoint. Depends on O-7. | None |
| 3.28 | GET /scans/{scanId}/history | Own technician; admins of the unit | — | {scan\_id, record\_no, events \[{kind, at, title, detail}\] oldest first, now {text, since, needs\_technician}} | Built from the scan's own tables (attempts, revisions, retake links) and its discard. kind: captured, read, read\_failed, submitted, edited, discarded, replaces, replaced\_by. Titles say "you" for the caller. | T Scan details; BU 07 |

**Release Plan items in Sprint 4 not covered by V3 or screens:** status names (**O-3**), technician My Scans on the web dashboard (**O-10**).

## **Slice 4 — Sprint 5: Portal \+ integration (4 endpoints \+ open items)**

Slice 4 adds CSV export. The Client Portal and the user-provisioning items in the Release Plan either already sit in Slice 1 or are not in V3 and the screens, so they are open items.

### **4A. CSV export**

| \# | Endpoint | Who | Request | Response | Rules | Screens |
| :---- | :---- | :---- | :---- | :---- | :---- | :---- |
| 4.1 | POST /exports | bu\_admin (scans of their unit), enterprise\_admin (scans and audit\_log) | {export\_kind: scans or audit\_log, filters {bu\_id, review\_status, equipment\_type\_id, from, to, category}, options {columns\[\]: field\_values or ai\_vs\_technician, include\_photo\_links}} | Up to 1,000 rows: 200 text/csv file. Over 1,000: 202 {export\_id, status: "queued"} | Saved in filters\_json and options\_json. Scans CSVs always have record\_no, unit, location, equipment type, captured by, captured at and review status; field\_values adds one column per field (the current value), ai\_vs\_technician adds the AI value and confidence next to each. The review\_status filter takes not\_submitted for scans not submitted yet. Audit CSVs ignore columns and always have when, who, unit, category, summary, action and object. Large exports build in the background, the file goes to MinIO, and the requester gets export\_ready. Every export writes an **Audit** row (export). DLP scan before the file or link is given → **OPEN O-14**. | EA 21, 23; BU 12 |
| 4.2 | GET /exports/{exportId} | The requester | — | {export\_id, status: queued, ready or failed, row\_count, download\_url, link\_expires\_at} | download\_url valid 1 hour; after that 409 link-expired. | EA 21, 23; BU 12 |

### **4C. Operations (common.yaml, kept from the earlier contract set)**

| \# | Endpoint | Who | Request | Response | Rules | Screens |
| :---- | :---- | :---- | :---- | :---- | :---- | :---- |
| 4.3 | GET /health | public (no token) | — | {status: "ok"} | Liveness probe; no data. | None |
| 4.4 | GET /ready | public (no token) | — | {status: ready or not\_ready, checks {database, keycloak, minio, vault: ok or fail}}; 503 when not ready | Readiness probe for DevOps monitoring (Release Plan S5). No secrets or versions shown. | None |

Export download history UI is deferred to V1.1 in the Release Plan, so there is no list endpoint.

### **4B. Release Plan Sprint 5 items**

| Release Plan item | Where it is in this doc | Status |
| :---- | :---- | :---- |
| Client Portal: approved records, search, filter, record detail, portal-only hidden fields, magic link \+ SAML login | Not in V3 or screens. The plan also says the portal reads the database directly and bypasses the API. | **OPEN O-6** |
| Invite with magic link, 24 h | 1.8–1.11 (Slice 1), because the Sprint 2 user-management table already needs it | Done in Slice 1 → **O-22** |
| Role change that invalidates the token | No screen and no V3 rule | **OPEN O-16** |
| Deactivate user, sessions ended within 1 min | 1.17 and 1.19 (remove from units); sessions checked within 60 s (US-051) | Covered |
| CSV export ≤ 1,000 rows sync, \> 1,000 async, 1-hour link | 4.1–4.2 | Covered |
| DLP scan on every export | No V3 column for a DLP result | **OPEN O-14** |
| Breach notification pipeline | Process and alerting, not an app endpoint | Not an endpoint |

## **Open decisions (23)**

23 points need a decision before the endpoints that depend on them are built. Items 1–10 are Release Plan vs V3; items 11–23 came up while writing the endpoints.

| \# | Question | One side says | Other side says | Endpoints affected | Who decides |
| :---- | :---- | :---- | :---- | :---- | :---- |
| O-1 | How many roles? | Release Plan: 6 roles (incl. Reviewer, Super Admin, portal user) | V3 \+ screens: 3 roles | All role checks | Manager / TA |
| O-2 | How do admins log in? | Release Plan: SAML SSO \+ MFA for admins | Screens: email code, no password | None in the API (Keycloak); changes EA 01–02, BU 34–35 | Manager / TA |
| O-3 | Scan status names | Release Plan: captured, extracting, ready\_to\_submit, in\_review, approved, rejected | V3: processing\_status \+ review\_status, other names | 2.21–2.27, 3.1–3.5 | Manager / TA |
| O-4 | Can a published type change? | Release Plan: edit makes a new version; clone; deactivate | V3 \+ screens: locked; copy only | 2.11–2.19 | Manager / TA |
| O-5 | Limit on location levels? | Release Plan: depth 1–6 | V3 \+ screens: no limit stated | 2.2 | Manager / TA |
| O-6 | Client Portal | Release Plan: Sprint 5 portal, hidden fields, reads DB directly | Not in V3 or screens | New endpoints or none | Manager / TA |
| O-7 | Scan quota limit | Release Plan: limit per BU and per business process, BU Admin screen | V3: usage only, no limit column, no screen | 3.23–3.24, 3.27 | Manager / TA, then data model |
| O-8 | Who sets retention? | Release Plan: Super Admin at setup | V3: table only, no role, no screen | 3.25–3.26 | Manager / TA |
| O-9 | Can the reviewer edit values? | Release Plan: yes, saved next to the AI value | V3 \+ screens: approve or reject only | 3.5 | **Decided Dec 2026**: no approval; admins edit a submitted scan, saved as a new revision |
| O-10 | Technician My Scans on the web? | Release Plan: dashboard view too | Screens: mobile only | 3.1 | Manager / TA |
| O-11 | Where does the active unit live? | Release Plan: in the token | V3: user\_session.active\_bu\_id, switch without sign-in | 1.2, every unit check | Manager / TA |
| O-12 | Who sends and checks codes at activation and phone change? (decided D-08, 16 Oct) | Option 1: Keycloak does sign-in codes | V3: activation and phone change verify a code, 5 wrong \= 30-min lock | 1.4–1.5, 1.7 | Manager / TA |
| O-13 | How does the API learn about Keycloak locks? | Screens: "Sign-in locked · 18 min left" in the list, audit row per lock | V3 stores no lock state | 1.18, audit | Manager / TA |
| O-14 | DLP scan on exports | Release Plan: scan before the link is given | V3 export\_job has no DLP result | 4.1–4.2 | Manager / TA, then data model |
| O-15 | AI-assist photo and cost | Screens: suggest fields from a photo | V3 has no table for the photo or the AI cost of a suggestion | 2.20 | Manager / TA |
| O-16 | Role change | Release Plan: role change ends the token | No screen, no V3 rule | New endpoint | Manager / TA |
| O-17 | Photo upload route | This doc: upload through the API | Release Plan: signed MinIO URLs (15 min) | 2.22 | FSD-1 \+ TA |
| O-18 | Who can receive delegated batches? | V3: is\_trusted\_reviewer flag | Screens: any technician of the unit; no screen sets the flag | removed | **Closed Dec 2026**: no delegation, flag dropped |
| O-19 | Restore a deleted location | Screens: Restore on deleted rows before publish | V3: delete removes the row | 2.6 | Amrutha \+ you |
| O-20 | Do proxy refusals use an attempt? | Release Plan: injection 400, quota 402, rate limit 429 | V3: 3 attempts per scan | 2.23, 2.25–2.26 | Manager / TA |
| O-21 | Is the reject note required? | Screens: a note box | Not stated | removed | Decided 2026-11-16; **closed Dec 2026**: no rejection |
| O-22 | Invites in Sprint 2 or 5? | Release Plan: provisioning APIs in Sprint 5 | Release Plan Sprint 2: FSD-2 user table uses them | 1.8–1.11 | Manager / TA |
| O-23 | Activation with invites from 2 units (decided D-09, 16 Oct) | Screen T 03: one activation lists Plant 04 (R. Kowalski) and Plant 07 (S. Alvi) | V3: one hash per invite; is\_primary one per user, rule for picking it not stated | 1.7 | You \+ Amrutha |

## **Error codes and status moves**

Every error is RFC 9457 problem+json, as in the earlier contract set; code is the stable value apps check.

| HTTP | Problem type (/problems/...) | When | Endpoints |
| :---- | :---- | :---- | :---- |
| 400 | validation | Missing or badly typed field; dropdown with under 2 options | All |
| 400 | wrong-level | Node added or moved to the wrong level | 2.4–2.5 |
| 400 | digest-mismatch, photo-too-large | Photo bytes do not match Content-Digest; photo over 2 MB | 2.22 |
| 400 | below-retention-floor | Retention under the floor | 3.26 |
| 401 | (Unauthorized) | No token, expired token, revoked session | All except 1.6–1.7, /health, /ready |
| 402 | (QuotaExceeded) | Unit scan quota reached | 2.21 |
| 403 | forbidden | Role or unit not allowed | All |
| 404 | not-found | Unknown id or another tenant's id | All |
| 404 | locations-not-published | Unit's tree not published yet | 2.9 |
| 409 | idempotency-conflict | Same Idempotency-Key, different body | All creates |
| 409 | locked-after-publish | Change to a published tree or type | 2.2–2.6, 2.8, 2.13–2.19 |
| 409 | duplicate-name | Name already used among siblings, in the unit or in the type | 1.13, 2.4–2.5, 2.11, 2.13, 2.15–2.16 |
| 409 | tree-not-empty | Skeleton requested on a tree that has nodes | 2.3 |
| 409 | publish-checks-failed | Placeholders left in the tree | 2.8 |
| 409 | no-fields | Publishing a type with no fields | 2.19 |
| 409 | type-not-published, location-not-published | Scan uses an unpublished type or a node outside the published tree | 2.21 |
| 409 | photos-missing | Upload complete before every photo arrived | 2.23 |
| 409 | scan-attempts-used | 3 extraction attempts used | 2.25 |
| 409 | flags-not-reviewed, required-fields-empty, count-field-empty | The check before submit is not complete; count-field-empty also when an admin edit empties that field | 3.2, 3.5 |
| 409 | unit-has-bu-admin, not-a-bu-admin, no-bu-admin | BU Admin rules | 1.7, 1.8, 1.13, 1.16 |
| 409 | email-in-use | The email already signs in to another tenant | 1.7 |
| 409 | invite-expired, invite-used, invite-cancelled | Invite link no longer valid | 1.6–1.7 |
| 409 | link-expired | Export link older than 1 hour | 4.2 |
| 409 | invalid-state | Any other status move not allowed (table below) | 1.10–1.11, 2.21–2.27, 3.2, 3.5 |
| 429 | (TooManyRequests) | 100 requests per minute per tenant | 2.20–2.21 |

### **Status moves the API allows**

| Column | From | To | Endpoint or job |
| :---- | :---- | :---- | :---- |
| processing\_status | (phone) queued\_on\_phone | uploading | 2.21 |
| processing\_status | uploading | extracting | 2.23 |
| processing\_status | extracting | ready\_to\_review or failed | AI proxy job |
| processing\_status | failed | extracting | 2.25 (attempts left) |
| processing\_status | failed (3 attempts used) | retake\_required | AI proxy job |
| review\_status | (empty) | submitted | 3.2 |
| review\_status | (empty) | discarded | 2.27 |
| review\_status | (empty) with failed or retake\_required | closed | 2.21 with retake\_of\_scan\_id |

review\_status is empty (null) until the technician submits. An admin edit (3.5) keeps it submitted.

