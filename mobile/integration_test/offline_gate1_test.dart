// Proposal 0.3, test plan, Gate 1 on a real phone: one four-photo scan from shutter to review,
// against the local API, PostgreSQL, MinIO and the stub AI. Two runs, because the app is killed
// between them (flutter test force-stops the app when a run ends):
//
//   --dart-define=PHASE=1  offline: scan A gets photos 1-2; scan B gets photos 1-3 and the
//                          storage fills during photo 4. The run ends: the app is killed.
//   --dart-define=PHASE=2  reopen: same capture IDs and digests; A finishes (a recognition fails
//                          once), then online: a lost 202, a throttled photo track (extraction
//                          must finish first), a lost photo receipt, files freed only after a
//                          matching receipt, two final uploads together give one receipt, and no
//                          plain image file is left on the phone.
//
// Needs a signed-in technician, adb reverse tcp:8000, and oq-test/synthetic images.
import 'dart:convert';
import 'dart:io';
import 'dart:typed_data';

import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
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
import 'package:pixorex_mobile/features/offline/capture_service.dart';
import 'package:pixorex_mobile/features/offline/ocr_reader.dart';
import 'package:pixorex_mobile/features/offline/offline_models.dart';
import 'package:pixorex_mobile/features/offline/offline_runtime.dart';
import 'package:pixorex_mobile/features/offline/vault.dart';
import 'package:pixorex_mobile/features/scan/capture_models.dart';
import 'package:pixorex_mobile/features/scan/location_pick.dart';
import 'package:workmanager/workmanager.dart';

import 'offline_e2e_test.dart' show NetSwitch;

const phase = int.fromEnvironment('PHASE', defaultValue: 1);

void say(String step, Object? data) {
  // ignore: avoid_print
  print('OQG1 $step ${jsonEncode(data)}');
}

/// The connection, plus a lost response (the server did the work, the phone never hears back)
/// and a slow photo track.
class GateNet extends NetSwitch {
  final loseOnce = <String>{};
  Duration photoDelay = Duration.zero;

  @override
  Future<http.StreamedResponse> send(http.BaseRequest request) async {
    if (mode == 'online' && request.method == 'PUT' && request.url.path.contains('/audit-photos/')) {
      await Future<void>.delayed(photoDelay);
    }
    final response = await super.send(request);
    final hit = loseOnce.where((s) => request.url.path.endsWith(s)).toList();
    if (mode == 'online' && hit.isNotEmpty) {
      loseOnce.remove(hit.first);
      await response.stream.drain<void>();
      log.add('LOST ${request.method} ${request.url.path} ${response.statusCode}');
      throw http.ClientException('response lost (test)');
    }
    return response;
  }
}

/// Storage fills on the [failOn]-th write from now.
class FullVault extends Vault {
  FullVault(super.dir, super.keys);
  int failOn = 0;
  int _writes = 0;

  @override
  Future<void> put(String name, Uint8List plain, {required String aad}) async {
    if (failOn > 0 && ++_writes == failOn) {
      throw const FileSystemException('No space left on device', '', OSError('ENOSPC', 28));
    }
    return super.put(name, plain, aad: aad);
  }
}

/// ML Kit, failing once on demand.
class FlakyReader implements TextReader {
  FlakyReader(this.inner);
  final TextReader inner;
  bool failNext = false;

  @override
  Future<RawOcr> read(Uint8List jpeg) {
    if (failNext) {
      failNext = false;
      throw StateError('recognition failed (test)');
    }
    return inner.read(jpeg);
  }

  @override
  Future<void> close() => inner.close();
}

