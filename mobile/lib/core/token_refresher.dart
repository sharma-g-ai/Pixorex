import 'api_exception.dart';
import 'auth_tokens.dart';
import 'oidc_client.dart';

/// Keeps token refreshes apart across the app and the background sender. Keycloak rotates
/// refresh tokens (each works once), so two refreshes with the same token would get one of them
/// invalid_grant. A0 code (CONSTITUTION 5).
abstract class RefreshLock {
  /// Runs [body] while no other holder runs. Throws [OidcException] ([OidcFailure.failed]) when
  /// the lock can't be had in time.
  Future<T> hold<T>(Future<T> Function() body);
}

/// One isolate only: refreshes inside the app wait for each other.
class LocalRefreshLock implements RefreshLock {
  Future<void> _tail = Future<void>.value();

  @override
  Future<T> hold<T>(Future<T> Function() body) {
    final run = _tail.then((_) => body());
    _tail = run.then((_) {}, onError: (Object _) {});
    return run;
  }
}

/// Gives tokens good for one API call, refreshing them at most once at a time. Always starts
/// from the saved tokens, so a refresh by the other side (app or background) is picked up
/// instead of sending a refresh token Keycloak has already revoked. A0 code (CONSTITUTION 5).
class TokenRefresher {
  TokenRefresher({
    required OidcClient oidc,
    required TokenStore tokens,
    RefreshLock? lock,
    DateTime Function()? clock,
  })  : _oidc = oidc,
        _tokens = tokens,
        lock = lock ?? LocalRefreshLock(),
        _now = clock ?? DateTime.now;

  final OidcClient _oidc;
  final TokenStore _tokens;
  final DateTime Function() _now;

  /// Shared with the background sender once the offline queue is open (main.dart).
  RefreshLock lock;

  /// The saved tokens, refreshed first when they are about to lapse. Null: no login (none saved,
  /// or Keycloak rejected the refresh token: the tokens and profile are then cleared).
  /// Throws [OidcException] for anything else (no internet, lock busy): the tokens are kept.
  Future<AuthTokens?> fresh() => lock.hold(() async {
        final saved = await _tokens.load();
        if (saved == null) return null;
        if (!saved.isExpiring(_now())) return saved;
        final refreshToken = saved.refreshToken;
        if (refreshToken == null) {
          await _tokens.clear();
          return null;
        }
        try {
          final next = await _oidc.refresh(refreshToken);
          // Saved before use: the old refresh token is revoked now.
          await _tokens.save(next);
          return next;
        } on OidcException catch (e) {
          if (e.failure != OidcFailure.rejected) rethrow;
          // Rejected because the other side refreshed after the lock ran out: use its tokens.
          final now = await _tokens.load();
          if (now != null && now.refreshToken != refreshToken) return now;
          await _tokens.clear();
          return null;
        }
      });

  /// For an [ApiClient]: the access token, or null when there is no login (the call is then a
  /// 401 and the queue waits for sign-in). No internet throws [ApiException.network], so the
  /// queue waits for the connection, not for a sign-in.
  Future<String?> accessToken() async {
    try {
      return (await fresh())?.accessToken;
    } on OidcException {
      throw ApiException.network();
    }
  }
}
