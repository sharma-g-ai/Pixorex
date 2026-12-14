import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:http/http.dart' as http;
import 'package:provider/provider.dart';

import 'app.dart';
import 'core/api_client.dart';
import 'core/auth_tokens.dart';
import 'core/device_id.dart';
import 'core/oidc_client.dart';
import 'core/config.dart';
import 'core/secure_store.dart';
import 'features/offline/background_sender.dart';
import 'features/offline/offline_runtime.dart';
import 'features/offline/offline_sync.dart';
import 'features/auth/invite_repository.dart';
import 'features/auth/session_controller.dart';
import 'features/scan/photo_leftovers.dart';

Future<void> main() async {
  WidgetsFlutterBinding.ensureInitialized();
  SystemChrome.setPreferredOrientations([DeviceOrientation.portraitUp]);
  // Plain photo copies left in the cache by earlier versions, or by a crash mid-photo.
  unawaited(PhotoLeftovers().clear());

  const store = PlatformSecureStore();
  final session = SessionController(oidc: AppAuthOidcClient(), tokens: TokenStore(store));
  final api = ApiClient(
    http: http.Client(),
    deviceId: DeviceIdStore(store),
    accessToken: session.accessToken,
  );
  session.api = api;

  // Offline capture pilot: the encrypted queue, sent by the app and by WorkManager.
  OfflineSync? offline;
  if (AppConfig.offlineQueue) {
    try {
      final runtime = await OfflineRuntime.open(secure: store, api: api);
      // From here the app and the background sender refresh tokens one at a time.
      session.refresher.lock = runtime.store.refreshLock('app');
      offline = OfflineSync(runtime)..start();
      await scheduleBackgroundSend();
    } catch (e) {
      debugPrint('Offline queue unavailable, capture stays online-only: $e');
    }
  }

  runApp(
    ChangeNotifierProvider<SessionController>.value(
      value: session,
      child: PixorexApp(invites: InviteRepository(api), linkSource: AppLinksSource(), offline: offline),
    ),
  );
}
