// Token refresh shared by the app and the background sender (proposal 0.3: the queue sends on
// its own when the signal comes back, also with the app closed). Keycloak here rotates refresh
// tokens (revokeRefreshToken, reuse 0): each one works once, so two refreshes with the same
// token would get one of them invalid_grant and sign the user out for nothing.
// Tests only: the code they check is A0.
import 'dart:async';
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
import 'package:pixorex_mobile/core/token_refresher.dart';
import 'package:pixorex_mobile/features/auth/session_controller.dart';
import 'package:pixorex_mobile/features/offline/draft_store.dart';
import 'package:sqflite_common_ffi/sqflite_ffi.dart';

/// Keycloak with refresh-token rotation: a refresh token works once, then it is revoked.
class _Keycloak implements OidcClient {
  _Keycloak(this.now);
  final DateTime Function() now;
  final valid = <String>{};
  final used = <String>[];
  var _n = 0;
  Duration delay = Duration.zero;
  OidcFailure? down;

  /// Runs inside a refresh, before Keycloak answers (to stage a race).
  Future<void> Function()? during;

  AuthTokens _issue() {
    _n++;
    valid.add('refresh-$_n');
    return AuthTokens(
        accessToken: 'access-$_n',
        refreshToken: 'refresh-$_n',
        idToken: 'id-$_n',
        expiresAt: now().add(const Duration(minutes: 5)));
  }

  @override
  Future<AuthTokens> signIn({String? loginHint}) async => _issue();

  @override
  Future<AuthTokens> refresh(String refreshToken) async {
    used.add(refreshToken);
    await Future<void>.delayed(delay);
    if (during != null) await during!();
    if (down != null) throw OidcException(down!, 'Network error');
    if (!valid.remove(refreshToken)) throw OidcException(OidcFailure.rejected, 'invalid_grant: Token is not active');
    return _issue();
  }

  @override
  Future<void> endSession({String? idToken}) async {}
}

/// SQLite's "database is locked": the other connection (app or WorkManager) is writing.
class _Locked extends DatabaseException {
  _Locked() : super('database is locked (code 5)');
  @override
  int? getResultCode() => 5;
  @override
  Object? get result => null;
}

/// The queue's store while the other connection keeps the database busy for [busyFor] tries.
class _BusyStore extends DraftStore {
  _BusyStore(super.db, this.busyFor);
  int busyFor;
  int tries = 0;

  @override
  Future<bool> takeLease(String owner, Duration ttl, {String name = 'sender'}) {
    tries++;
    if (busyFor-- > 0) throw _Locked();
    return super.takeLease(owner, ttl, name: name);
  }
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
    kc = _Keycloak(() => clock);
  }

  var clock = DateTime.utc(2026, 12, 9, 9);
  final mem = MemorySecureStore();
  late final _Keycloak kc;
  late final DraftStore queue;

  TokenStore get tokens => TokenStore(mem);
  Future<AuthTokens?> stored() => tokens.load();

  Future<void> openQueue() async {
    sqfliteFfiInit();
    // Its own database per test (not shared), so no lease outlives a test.
    queue = DraftStore(
        await databaseFactoryFfi.openDatabase(inMemoryDatabasePath, options: offlineDatabaseOptions(shared: false)));
  }

  /// The background sender's refresher: its own instance, as in the WorkManager isolate.
  TokenRefresher background() => TokenRefresher(
      oidc: kc,
      tokens: tokens,
      lock: queue.refreshLock('background', poll: const Duration(milliseconds: 5)),
      clock: () => clock);

  /// Saves a login as if the user had signed in (refresh-1 valid at Keycloak).
  Future<void> savedLogin() async {
    await tokens.save(await kc.signIn());
    await tokens.saveProfile(_me());
  }

  final requests = <String?>[];

  /// The app, as main.dart builds it, with the queue's lock.
  SessionController app() {
    final s = SessionController(oidc: kc, tokens: tokens, clock: () => clock);
    s.refresher.lock = queue.refreshLock('app', poll: const Duration(milliseconds: 5));
    s.api = ApiClient(
      http: MockClient((r) async {
        requests.add(r.headers['authorization']);
        return http.Response(jsonEncode(_me()), 200, headers: {'content-type': 'application/json'});
      }),
      deviceId: DeviceIdStore(mem),
      accessToken: s.accessToken,
      baseUrl: 'http://api.test/api/v1',
    );
    return s;
  }
}

