// Offline launch (proposal 0.3, "On launch, even with no connection, the app opens signed in
// from its cached profile and tokens; tokens are deleted only when Keycloak answers
// invalid_grant, never on a network error"). Tests only: the code they check is A0.
import 'dart:convert';

import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:pixorex_mobile/core/api_client.dart';
import 'package:pixorex_mobile/core/api_exception.dart';
import 'package:pixorex_mobile/core/auth_tokens.dart';
import 'package:pixorex_mobile/core/device_id.dart';
import 'package:pixorex_mobile/core/oidc_client.dart';
import 'package:pixorex_mobile/core/secure_store.dart';
import 'package:pixorex_mobile/features/auth/session_controller.dart';

class _Oidc implements OidcClient {
  OidcException? refreshFails;
  int refreshes = 0;

  @override
  Future<AuthTokens> signIn({String? loginHint}) async => AuthTokens(
      accessToken: 'access-1',
      refreshToken: 'refresh-1',
      idToken: 'id-1',
      expiresAt: DateTime.now().add(const Duration(hours: 1)));

  @override
  Future<AuthTokens> refresh(String refreshToken) async {
    refreshes++;
    if (refreshFails != null) throw refreshFails!;
    return AuthTokens(
        accessToken: 'access-2',
        refreshToken: 'refresh-2',
        expiresAt: DateTime.now().add(const Duration(hours: 1)));
  }

  @override
  Future<void> endSession({String? idToken}) async {}
}

Map<String, dynamic> _me() => {
      'user_id': 'u1',
      'full_name': 'Jorge Martinez',
      'email': 'j.martinez@example.com',
      'status': 'active',
      'tenant_name': 'PPG',
      'active_bu_id': 'b1',
      'last_bu_id': null,
      'units': [
        {'bu_id': 'b1', 'name': 'Plant 04', 'role': 'field_technician', 'is_primary': true},
      ],
    };

class _Rig {
  _Rig() {
    session = SessionController(oidc: oidc, tokens: TokenStore(mem));
    session.api = ApiClient(
      http: MockClient((r) async {
        if (!online) throw http.ClientException('no network');
        return http.Response(jsonEncode(_me()), 200, headers: {'content-type': 'application/json'});
      }),
      deviceId: DeviceIdStore(mem),
      accessToken: session.accessToken,
      baseUrl: 'http://api.test/api/v1',
    );
  }

  final mem = MemorySecureStore();
  final oidc = _Oidc();
  var online = true;
  late final SessionController session;

  /// Signs in online, so the tokens and the profile are saved; then the access token expires.
  Future<void> signedInEarlier({bool expired = true}) async {
    await session.signIn();
    if (expired) {
      final t = AuthTokens.fromJson(jsonDecode(mem.values['auth_tokens']!) as Map<String, dynamic>);
      await TokenStore(mem).save(AuthTokens(
          accessToken: t.accessToken,
          refreshToken: t.refreshToken,
          idToken: t.idToken,
          expiresAt: DateTime.now().subtract(const Duration(minutes: 1))));
    }
  }

  /// A new launch of the app on the same phone.
  SessionController relaunch() {
    final next = SessionController(oidc: oidc, tokens: TokenStore(mem));
    next.api = ApiClient(
      http: MockClient((r) async {
        if (!online) throw http.ClientException('no network');
        return http.Response(jsonEncode(_me()), 200, headers: {'content-type': 'application/json'});
      }),
      deviceId: DeviceIdStore(mem),
      accessToken: next.accessToken,
      baseUrl: 'http://api.test/api/v1',
    );
    return next;
  }
}

final _offline = OidcException(OidcFailure.failed, 'Network error');
final _rejected = OidcException(OidcFailure.rejected, 'invalid_grant: Token is not active');

void main() {
  test('GIVEN a saved login WHEN the app opens offline THEN it is signed in from the cache, tokens kept',
      () async {
    final rig = _Rig();
    await rig.signedInEarlier();
    rig
      ..online = false
      ..oidc.refreshFails = _offline;

    final s = rig.relaunch();
    await s.restore();

    expect(s.status, SessionStatus.signedIn);
    expect(s.me?.userId, 'u1');
    expect(s.me?.activeBuId, 'b1');
    expect(s.offline, isTrue, reason: 'the profile is from the cache, not confirmed by /me');
    expect(rig.mem.values['auth_tokens'], isNotNull, reason: 'a network error never deletes tokens');
  });

  test('GIVEN a still-valid token WHEN the app opens offline THEN no refresh is tried', () async {
    final rig = _Rig();
    await rig.signedInEarlier(expired: false);
    rig.online = false;

    final s = rig.relaunch();
    await s.restore();

    expect(s.status, SessionStatus.signedIn);
    expect(rig.oidc.refreshes, 0);
  });

  test('GIVEN Keycloak answers invalid_grant WHEN the app opens THEN it signs out and forgets the login',
      () async {
    final rig = _Rig();
    await rig.signedInEarlier();
    rig.oidc.refreshFails = _rejected;

    final s = rig.relaunch();
    await s.restore();

    expect(s.status, SessionStatus.signedOut);
    expect(rig.mem.values['auth_tokens'], isNull);
    expect(rig.mem.values['auth_profile'], isNull);
  });

  test('GIVEN tokens but no cached profile WHEN the app opens offline THEN signed out, tokens kept',
      () async {
    final rig = _Rig();
    await rig.signedInEarlier();
    rig.mem.values.remove('auth_profile'); // a login saved before the profile cache existed
    rig
      ..online = false
      ..oidc.refreshFails = _offline;

    final s = rig.relaunch();
    await s.restore();

    expect(s.status, SessionStatus.signedOut);
    expect(rig.mem.values['auth_tokens'], isNotNull, reason: 'the next launch online still works');
  });

  test('GIVEN signed in offline WHEN the network is back THEN the next call refreshes and confirms the profile',
      () async {
    final rig = _Rig();
    await rig.signedInEarlier();
    rig
      ..online = false
      ..oidc.refreshFails = _offline;
    final s = rig.relaunch();
    await s.restore();

    rig
      ..online = true
      ..oidc.refreshFails = null;
    expect(await s.accessToken(), 'access-2');
    await s.confirmProfile();

    expect(s.offline, isFalse);
    expect(s.status, SessionStatus.signedIn);
    final saved = jsonDecode(rig.mem.values['auth_tokens']!) as Map<String, dynamic>;
    expect(saved['refresh_token'], 'refresh-2', reason: 'the new refresh token is saved');
  });

  test('GIVEN signed in WHEN a refresh fails on the network THEN the call fails as offline and the session stays',
      () async {
    final rig = _Rig();
    await rig.signedInEarlier();
    final s = rig.relaunch();
    await s.restore();
    expect(s.status, SessionStatus.signedIn);

    // The token lapses again and the network drops.
    await rig.signedInEarlier();
    final again = rig.relaunch();
    rig
      ..online = false
      ..oidc.refreshFails = _offline;
    await again.restore();
    await expectLater(again.api.get('/me'), throwsA(isA<ApiException>().having((e) => e.isNetwork, 'isNetwork', true)));
    expect(again.status, SessionStatus.signedIn);
    expect(rig.mem.values['auth_tokens'], isNotNull);
  });

  test('sign-in caches the profile; sign-out deletes it with the tokens', () async {
    final rig = _Rig();
    await rig.session.signIn();
    expect(rig.mem.values['auth_profile'], isNotNull);

    await rig.session.signOut();
    expect(rig.mem.values['auth_profile'], isNull);
    expect(rig.mem.values['auth_tokens'], isNull);
  });
}
