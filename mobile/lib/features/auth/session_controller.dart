import 'package:flutter/foundation.dart';

import '../../core/api_client.dart';
import '../../core/api_exception.dart';
import '../../core/auth_tokens.dart';
import '../../core/oidc_client.dart';
import '../../core/token_refresher.dart';
import 'me.dart';

enum SessionStatus { restoring, signedOut, signingIn, signedIn }

/// Owns the signed-in state: tokens, silent refresh, `GET /me`, sign-out.
/// A0 code (CONSTITUTION 5): token handling needs architect sign-off.
class SessionController extends ChangeNotifier {
  SessionController({
    required OidcClient oidc,
    required TokenStore tokens,
    TokenRefresher? refresher,
    DateTime Function()? clock,
  })  : _oidc = oidc,
        _tokens = tokens,
        _now = clock ?? DateTime.now,
        refresher = refresher ?? TokenRefresher(oidc: oidc, tokens: tokens, clock: clock);

  final OidcClient _oidc;
  final TokenStore _tokens;
  final DateTime Function() _now;

  /// Refreshes from the saved tokens; its lock is shared with the background sender once the
  /// offline queue is open (main.dart).
  final TokenRefresher refresher;

  /// Set after construction because [ApiClient] needs [accessToken] first.
  late ApiClient api;

  SessionStatus _status = SessionStatus.restoring;
  Me? _me;
  String? _error;
  AuthTokens? _current;
  Future<AuthTokens?>? _refreshing;
  bool _offline = false;

  SessionStatus get status => _status;
  Me? get me => _me;

  /// True while the profile comes from the cache because `/me` couldn't be reached at launch.
  /// [confirmProfile] clears it once the server answers.
  bool get offline => _offline;

  /// Last user-facing problem, shown on the sign-in screen. Cleared by [clearError].
  String? get error => _error;

  void clearError() {
    if (_error == null) return;
    _error = null;
    notifyListeners();
  }

  /// On launch: reuse stored tokens, refresh if needed, then confirm with `/me`. With no
  /// connection the app opens signed in from the cached profile, and the tokens are kept.
  Future<void> restore() async {
    _current = await _tokens.load();
    if (_current == null) {
      _set(SessionStatus.signedOut);
      return;
    }
    try {
      await _loadMe();
      _set(SessionStatus.signedIn);
    } on ApiException catch (e) {
      if (!e.isNetwork) {
        await _drop();
        return;
      }
      final cached = await _tokens.loadProfile();
      if (cached == null) {
        // Never confirmed on this phone: sign in once online. The tokens stay for that launch.
        _error = e.message;
        _set(SessionStatus.signedOut);
        return;
      }
      _me = Me.fromJson(cached);
      _offline = true;
      _set(SessionStatus.signedIn);
    }
  }

  /// Confirms the cached profile with `/me` once the connection is back. Throws [ApiException];
  /// a network error leaves the session as it is.
  Future<void> confirmProfile() async {
    await _loadMe();
    notifyListeners();
  }

  /// Opens Keycloak in the system browser. [loginHint] is an email or E.164 phone.
  Future<bool> signIn({String? loginHint}) async {
    _error = null;
    _set(SessionStatus.signingIn);
    try {
      _current = await _oidc.signIn(loginHint: loginHint);
      await _tokens.save(_current!);
      await _loadMe();
      if (!_me!.isTechnician) {
        await signOut(message: 'This app is for field technicians. Administrators sign in on the web dashboard.');
        return false;
      }
      _set(SessionStatus.signedIn);
      return true;
    } on OidcException catch (e) {
      _error = e.failure == OidcFailure.cancelled ? null : "Sign-in didn't finish. Please try again.";
      await _drop(keepError: true);
      return false;
    } on ApiException catch (e) {
      _error = e.message;
      await _drop(keepError: true);
      return false;
    }
  }

  Future<void> signOut({String? message}) async {
    final idToken = _current?.idToken;
    try {
      if (_current != null) await api.post('/me/sign-out');
    } on ApiException {
      // The device still signs out locally.
    }
    await _oidc.endSession(idToken: idToken);
    await _drop();
    if (message != null) {
      _error = message;
      notifyListeners();
    }
  }

  /// Contract 1.2: make [buId] the unit this device works in. No new sign-in and no token
  /// change: the API keeps the active unit on this device's session. Throws [ApiException].
  Future<void> switchUnit(String buId) async {
    final json = await api.put('/me/active-unit', body: {'bu_id': buId});
    _me = Me.fromJson(json);
    await _tokens.saveProfile(json);
    notifyListeners();
  }

  /// Token for API calls; refreshes it first when it is about to lapse.
  Future<String?> accessToken() async {
    final t = _current;
    if (t == null) return null;
    if (!t.isExpiring(_now())) return t.accessToken;
    return (await _refresh())?.accessToken;
  }

  Future<AuthTokens?> _refresh() {
    // One refresh at a time: parallel calls share the same result.
    return _refreshing ??= () async {
      try {
        // From the saved tokens, under the lock shared with the background sender: if it has
        // refreshed meanwhile, its new tokens are used and the app's revoked ones never sent.
        final next = await refresher.fresh();
        if (next == null) {
          // No refresh token, or Keycloak answered invalid_grant: the login is gone.
          await _drop();
          return null;
        }
        _current = next;
        return _current;
      } on OidcException {
        // A network error (or the lock busy) keeps the tokens; this call fails as offline.
        throw ApiException.network();
      } finally {
        _refreshing = null;
      }
    }();
  }

  Future<void> _loadMe() async {
    final json = await api.get('/me');
    _me = Me.fromJson(json);
    _offline = false;
    await _tokens.saveProfile(json);
  }

  Future<void> _drop({bool keepError = false}) async {
    await _tokens.clear();
    _current = null;
    _me = null;
    _offline = false;
    if (!keepError) _error = null;
    _set(SessionStatus.signedOut);
  }

  void _set(SessionStatus s) {
    _status = s;
    notifyListeners();
  }
}
