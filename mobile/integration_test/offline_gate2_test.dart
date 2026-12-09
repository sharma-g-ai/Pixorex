// Proposal 0.3, test plan, Gate 2 on a real phone: a 20-scan backlog (four photos each)
// through a ten-minute AI outage, against the local API and the stub AI. The outage, and a
// worker restart in the middle of it, are driven from the computer: when this test prints
// "OQG2 SEEDED", the host fills the stub's fault switch file for ten minutes
// (429s, 503s, timeouts, network errors and hangs). On the phone: a starved photo link,
// a dropped acknowledgement and a replayed text upload. Run once per retry rule.
//
// Needs a signed-in technician, adb reverse tcp:8000, and the oq-test/synthetic images.
import 'dart:convert';
import 'dart:io';

import 'package:flutter_test/flutter_test.dart';
import 'package:integration_test/integration_test.dart';
import 'package:path/path.dart' as p;
import 'package:path_provider/path_provider.dart';
import 'package:pixorex_mobile/core/api_client.dart';
import 'package:pixorex_mobile/core/auth_tokens.dart';
import 'package:pixorex_mobile/core/device_id.dart';
import 'package:pixorex_mobile/core/oidc_client.dart';
import 'package:pixorex_mobile/core/secure_store.dart';
import 'package:pixorex_mobile/features/auth/session_controller.dart';
import 'package:pixorex_mobile/features/offline/background_sender.dart';
import 'package:pixorex_mobile/features/offline/offline_runtime.dart';
import 'package:pixorex_mobile/features/scan/capture_models.dart';
import 'package:pixorex_mobile/features/scan/location_pick.dart';
import 'package:workmanager/workmanager.dart';

import 'offline_gate1_test.dart' show GateNet;

const rule = String.fromEnvironment('RULE', defaultValue: 'hold');

void say(String step, Object? data) {
  // ignore: avoid_print
  print('OQG2 $step ${jsonEncode(data)}');
}