void main() {
  IntegrationTestWidgetsFlutterBinding.ensureInitialized();

  testWidgets('Gate 1, phase $phase', (tester) async {
    await Workmanager().initialize(offlineCallbackDispatcher);
    await Workmanager().cancelAll();
    backgroundSendEnabled = false;

    const store = PlatformSecureStore();
    final net = GateNet();
    final session = SessionController(oidc: AppAuthOidcClient(), tokens: TokenStore(store));
    final api = ApiClient(http: net, deviceId: DeviceIdStore(store), accessToken: session.accessToken);
    session.api = api;
    final runtime = await OfflineRuntime.open(secure: store, api: api);
    await session.restore(); // online: launching offline is the open A0 issue
    expect(session.status, SessionStatus.signedIn);
    final buId = session.me!.activeBuId!;
    final userId = session.me!.userId;

    final ext = (await getExternalStorageDirectory())!;
    final stateFile = File(p.join(ext.path, 'oq-test', 'gate1.json'));
    final synth = Directory(p.join(ext.path, 'oq-test', 'synthetic', 'type-01'));
    final images = (synth.listSync().whereType<File>().where((f) => f.path.endsWith('.jpg')).toList()
          ..sort((a, b) => a.path.compareTo(b.path)))
        .take(7)
        .toList();
    Future<Uint8List> img(int i) => images[i].readAsBytes();

    final vault = FullVault(runtime.vault.dir, OfflineKeys(store));
    final reader = FlakyReader(runtime.reader);
    final capture = OfflineCaptureService(store: runtime.store, vault: vault, reader: reader);
    Future<List<String>> digests(String id) async => [for (final ph in await runtime.store.photos(id)) ph.sha256];

    if (phase == 1) {
      expect(await runtime.store.countOpen(userId), 0, reason: 'start from an empty queue');
      final type = (await runtime.types(buId))!.types.firstWhere((t) => t.name == 'Air Compressor');
      final tree = LocationTree.fromJson(await api.get('/business-units/$buId/locations/published'));
      var pick = LocationPick.start(tree);
      while (!pick.isComplete) {
        pick = pick.choose(pick.optionsAt(pick.nextLevel!).first);
      }
      net.mode = 'offline';
      Future<String> start() async => (await capture.start(
              userId: userId,
              buId: buId,
              type: type,
              locationNodeId: pick.nodeIds.last,
              locationPath: pick.chain.map((n) => n.name).join(' / ')))
          .localId;

      final a = await start();
      for (final n in [1, 2]) {
        await capture.addPhoto(a, n, await img(n - 1));
      }
      final b = await start();
      for (final n in [1, 2, 3]) {
        await capture.addPhoto(b, n, await img(n + 2));
      }
      vault.failOn = 1; // the next write: photo 4 of B
      Object? full;
      try {
        await capture.addPhoto(b, 4, await img(6));
      } catch (e) {
        full = e;
      }
      say('phase1', {
        'a': a,
        'a_digests': await digests(a),
        'b': b,
        'b_digests': await digests(b),
        'b_photo4_error': full?.toString(),
        'b_photo4_file': await runtime.vault.exists(Vault.photoName(b, 4)),
      });
      expect(full, isA<FileSystemException>());
      await stateFile.writeAsString(jsonEncode({
        'a': a,
        'a_digests': await digests(a),
        'b': b,
        'b_digests': await digests(b),
      }));
      return; // the run ends here and the app is killed
    }

    // ---------------------------------------------------------------- phase 2, after the kill
    final saved = jsonDecode(await stateFile.readAsString()) as Map<String, dynamic>;
    final a = saved['a'] as String, b = saved['b'] as String;
    net.mode = 'offline';
    final rowA = (await runtime.store.all(userId)).firstWhere((c) => c.localId == a);
    final rowB = (await runtime.store.all(userId)).firstWhere((c) => c.localId == b);
    final restart = {
      'a_same_id_and_draft': rowA.stage == CaptureStage.draft,
      'a_digests_same': jsonEncode(await digests(a)) == jsonEncode(saved['a_digests']),
      'b_digests_same': jsonEncode(await digests(b)) == jsonEncode(saved['b_digests']),
      'b_photo_count': (await runtime.store.photos(b)).length,
      'b_photo4_file': await runtime.vault.exists(Vault.photoName(b, 4)),
      'b_stage': rowB.stage.name,
    };
    say('reopened-offline', restart);
    expect(restart['a_digests_same'], isTrue);
    expect(restart['b_digests_same'], isTrue);
    expect(restart['b_photo_count'], 3);
    expect(restart['b_photo4_file'], isFalse);

    // A recognition fails once; the same slot then takes the photo.
    reader.failNext = true;
    Object? failed;
    try {
      await capture.addPhoto(a, 3, await img(2));
    } catch (e) {
      failed = e;
    }
    await capture.addPhoto(a, 3, await img(2));
    await capture.addPhoto(a, 4, await img(5));
    say('recognition-failed-once', {'error': failed?.toString(), 'a_photos': (await runtime.store.photos(a)).length});
    expect(failed, isNotNull);
    for (final id in [a, b]) {
      await capture.confirmType(id);
      await capture.seal(id);
    }

    // Online. A's 202 is lost once; its photo receipt is lost once; photos go slowly.
    final sender = runtime.sender('app');
    net
      ..mode = 'online'
      ..loseOnce.addAll({'/ocr-extract', '/photos-complete'})
      ..photoDelay = const Duration(seconds: 4);
    final runs = <String>[];
    String? scanA;
    var readyWhileUploading = <String, Object?>{};
    final poll = () async {
      while (readyWhileUploading.isEmpty) {
        await Future<void>.delayed(const Duration(milliseconds: 700));
        final c = (await runtime.store.all(userId)).firstWhere((c) => c.localId == a);
        if (c.scanId == null || !c.textReceived) continue;
        scanA = c.scanId;
        final Map<String, dynamic> s = await api.get('/scans/${c.scanId}');
        if (s['processing_status'] == 'ready_to_review') {
          final ph = await runtime.store.photos(a);
          readyWhileUploading = {
            'photos_uploaded_when_ready': ph.where((x) => x.uploaded).length,
            'stage_when_ready': c.stage.name,
          };
        }
      }
    }();
    var filesBeforeReceipt = <bool>[];
    for (var i = 0; i < 8 && (await runtime.store.countOpen(userId)) > 0; i++) {
      final r = await sender.run(userId);
      runs.add(r.stop.name);
      final c = (await runtime.store.all(userId)).firstWhere((c) => c.localId == a);
      if (filesBeforeReceipt.isEmpty && c.stage == CaptureStage.textReceived) {
        final ph = await runtime.store.photos(a);
        if (ph.every((x) => x.uploaded)) {
          // every photo is on the server, but its receipt was lost: the files must still be here
          filesBeforeReceipt = [for (final x in ph) await runtime.vault.exists(Vault.photoName(a, x.photoNo))];
        }
      }
    }
    await poll.timeout(const Duration(seconds: 90), onTimeout: () {});
    final all = await runtime.store.all(userId);
    final doneA = all.firstWhere((c) => c.localId == a), doneB = all.firstWhere((c) => c.localId == b);
    final Map<String, dynamic> receiptsA = await api.get('/scans/${doneA.scanId}/receipts');
    say('online', {
      'runs': runs,
      'lost': net.log.where((l) => l.startsWith('LOST')).toList(),
      'a_stage': doneA.stage.name,
      'b_stage': doneB.stage.name,
      'extraction_done_while_photos_uploading': readyWhileUploading,
      'a_files_kept_while_receipt_missing': filesBeforeReceipt,
      'a_files_left_after_receipt': [
        for (final n in [1, 2, 3, 4]) await runtime.vault.exists(Vault.photoName(a, n))
      ],
      'a_receipts': {'text': receiptsA['text'] != null, 'photos': receiptsA['photos'] != null},
      'scan_a': scanA ?? doneA.scanId,
      'scan_b': doneB.scanId,
    });
    expect(doneA.stage, CaptureStage.done);
    expect(doneB.stage, CaptureStage.done);
    expect(filesBeforeReceipt, everyElement(isTrue));

    // Two final uploads landing together: one receipt. Scan C goes by hand up to the last call.
    final type = (await runtime.types(buId, refresh: false))!.types.firstWhere((t) => t.name == 'Air Compressor');
    final c = (await capture.start(
            userId: userId, buId: buId, type: type, locationNodeId: doneA.locationNodeId, locationPath: doneA.locationPath))
        .localId;
    await capture.addPhoto(c, 1, await img(4));
    await capture.confirmType(c);
    await capture.seal(c);
    final rowC = (await runtime.store.all(userId)).firstWhere((x) => x.localId == c);
    final created = await runtime.api.createScan(rowC, 1);
    await runtime.api.sendText(created.scanId, rowC.sealedText!);
    await runtime.api.uploadPhoto(created.scanId, 1, await img(4));
    String show(PhotoReceipt r) => '${r.scanId} ${[for (final d in r.photos) '${d.photoNo}:${d.sha256}']}';
    final both = await Future.wait([
      runtime.api.photosComplete(created.scanId).then(show).catchError((Object e) => 'error $e'),
      runtime.api.photosComplete(created.scanId).then(show).catchError((Object e) => 'error $e'),
    ]);
    say('two-final-uploads-together', {'same_receipt': both[0] == both[1], 'answers': both, 'scan_c': created.scanId});
    await capture.discard(c).catchError((_) {});

    // No plain image may be left in the app's own storage (raw photos deleted, none written
    // during ML Kit). The test images live in the external oq-test folder, not checked.
    final plain = <String>[];
    for (final dir in [
      await getApplicationSupportDirectory(),
      await getApplicationDocumentsDirectory(),
      await getTemporaryDirectory(),
    ]) {
      if (!await dir.exists()) continue;
      await for (final f in dir.list(recursive: true, followLinks: false)) {
        if (f is! File) continue;
        final raf = await f.open();
        final head = await raf.read(4);
        await raf.close();
        final jpeg = head.length >= 3 && head[0] == 0xFF && head[1] == 0xD8 && head[2] == 0xFF;
        final png = head.length >= 4 && head[0] == 0x89 && head[1] == 0x50 && head[2] == 0x4E && head[3] == 0x47;
        if (jpeg || png) plain.add(f.path);
      }
    }
    say('plain-image-files', plain);
    expect(plain, isEmpty);
    await stateFile.delete();
    backgroundSendEnabled = true;
  }, timeout: const Timeout(Duration(minutes: 10)));
}
