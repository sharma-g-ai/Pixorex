// Offline capture pilot on a real phone: the open-scan limit (warning at 15, stop at 20) and
// Undo / Discard on the "Saved on this phone" screen. The connection stays off inside the app
// for the whole test, so nothing is sent; everything it saves is discarded at the end.
//
// Needs the same setup as offline_e2e_test.dart (signed-in technician, oq-test/e2e/1.jpg).
import 'dart:io';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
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
import 'package:pixorex_mobile/features/offline/offline_runtime.dart';
import 'package:pixorex_mobile/features/offline/offline_sync.dart';
import 'package:pixorex_mobile/features/offline/vault.dart';
import 'package:pixorex_mobile/features/scan/capture_models.dart';
import 'package:pixorex_mobile/features/scan/location_pick.dart';
import 'package:provider/provider.dart';
import 'package:workmanager/workmanager.dart';

import 'offline_e2e_test.dart' show FilePhotoSource, NetSwitch, tapWhenReady, waitFor;

void say(String step, Object? data) {
  // ignore: avoid_print
  print('OQLIM $step ${data ?? ''}');
}

class _NoLinks implements LinkSource {
  @override
  Future<Uri?> initialLink() async => null;
  @override
  Stream<Uri> get links => const Stream.empty();
}

void main() {
  IntegrationTestWidgetsFlutterBinding.ensureInitialized();

  testWidgets('20-scan limit, then Undo and Discard on the queue screen', (tester) async {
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
    final buId = session.me!.activeBuId!;
    final userId = session.me!.userId;
    // Whatever happens, nothing from this test is left on the phone to send.
    Future<void> discardAll() async {
      for (final c in await runtime.store.all(userId)) {
        if (c.stage.name != 'done') await runtime.capture.discard(c.localId);
      }
    }
    addTearDown(discardAll);
    // Leftovers of an earlier run of this test (the test technician's queue was empty before).
    await discardAll();
    expect(await runtime.store.countOpen(userId), 0, reason: 'start from an empty queue');

    final tree = LocationTree.fromJson(await api.get('/business-units/$buId/locations/published'));
    var pick = LocationPick.start(tree);
    while (!pick.isComplete) {
      pick = pick.choose(pick.optionsAt(pick.nextLevel!).first);
    }
    await LastLocationStore(store, userId: userId).save(buId, pick.nodeIds, DateTime.now());

    final ext = (await getExternalStorageDirectory())!;
    final jpeg = await File(p.join(ext.path, 'oq-test', 'e2e', '1.jpg')).readAsBytes();
    final source = FilePhotoSource(() async => jpeg);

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
    await Future<void>.delayed(const Duration(seconds: 2)); // types and locations cached
    net.mode = 'offline';

    final type = (await runtime.types(buId, refresh: false))!.types.firstWhere((t) => t.name == 'Air Compressor');
    final path = pick.chain.map((n) => n.name).join(' / ');

    /// Fills the queue quickly through the same capture service the screens use.
    Future<void> seedTo(int n) => tester.runAsync(() async {
          while (await runtime.store.countOpen(userId) < n) {
            final c = await runtime.capture.start(
                userId: userId, buId: buId, type: type, locationNodeId: pick.nodeIds.last, locationPath: path);
            await runtime.capture.addPhoto(c.localId, 1, jpeg);
            await runtime.capture.confirmType(c.localId);
            await runtime.capture.seal(c.localId);
          }
        });

    Future<void> submitOne() async {
      await tapWhenReady(tester, find.text('Gallery'));
      await tapWhenReady(tester, find.textContaining('Next ·'));
      await tapWhenReady(tester, find.text('Submit scan'));
    }

    // 1. The 15th scan, saved through the app, shows the warning.
    await seedTo(14);
    say('seeded', await runtime.store.countOpen(userId));
    await tapWhenReady(tester, find.byTooltip('New scan'));
    await tapWhenReady(tester, find.text('Select equipment type'));
    await tapWhenReady(tester, find.text('Air Compressor'));
    await submitOne();
    await tapWhenReady(tester, find.text('Yes, save scan'));
    await waitFor(tester, find.textContaining('15 of 20 waiting'));
    say('scan-15-snack', 'shown');
    await tester.pump(const Duration(seconds: 5));

    // 2. At 20, a 21st scan is refused and nothing is added.
    await seedTo(20);
    say('open-before-21st', await runtime.store.countOpen(userId));
    await submitOne();
    final limitText = find.textContaining('You have 20 scans waiting');
    final end = DateTime.now().add(const Duration(seconds: 40));
    while (limitText.evaluate().isEmpty && DateTime.now().isBefore(end)) {
      if (find.text('Yes, save scan').evaluate().isNotEmpty) {
        await tester.tap(find.text('Yes, save scan'));
      }
      await tester.pump(const Duration(milliseconds: 250));
    }
    final refused = limitText.evaluate().isNotEmpty;
    final openAfter21st = await tester.runAsync(() => runtime.store.countOpen(userId));
    say('scan-21-refused', {'message_shown': refused, 'open': openAfter21st});
    expect(refused, isTrue);
    expect(openAfter21st, 20);

    // 3. The queue screen: the limit banner, then Undo and Discard.
    // Back to Home: close every screen above it.
    tester.state<NavigatorState>(find.byType(Navigator).first).popUntil((r) => r.isFirst);
    await tester.pump(const Duration(seconds: 1));
    await tapWhenReady(tester, find.byTooltip('Saved on this phone'));
    await waitFor(tester, find.textContaining('Saved on this phone ('));
    say('queue-banner', find.textContaining('20 of 20 scans are waiting').evaluate().isNotEmpty);
    say('queue-group', (find.textContaining('Saved on this phone (').evaluate().first.widget as Text).data);

    Future<Map<String, String>> stages() async => {
          for (final c in (await tester.runAsync(() => runtime.store.all(userId)))!) c.localId: c.stage.name,
        };
    final vault = Vault(Directory(p.join((await getApplicationSupportDirectory()).path, 'offline', 'files')),
        OfflineKeys(store));

    final before = await stages();
    await tapWhenReady(tester, find.text('Undo'));
    await tester.pump(const Duration(seconds: 1));
    final afterUndo = await stages();
    final undone = [for (final e in afterUndo.entries) if (before[e.key] != e.value) '${before[e.key]} -> ${e.value}'];
    say('after-undo', {
      'changed': undone,
      'open_count': await tester.runAsync(() => runtime.store.countOpen(userId)),
      'group': (find.textContaining('Saved on this phone (').evaluate().first.widget as Text).data,
      'banner_20_of_20': find.textContaining('20 of 20 scans are waiting').evaluate().isNotEmpty,
      'not_sent_yet_group': find.text('Not sent yet (1)').evaluate().isNotEmpty,
    });
    expect(find.text('Not sent yet (1)'), findsOneWidget, reason: 'an undone scan must stay visible');

    await tapWhenReady(tester, find.text('Discard'));
    await waitFor(tester, find.text('Discard this scan?'));
    await tester.tap(find.descendant(of: find.byType(AlertDialog), matching: find.text('Discard')));
    await tester.pump(const Duration(seconds: 1));
    final afterDiscard = await stages();
    final gone = [for (final id in afterUndo.keys) if (!afterDiscard.containsKey(id)) id];
    say('after-discard', {
      'scans_deleted': gone.length,
      'photo_files_deleted': [
        for (final id in gone) !(await tester.runAsync(() => vault.exists(Vault.photoName(id, 1))))!
      ],
      'open_count': await tester.runAsync(() => runtime.store.countOpen(userId)),
      'group': (find.textContaining('Saved on this phone (').evaluate().first.widget as Text).data,
    });

    // Clean up: nothing from this test is left to send.
    await tester.runAsync(discardAll);
    say('cleanup-open', await tester.runAsync(() => runtime.store.countOpen(userId)));

    backgroundSendEnabled = true;
    await scheduleBackgroundSend();
    sync.dispose();
  }, timeout: const Timeout(Duration(minutes: 10)));
}