void main() {
  IntegrationTestWidgetsFlutterBinding.ensureInitialized();

  testWidgets('Gate 2 ($rule): 20 scans through a ten-minute outage', (tester) async {
    await Workmanager().initialize(offlineCallbackDispatcher);
    await Workmanager().cancelAll();
    backgroundSendEnabled = false;

    const store = PlatformSecureStore();
    final net = GateNet();
    final session = SessionController(oidc: AppAuthOidcClient(), tokens: TokenStore(store));
    final api = ApiClient(http: net, deviceId: DeviceIdStore(store), accessToken: session.accessToken);
    session.api = api;
    final runtime = await OfflineRuntime.open(secure: store, api: api);
    await session.restore();
    expect(session.status, SessionStatus.signedIn);
    final buId = session.me!.activeBuId!;
    final userId = session.me!.userId;
    // Scans left by an earlier interrupted run are sent first, on a normal link, and reported.
    final left = [for (final c in await runtime.store.open(userId)) c.localId];
    if (left.isNotEmpty) {
      for (var i = 0; i < 20 && await runtime.store.countOpen(userId) > 0; i++) {
        await runtime.sender('app').run(userId);
      }
      say('LEFTOVERS', {
        'sent': left.length,
        'scan_ids': [for (final id in left) (await runtime.store.capture(id))?.scanId],
        'open_after': await runtime.store.countOpen(userId),
      });
    }
    expect(await runtime.store.countOpen(userId), 0, reason: 'start from an empty queue');

    final type = (await runtime.types(buId))!.types.firstWhere((t) => t.name == 'Air Compressor');
    final tree = LocationTree.fromJson(await api.get('/business-units/$buId/locations/published'));
    var pick = LocationPick.start(tree);
    while (!pick.isComplete) {
      pick = pick.choose(pick.optionsAt(pick.nextLevel!).first);
    }
    final ext = (await getExternalStorageDirectory())!;
    final images = (Directory(p.join(ext.path, 'oq-test', 'synthetic'))
            .listSync(recursive: true)
            .whereType<File>()
            .where((f) => f.path.endsWith('.jpg'))
            .toList()
          ..sort((a, b) => a.path.compareTo(b.path)))
        .take(80)
        .toList();
    expect(images.length, 80);

    // 20 scans of four photos, captured offline.
    net.mode = 'offline';
    final started = DateTime.now();
    for (var s = 0; s < 20; s++) {
      final c = await runtime.capture.start(
          userId: userId,
          buId: buId,
          type: type,
          locationNodeId: pick.nodeIds.last,
          locationPath: pick.chain.map((n) => n.name).join(' / '));
      for (var n = 1; n <= 4; n++) {
        final check = await runtime.capture.addPhoto(c.localId, n, await images[s * 4 + n - 1].readAsBytes());
        if (check.warnings.isNotEmpty) await runtime.capture.keepPhoto(c.localId, n, 'other');
      }
      await runtime.capture.confirmType(c.localId);
      await runtime.capture.seal(c.localId);
    }
    final open = await runtime.store.open(userId);
    say('SEEDED', {
      'scans': open.length,
      'capture_ids': open.map((c) => c.localId).toSet().length,
      'photos': [for (final c in open) (await runtime.store.photos(c.localId)).length].fold(0, (a, b) => a + b),
      'capture_s': DateTime.now().difference(started).inSeconds,
    });
    await Future<void>.delayed(const Duration(seconds: 10)); // the host starts the outage

    // Online: starved photo link, one dropped acknowledgement, one replayed text upload.
    net
      ..mode = 'online'
      ..loseOnce.add('/ocr-extract')
      ..photoDelay = const Duration(seconds: 8);
    final sender = runtime.sender('app');
    final online = DateTime.now();
    var replayed = <String, Object?>{};
    final runs = <String>[];
    while (await runtime.store.countOpen(userId) > 0 && DateTime.now().difference(online).inMinutes < 30) {
      final r = await sender.run(userId);
      runs.add(r.stop.name);
      if (replayed.isEmpty) {
        final first = (await runtime.store.all(userId)).where((c) => c.textReceived && c.sealedText != null).firstOrNull;
        if (first != null) {
          final again = await runtime.api.sendText(first.scanId!, first.sealedText!);
          final receipts = await api.get('/scans/${first.scanId}/receipts');
          replayed = {
            'scan': first.scanId,
            'same_text_sha': again.sealedSha256 == (receipts['text'] as Map)['sealed_sha256'],
          };
        }
      }
      if (r.stop.name != 'finished') await Future<void>.delayed(const Duration(seconds: 5));
    }
    final sent = await runtime.store.all(userId);
    final ids = [for (final c in sent.where((c) => c.createdAt.isAfter(started))) c.scanId];
    say('UPLOADED', {
      'minutes': DateTime.now().difference(online).inSeconds / 60,
      'runs': runs.length,
      'open_left': await runtime.store.countOpen(userId),
      'lost': net.log.where((l) => l.startsWith('LOST')).toList(),
      'replayed_text': replayed,
      'scan_ids': ids,
    });
    expect(await runtime.store.countOpen(userId), 0);

    // The server finishes on its own (hold) or ends the attempts (deadline).
    final waitStart = DateTime.now();
    final status = <String, String>{};
    while (DateTime.now().difference(waitStart).inMinutes < 25) {
      for (final id in ids) {
        final s = await api.get('/scans/$id');
        status[id!] = s['processing_status'] as String;
      }
      if (status.values.every((v) => v != 'extracting')) break;
      await Future<void>.delayed(const Duration(seconds: 20));
    }
    final counts = <String, int>{};
    for (final v in status.values) {
      counts[v] = (counts[v] ?? 0) + 1;
    }
    say('SETTLED', {'after_upload_min': DateTime.now().difference(waitStart).inSeconds / 60, 'status': counts});
    backgroundSendEnabled = true;
  }, timeout: const Timeout(Duration(minutes: 70)));
}
