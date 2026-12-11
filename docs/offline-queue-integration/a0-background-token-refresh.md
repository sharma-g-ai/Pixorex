# A0 fix: the background sender refreshes the sign-in

**Patch:** `a0-background-token-refresh.patch`, applied by a person with `git apply`. The code is A0 (client token handling), so the agent wrote only the tests.
**Tests:** `mobile/test/token_refresh_test.dart` (12 tests).
**Review:** an architect co-signs the pull request.

## The problem

- The background sender (WorkManager) sends the offline queue while the app is closed. It used the saved access token only while it was still valid, and never refreshed it.
- On this realm an access token lasts 5 minutes (`accessTokenLifespan: 300`). So if the phone got signal more than about 5 minutes after the app was last open, the sender sent nothing. The scans waited until the technician opened the app again.
- The refresh can't simply be added. Keycloak rotates refresh tokens (`revokeRefreshToken: true`, `refreshTokenMaxReuse: 0`), so each one works once. If the app and the sender both refreshed with the same token, one would get `invalid_grant` and sign the user out for nothing.
- The app was exposed to the same risk too. If the sender refreshed, the app still held the old, now revoked, refresh token in memory. Its next refresh would be rejected and sign the user out.

## The fix

1. **One shared refresher** (`core/token_refresher.dart`). It always starts from the saved tokens:
   - If they're still valid, it uses them.
   - If not, it refreshes once and saves the new tokens before using them.
2. **One refresh at a time, across the app and the background.** The lock is a lease in the queue's database, the same `lease` table that already keeps the app's sender and the background sender apart. If the lock can't be had within 30 s, the call fails as "offline" and the tokens are kept. A "database is locked" answer counts as "lock taken": wait and try again. This needs the follow-up patch `a0-refresh-lock-busy-db.patch`, written after the app stuck on Loading on the phone when the background sender had the database busy at launch.
3. **The app refreshes through it.** If the background refreshed first, the app picks up the saved new tokens and never sends its revoked one.
4. **The background sender refreshes through it** when the access token has expired.
5. **The same rules as the offline sign-in fix:**
   - No internet: the tokens are kept.
   - A real `invalid_grant`: the tokens and the cached profile are cleared, and the queue waits for sign-in.
   - `invalid_grant` only because the other side refreshed after the lock ran out: its saved tokens are used, and nothing is cleared.

## Files

| File | Change |
|---|---|
| `mobile/lib/core/token_refresher.dart` | new: `RefreshLock`, `LocalRefreshLock`, `TokenRefresher` |
| `mobile/lib/features/auth/session_controller.dart` | `_refresh` goes through `TokenRefresher`; new `refresher` field |
| `mobile/lib/features/offline/draft_store.dart` | `refreshLock()` and `LeaseRefreshLock`, on the existing lease table |
| `mobile/lib/features/offline/background_sender.dart` | refreshes an expired token instead of giving up |
| `mobile/lib/main.dart` | gives the app's refresher the shared lock once the queue is open |

No new tables, columns or packages.

## Checked

- Patch applied to a copy: all 245 phone tests pass (233 before plus 12 new); `flutter analyze` shows no errors or warnings.
- On the phone, still to do:
  1. Sign in and add a scan to the queue in airplane mode.
  2. Close the app and wait more than 5 minutes.
  3. Turn airplane mode off and keep the app closed.
  4. Within about 15 minutes the scan should arrive on the server.

  This also confirms that the sign-in library's refresh works from the background task.
