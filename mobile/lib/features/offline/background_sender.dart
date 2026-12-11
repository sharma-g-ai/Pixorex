/// WorkManager task that sends the offline queue while the app is closed (Android).
///
/// Tokens: the task refreshes an expired access token itself, from the saved tokens and under
/// the refresh lock it shares with the app (the queue's lease table), so the two never send the
/// same refresh token (Keycloak revokes each after one use). No internet: the task stops and the
/// tokens are kept. Keycloak rejects the login: the tokens are cleared and the queue waits for
/// sign-in. A0 code (CONSTITUTION 5).
library;

import 'dart:typed_data';

import 'package:http/http.dart' as http;
import 'package:workmanager/workmanager.dart';

import '../../core/api_client.dart';
import '../../core/auth_tokens.dart';
import '../../core/device_id.dart';
import '../../core/oidc_client.dart';
import '../../core/secure_store.dart';
import '../../core/token_refresher.dart';
import 'ocr_reader.dart';
import 'offline_runtime.dart';
import 'sender.dart';

const sendTaskName = 'pixorex.offline.send';

/// Off only in on-device tests that simulate the network inside the app: the WorkManager task
/// uses the phone's real connection and would send behind the test's back.
bool backgroundSendEnabled = true;
const _periodicName = 'pixorex.offline.send.periodic';
const _kickName = 'pixorex.offline.send.now';

@pragma('vm:entry-point')
void offlineCallbackDispatcher() {
  Workmanager().executeTask((task, input) async {
    if (task != sendTaskName) return true;
    final report = await sendInBackground();
    // A retry only for a server problem; offline and sign-in wait for the next trigger.
    return report?.stop != SendStop.serverTrouble;
  });
}

/// Registers the periodic send (every 15 minutes, the Android minimum, when connected).
Future<void> scheduleBackgroundSend() async {
  if (!backgroundSendEnabled) return;
  await Workmanager().initialize(offlineCallbackDispatcher);
  await Workmanager().registerPeriodicTask(
    _periodicName,
    sendTaskName,
    frequency: const Duration(minutes: 15),
    constraints: Constraints(networkType: NetworkType.connected),
    existingWorkPolicy: ExistingPeriodicWorkPolicy.keep,
  );
}

/// Asks for one send as soon as the phone is connected (after sealing a scan).
Future<void> kickBackgroundSend() async {
  if (!backgroundSendEnabled) return;
  await Workmanager().registerOneOffTask(
      _kickName,
      sendTaskName,
      constraints: Constraints(networkType: NetworkType.connected),
      existingWorkPolicy: ExistingWorkPolicy.keep,
    );
}

Future<SendReport?> sendInBackground({SecureStore secure = const PlatformSecureStore()}) async {
  final tokens = TokenStore(secure);
  if (await tokens.load() == null) return null; // never signed in, or signed out
  late final TokenRefresher refresher;
  final runtime = await OfflineRuntime.open(
    secure: secure,
    reader: _NoReader(),
    sharedDb: false, // its own connection: closing it below must not close the app's
    api: ApiClient(
      http: http.Client(),
      deviceId: DeviceIdStore(secure),
      accessToken: () => refresher.accessToken(),
    ),
  );
  refresher = TokenRefresher(
    oidc: AppAuthOidcClient(),
    tokens: tokens,
    lock: runtime.store.refreshLock('background'),
  );
  try {
    final userId = await runtime.rememberedUser();
    if (userId == null) return null;
    return await runtime.sender('background').run(userId);
  } finally {
    await runtime.close();
  }
}

/// The background task only sends; it never reads photos.
class _NoReader implements TextReader {
  @override
  Future<RawOcr> read(Uint8List jpeg) => throw UnsupportedError('no OCR in the background');
  @override
  Future<void> close() async {}
}
