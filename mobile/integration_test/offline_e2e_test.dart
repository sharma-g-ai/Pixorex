// Offline capture pilot, end to end on a real phone against the local stack (stub AI):
// the real app screens (New scan → photos → location → Submit), the real offline queue,
// ML Kit, SQLCipher and the API, with the connection switched inside the app:
// offline capture, a captive Wi-Fi portal, a cut in the middle of a send, then back online.
//
// Needs: a signed-in technician on the phone (kept by --no-uninstall), adb reverse tcp:8000,
// and the three test images in the app's external folder, oq-test/e2e/{1,2,3}.jpg.
import 'dart:async';
import 'dart:convert';
import 'dart:io';
import 'dart:typed_data';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:integration_test/integration_test.dart';
import 'package:path/path.dart' as p;
import 'package:path_provider/path_provider.dart';
import 'package:pixorex_mobile/app.dart';
import 'package:pixorex_mobile/core/api_client.dart';
import 'package:pixorex_mobile/core/auth_tokens.dart';
import 'package:pixorex_mobile/core/device_id.dart';
import 'package:pixorex_mobile/core/oidc_client.dart';
import 'package:pixorex_mobile/core/secure_store.dart';
import 'package:pixorex_mobile/features/auth/invite_repository.dart';
import 'package:pixorex_mobile/features/auth/session_controller.dart';
import 'package:pixorex_mobile/features/offline/background_sender.dart';
import 'package:pixorex_mobile/features/offline/offline_models.dart';
import 'package:pixorex_mobile/features/offline/offline_runtime.dart';
import 'package:pixorex_mobile/features/offline/offline_sync.dart';
import 'package:pixorex_mobile/features/offline/sender.dart';
import 'package:pixorex_mobile/features/scan/capture_models.dart';
import 'package:pixorex_mobile/features/scan/location_pick.dart';
import 'package:pixorex_mobile/features/scan/photo_source.dart';
import 'package:provider/provider.dart';
import 'package:workmanager/workmanager.dart';

/// The phone's connection, switchable inside the app.
class NetSwitch extends http.BaseClient {
  final _inner = http.Client();
  String mode = 'online'; // online | offline | captive

  /// After a response for a path containing this, the connection drops.
  String? cutAfter;
  final log = <String>[];

  @override
  Future<http.StreamedResponse> send(http.BaseRequest request) async {
    if (mode == 'offline') throw http.ClientException('no network (test)');
    if (mode == 'captive') {
      log.add('captive ${request.method} ${request.url.path}');
      return http.StreamedResponse(Stream.value(utf8.encode('<html>Sign in to Wi-Fi</html>')), 200,
          headers: {'content-type': 'text/html'});
    }
    final response = await _inner.send(request);
    log.add('${request.method} ${request.url.path} ${response.statusCode}');
    if (cutAfter != null && request.url.path.contains(cutAfter!)) {
      mode = 'offline';
      cutAfter = null;
    }
    return response;
  }
}

/// Test photos only: the phone's gallery is never opened.
class FilePhotoSource implements PhotoSource {
  FilePhotoSource(this.next);
  final Future<Uint8List?> Function() next;
  @override
  Widget viewfinder({required String hint}) => const ColoredBox(color: Colors.black);
  @override
  Future<Uint8List?> shutter() => next();
  @override
  Future<Uint8List?> gallery() => next();
  @override
  Future<Uint8List?> systemCamera() => next();
  @override
  Future<void> dispose() async {}
}

class _NoLinks implements LinkSource {
  @override
  Future<Uri?> initialLink() async => null;
  @override
  Stream<Uri> get links => const Stream.empty();
}

void report(String what, Object? data) {
  // ignore: avoid_print
  print('OQE2E ${jsonEncode({'step': what, 'data': data})}');
}

Future<void> waitFor(WidgetTester tester, Finder f, {Duration timeout = const Duration(seconds: 40)}) async {
  final end = DateTime.now().add(timeout);
  while (DateTime.now().isBefore(end)) {
    await tester.pump(const Duration(milliseconds: 100));
    if (f.evaluate().isNotEmpty) return;
    await Future<void>.delayed(const Duration(milliseconds: 150));
  }
  throw TestFailure('timed out waiting for $f');
}

Future<void> tapWhenReady(WidgetTester tester, Finder f) async {
  await waitFor(tester, f);
  await tester.tap(f.first);
  await tester.pump(const Duration(milliseconds: 300));
}