void main() {
  late _Rig rig;
  setUp(() async {
    rig = _Rig();
    await rig.openQueue();
  });
  tearDown(() => rig.queue.db.close());

  group('TokenRefresher', () {
    test('GIVEN a token still valid WHEN asked THEN it is used as is, Keycloak not called', () async {
      await rig.savedLogin();

      expect(await rig.background().accessToken(), 'access-1');
      expect(rig.kc.used, isEmpty);
    });

    test('GIVEN the access token expired WHEN asked THEN it refreshes once and saves the new tokens',
        () async {
      await rig.savedLogin();
      rig.clock = rig.clock.add(const Duration(hours: 1));

      expect(await rig.background().accessToken(), 'access-2');
      expect(rig.kc.used, ['refresh-1']);
      expect((await rig.stored())!.refreshToken, 'refresh-2', reason: 'the rotated token is kept');
    });

    test('GIVEN the app and the background both need a token WHEN they refresh at the same moment '
        'THEN Keycloak is called once, both get the new token, nobody is signed out', () async {
      await rig.savedLogin();
      rig.clock = rig.clock.add(const Duration(hours: 1));
      rig.kc.delay = const Duration(milliseconds: 50);
      final app = TokenRefresher(
          oidc: rig.kc,
          tokens: rig.tokens,
          lock: rig.queue.refreshLock('app', poll: const Duration(milliseconds: 5)),
          clock: () => rig.clock);

      final both = await Future.wait([app.accessToken(), rig.background().accessToken()]);

      expect(both, ['access-2', 'access-2']);
      expect(rig.kc.used, ['refresh-1'], reason: 'a used refresh token is never sent again');
      expect(await rig.stored(), isNotNull);
    });

    test('GIVEN no internet WHEN refreshing THEN it fails as offline and the tokens are kept', () async {
      await rig.savedLogin();
      rig.clock = rig.clock.add(const Duration(hours: 1));
      rig.kc.down = OidcFailure.failed;

      await expectLater(rig.background().accessToken(),
          throwsA(isA<ApiException>().having((e) => e.isNetwork, 'isNetwork', isTrue)));
      expect((await rig.stored())!.refreshToken, 'refresh-1');
      expect(await rig.tokens.loadProfile(), isNotNull);
    });

    test('GIVEN Keycloak rejects the refresh token WHEN refreshing THEN the login is cleared and '
        'there is no token (the queue waits for sign-in)', () async {
      await rig.savedLogin();
      rig.clock = rig.clock.add(const Duration(hours: 1));
      rig.kc.valid.clear(); // revoked, e.g. the session ended at Keycloak

      expect(await rig.background().accessToken(), isNull);
      expect(await rig.stored(), isNull);
      expect(await rig.tokens.loadProfile(), isNull);
    });

    test('GIVEN invalid_grant only because the other side refreshed first (lock taken over) '
        'WHEN refreshing THEN the newer saved tokens are used and nothing is cleared', () async {
      await rig.savedLogin();
      rig.clock = rig.clock.add(const Duration(hours: 1));
      rig.kc.during = () async {
        // The app refreshes refresh-1 first and saves refresh-2 while this call is in flight.
        rig.kc.during = null;
        rig.kc.valid.remove('refresh-1');
        await rig.tokens.save(AuthTokens(
            accessToken: 'access-app',
            refreshToken: 'refresh-app',
            expiresAt: rig.clock.add(const Duration(minutes: 5))));
      };

      expect(await rig.background().accessToken(), 'access-app');
      expect((await rig.stored())!.refreshToken, 'refresh-app');
    });

    test('GIVEN the other side holds the refresh lock too long WHEN asked THEN it gives up as offline, '
        'tokens untouched', () async {
      await rig.savedLogin();
      rig.clock = rig.clock.add(const Duration(hours: 1));
      expect(await rig.queue.takeLease('app-stuck', const Duration(minutes: 1), name: refreshLeaseName), isTrue);
      final r = TokenRefresher(
          oidc: rig.kc,
          tokens: rig.tokens,
          lock: rig.queue.refreshLock('background',
              poll: const Duration(milliseconds: 5), wait: const Duration(milliseconds: 50)),
          clock: () => rig.clock);

      await expectLater(r.accessToken(), throwsA(isA<ApiException>().having((e) => e.isNetwork, 'isNetwork', isTrue)));
      expect(rig.kc.used, isEmpty);
      expect((await rig.stored())!.refreshToken, 'refresh-1');
    });
  });

  group('the refresh lock', () {
    test('GIVEN the app holds it WHEN the background asks THEN it waits and runs after', () async {
      final order = <String>[];
      final gate = Completer<void>();
      final app = rig.queue.refreshLock('app', poll: const Duration(milliseconds: 5));
      final bg = rig.queue.refreshLock('background', poll: const Duration(milliseconds: 5));

      final first = app.hold(() async {
        order.add('app in');
        await gate.future;
        order.add('app out');
      });
      await Future<void>.delayed(const Duration(milliseconds: 20));
      final second = bg.hold(() async => order.add('background'));
      await Future<void>.delayed(const Duration(milliseconds: 30));
      expect(order, ['app in'], reason: 'the background waits while the app refreshes');
      gate.complete();
      await Future.wait([first, second]);

      expect(order, ['app in', 'app out', 'background']);
    });

    test('GIVEN the database is busy for a moment (the other side is writing) WHEN taking the lock '
        'THEN it tries again and gets it', () async {
      final busy = _BusyStore(rig.queue.db, 3);
      final lock = busy.refreshLock('app', poll: const Duration(milliseconds: 5));

      expect(await lock.hold(() async => 'ran'), 'ran');
      expect(busy.tries, 4);
    });

    test('GIVEN the database stays busy WHEN taking the lock THEN it gives up as offline, not with a '
        'database error', () async {
      final busy = _BusyStore(rig.queue.db, 1 << 30);
      final lock = busy.refreshLock('app',
          poll: const Duration(milliseconds: 5), wait: const Duration(milliseconds: 50));

      await expectLater(lock.hold(() async => 'ran'),
          throwsA(isA<OidcException>().having((e) => e.failure, 'failure', OidcFailure.failed)));
    });

    test('GIVEN the body throws WHEN held THEN the lock is released', () async {
      final app = rig.queue.refreshLock('app', poll: const Duration(milliseconds: 5));
      await expectLater(app.hold<void>(() async => throw StateError('x')), throwsStateError);

      expect(await rig.queue.takeLease('someone', const Duration(minutes: 1), name: refreshLeaseName), isTrue);
    });
  });

  group('the app', () {
    test('GIVEN the database stays busy at launch and the token expired WHEN the app opens '
        'THEN it opens signed in from the saved profile, not stuck on Loading', () async {
      await rig.savedLogin();
      rig.clock = rig.clock.add(const Duration(hours: 1));
      final busy = _BusyStore(rig.queue.db, 1 << 30);
      final app = rig.app()
        ..refresher.lock = busy.refreshLock('app',
            poll: const Duration(milliseconds: 5), wait: const Duration(milliseconds: 50));

      await app.restore();

      expect(app.status, SessionStatus.signedIn);
      expect(app.offline, isTrue, reason: 'confirmed with the server on the next resume');
      expect((await rig.stored())!.refreshToken, 'refresh-1', reason: 'tokens kept');
    });


    test('GIVEN the background refreshed while the app was in memory (its refresh token is now revoked) '
        'WHEN the app needs a token THEN it uses the saved new one and stays signed in', () async {
      final app = rig.app();
      await app.signIn(); // refresh-1, kept in the app's memory
      rig.clock = rig.clock.add(const Duration(hours: 1));
      expect(await rig.background().accessToken(), 'access-2'); // refresh-1 is now revoked

      await app.confirmProfile();

      expect(app.status, SessionStatus.signedIn);
      expect(rig.requests.last, 'Bearer access-2');
      expect(rig.kc.used, ['refresh-1'], reason: 'the app never sends the revoked refresh-1');
    });

    test('GIVEN the app refreshed WHEN the background runs next THEN it uses the app\'s new token', () async {
      final app = rig.app();
      await app.signIn();
      rig.clock = rig.clock.add(const Duration(hours: 1));
      await app.confirmProfile(); // the app refreshes: refresh-2

      expect(await rig.background().accessToken(), 'access-2');
      expect(rig.kc.used, ['refresh-1']);
    });

    test('GIVEN Keycloak rejects WHEN the app refreshes THEN it signs out as before', () async {
      final app = rig.app();
      await app.signIn();
      rig.clock = rig.clock.add(const Duration(hours: 1));
      rig.kc.valid.clear();

      await expectLater(app.confirmProfile(), throwsA(isA<ApiException>()));

      expect(app.status, SessionStatus.signedOut);
      expect(await rig.stored(), isNull);
    });
  });
}
