# A0 fix: the app opens signed in with no connection

**Status:** patch ready for a person to apply (`a0-offline-sign-in.patch`). Client token handling
is A0 (CONSTITUTION §5, `CLAUDE.md`): agents may only add tests, so the tests are on the branch
and the code change is this patch, applied and reviewed by a human.

**Requirement:** proposal 0.3, phone section: "On launch, even with no connection, the app opens
signed in from its cached profile and tokens; tokens are deleted only when Keycloak answers
invalid_grant, never on a network error." Failed in the pilot checklist (row 1.20).

## What goes wrong today

Opened with no connection:

1. The saved access token has expired (it lasts 5 minutes), so `SessionController.accessToken()`
   tries a refresh.
2. The refresh fails on the network. `AppAuthOidcClient._map` reports every failure that isn't a
   cancel as `OidcFailure.failed`, so `_refresh` can't tell "offline" from "Keycloak rejected the
   token", and **deletes the tokens**.
3. With no token, `ApiClient` throws a 401 "Please sign in again", and `restore()` drops the
   session. Even when the token was still valid, `restore()` set `signedOut` on a network error.

So going offline doesn't only show Sign in: it throws away the saved login.

## What the patch changes

| File | Change | A0 |
|---|---|---|
| `mobile/lib/core/oidc_client.dart` | New `OidcFailure.rejected`; `_map` returns it when the error says `invalid_grant` | Yes |
| `mobile/lib/core/auth_tokens.dart` | `TokenStore` keeps the last `/me` answer (`saveProfile`, `loadProfile`) in the secure store; `clear()` deletes it with the tokens | Yes |
| `mobile/lib/features/auth/session_controller.dart` | `restore()`: on a network error, open signed in from the cached profile (`offline` is true); with no cached profile, signed out but the tokens are kept. `_refresh()`: only `rejected` deletes the tokens; a network failure keeps them and the call fails as offline. The new refresh token is saved before it is used. `_loadMe()` and `switchUnit()` update the cache. New `confirmProfile()` | Yes |
| `mobile/lib/app.dart` | When the app comes back to the foreground and the session is `offline`, it calls `confirmProfile()` | No |

80 lines added, 16 removed, in 4 files.

## How to apply and check

From the repo root, on `PX-OQ-T02-offline-queue-integration`:

```
git apply docs/offline-queue-integration/a0-offline-sign-in.patch
cd mobile
flutter analyze
flutter test
```

Expected: the analyzer shows only the 5 existing notes, and all tests pass, including the 7 in
`test/session_offline_test.dart`, which fail before the patch. Checked on 9 December 2026 in a
separate copy of the branch: 207 tests pass.

The tests cover:
- opening offline with a saved login: signed in from the cache, tokens kept;
- a still-valid token: no refresh tried;
- Keycloak answers `invalid_grant`: signed out, tokens and profile deleted;
- tokens but no cached profile (a login saved before this change): signed out, tokens kept;
- back online: the next call refreshes, the new refresh token is saved, and the profile is confirmed;
- a refresh failing on the network while in use: the call fails as offline, the session stays;
- sign-in caches the profile, and sign-out deletes it.

**On the phone:** sign in online, close the app, turn on airplane mode, open the app. It should
open on Home, not Sign in. Turn airplane mode off and bring the app back: it should stay signed in.

## Review notes

- A phone signed in before this change has no cached profile. Its first offline launch still
  shows Sign in, but the tokens are kept, so the next launch online works without signing in again.
- The cached profile is the `/me` answer (name, email, units, active unit) and sits in the same
  secure store as the tokens.
- `invalid_grant` is matched in the error text from flutter_appauth. Check it against Keycloak's
  real answer for an expired or revoked refresh token on a device.

## Not in this patch

The other A0 gap from the pilot: the WorkManager background task uses the stored access token
and never refreshes it, so background sends after 5 minutes wait for the app. The proposal has
the background task refresh under the shared sender lease. That belongs with the offline
queue's background sender, once the pilot code is on this branch.