void main() {
  IntegrationTestWidgetsFlutterBinding.ensureInitialized();

  testWidgets('offline capture through the app, then captive portal, cut mid-send, and back online',
      (tester) async {
    // No WorkManager send during the test: only the app's sender, on the switched connection.
    await Workmanager().initialize(offlineCallbackDispatcher);
    await Workmanager().cancelAll();
    backgroundSendEnabled = false;

    const store = PlatformSecureStore();
    final net = NetSwitch();
    final session = SessionController(oidc: AppAuthOidcClient(), tokens: TokenStore(store));
    final api = ApiClient(http: net, deviceId: DeviceIdStore(store), accessToken: session.accessToken);
    session.api = api;
    final runtime = await OfflineRuntime.open(secure: store, api: api);
    final sync = OfflineSync(runtime, networkChanges: const Stream.empty(), every: const Duration(hours: 1))
      ..start();

    await session.restore();
    expect(session.status, SessionStatus.signedIn, reason: 'sign in on the phone first');
    final me = session.me!;
    final buId = me.activeBuId!;
    final userId = me.userId;
    report('signed-in', {'bu': buId});
    expect(await runtime.store.countOpen(userId), 0, reason: 'start from an empty queue');

    // The location the technician used last, so Confirm location opens complete.
    final tree = LocationTree.fromJson(await api.get('/business-units/$buId/locations/published'));
    var pick = LocationPick.start(tree);
    while (!pick.isComplete) {
      pick = pick.choose(pick.optionsAt(pick.nextLevel!).first);
    }
    await LastLocationStore(store, userId: userId).save(buId, pick.nodeIds, DateTime.now());

    final ext = (await getExternalStorageDirectory())!;
    final images = [for (final n in ['1', '2', '3']) File(p.join(ext.path, 'oq-test', 'e2e', '$n.jpg'))];
    var shot = 0;
    final source = FilePhotoSource(() async => images[shot++].readAsBytes());

    await tester.pumpWidget(ChangeNotifierProvider<SessionController>.value(
      value: session,
      child: PixorexApp(
        invites: InviteRepository(api),
        linkSource: _NoLinks(),
        photoSource: () => source,
        store: store,
        offline: sync,
      ),
    ));
    await waitFor(tester, find.byTooltip('New scan'));
    // Types and locations are cached at sign-in; now the phone loses its connection.
    await Future<void>.delayed(const Duration(seconds: 2));
    net.mode = 'offline';
    report('offline', null);

    Future<void> saveScan({required bool unreadable}) async {
      await tapWhenReady(tester, find.text('Gallery'));
      await tapWhenReady(tester, find.textContaining('Next ·'));
      await tapWhenReady(tester, find.text('Submit scan'));
      await tapWhenReady(tester, find.text('Yes, save scan'));
      if (unreadable) {
        await tapWhenReady(tester, find.text("I can't get closer"));
        await tapWhenReady(tester, find.text('Keep as unreadable'));
        await waitFor(tester, find.textContaining('Saved as unreadable'));
      } else {
        await waitFor(tester, find.textContaining('Saved on this phone'));
      }
      await tester.pump(const Duration(seconds: 5)); // the snack bar goes away
    }

    // 1: synthetic compressor label; 2: real compressor plate; 3: real motor photo, no text.
    await tapWhenReady(tester, find.byTooltip('New scan'));
    await tapWhenReady(tester, find.text('Select equipment type'));
    await tapWhenReady(tester, find.text('Air Compressor'));
    await saveScan(unreadable: false);
    await saveScan(unreadable: false);
    await tapWhenReady(tester, find.text('Air Compressor'));
    await tapWhenReady(tester, find.text('Electric Motor'));
    await saveScan(unreadable: true);

    final saved = await runtime.store.open(userId);
    report('saved-offline', {
      'open': saved.length,
      'stages': [for (final c in saved) c.stage.name],
      'server_calls_while_offline': net.log.where((l) => l.contains('/scans') || l.contains('offline-scans')).length,
    });
    expect(saved.map((c) => c.stage), everyElement(CaptureStage.sealed));
    expect(saved.length, 3);

    // A captive Wi-Fi portal answers everything with its own page: nothing is sent.
    net.mode = 'captive';
    final captive = await sync.sendNow();
    report('captive-portal', {'stop': captive?.stop.name, 'texts': captive?.textsSent});
    expect(captive!.stop, SendStop.offline);

    // Back online, but the connection drops right after the first text is received.
    net
      ..mode = 'online'
      ..cutAfter = '/ocr-extract';
    final cut = await sync.sendNow();
    final afterCut = await runtime.store.open(userId);
    report('cut-mid-send', {
      'stop': cut?.stop.name,
      'texts': cut?.textsSent,
      'stages': [for (final c in afterCut) c.stage.name],
    });
    expect(cut!.stop, SendStop.offline);
    expect(afterCut.first.stage, CaptureStage.textReceived);

    // Online for good: everything goes, oldest first.
    net.mode = 'online';
    final done = await sync.sendNow();
    report('back-online', {'stop': done?.stop.name, 'texts': done?.textsSent, 'photos': done?.photosSent, 'completed': done?.completed});
    expect(await runtime.store.countOpen(userId), 0);

    // What the server has: receipts, and the stub's extraction (or the unreadable route).
    final all = await runtime.store.all(userId);
    for (final c in all.where((c) => c.stage == CaptureStage.done).take(3)) {
      final receipts = await api.get('/scans/${c.scanId}/receipts');
      Map<String, dynamic> scan = await api.get('/scans/${c.scanId}');
      final end = DateTime.now().add(const Duration(seconds: 60));
      while (scan['processing_status'] == 'extracting' && DateTime.now().isBefore(end)) {
        await Future<void>.delayed(const Duration(seconds: 2));
        scan = await api.get('/scans/${c.scanId}');
      }
      report('server-scan', {
        'record_no': c.recordNo,
        'type': c.typeName,
        'unreadable': c.unreadableReason,
        'photos_complete': receipts['audit_photos_complete'],
        'text_receipt': receipts['text'] != null,
        'photo_receipt': receipts['photos'] != null,
        'processing_status': scan['processing_status'],
        'scan_id': c.scanId,
      });
      expect(receipts['audit_photos_complete'], isTrue);
    }

    // "Saved on this phone" shows them as sent.
    await tester.binding.handlePopRoute(); // system back, to Home
    await tester.pump(const Duration(seconds: 1));
    await tapWhenReady(tester, find.byTooltip('Saved on this phone'));
    await waitFor(tester, find.textContaining('Sent ('));
    report('queue-screen', {'sent_group': find.textContaining('Sent (').evaluate().isNotEmpty}); // lists the last 10
    report('api-calls', net.log);

    backgroundSendEnabled = true;
    await scheduleBackgroundSend();
    sync.dispose();
  }, timeout: const Timeout(Duration(minutes: 10)));
}
