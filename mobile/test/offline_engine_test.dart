// Offline capture pilot: the phone's engine (draft store, vault, sidecar, capture, sender)
// against an in-memory fake of contracts/slice-oq-offline-capture.yaml.
import 'dart:convert';
import 'dart:io';
import 'dart:typed_data';

import 'package:crypto/crypto.dart' as crypto;
import 'package:flutter_test/flutter_test.dart';
import 'package:google_mlkit_barcode_scanning/google_mlkit_barcode_scanning.dart' show BarcodeFormat;
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:image/image.dart' as img;
import 'package:pixorex_mobile/core/api_client.dart';
import 'package:pixorex_mobile/core/device_id.dart';
import 'package:pixorex_mobile/core/secure_store.dart';
import 'package:pixorex_mobile/features/offline/capture_service.dart';
import 'package:pixorex_mobile/features/offline/draft_store.dart';
import 'package:pixorex_mobile/features/offline/ocr_reader.dart';
import 'package:pixorex_mobile/features/offline/offline_api.dart';
import 'package:pixorex_mobile/features/offline/offline_models.dart';
import 'package:pixorex_mobile/features/offline/sender.dart';
import 'package:pixorex_mobile/features/offline/vault.dart';
import 'package:sqflite_common_ffi/sqflite_ffi.dart';

const motor = OfflineType(typeId: 't-motor', name: 'Motor', contractId: 'c-motor-2');
const pump = OfflineType(typeId: 't-pump', name: 'Pump', contractId: 'c-pump-1');

/// A plate with two lines and a GTIN barcode, in a 1000 x 500 photo.
const plate = RawOcr(width: 1000, height: 500, scores: {'sharpness': 140, 'glare': 0.01}, blocks: [
  RawBlock([
    RawLine('SERIAL: AB-1234', (left: 100, top: 50, right: 600, bottom: 100)),
    RawLine('VOLTAGE 415 V', (left: 100, top: 120, right: 500, bottom: 170)),
  ], (left: 90, top: 40, right: 610, bottom: 180)),
], barcodes: [
  RawBarcode('ean13', '4006381333931', (left: 700, top: 300, right: 950, bottom: 450)),
]);

class FakeReader implements TextReader {
  RawOcr next = plate;
  @override
  Future<RawOcr> read(Uint8List jpeg) async => next;
  @override
  Future<void> close() async {}
}

String hex(List<int> b) => crypto.sha256.convert(b).toString();
Uint8List jpegBytes(int seed) => Uint8List.fromList([0xFF, 0xD8, 0xFF, ...List.filled(64, seed)]);

/// The server side of the pilot, enough for the phone: create, text, photos, complete.
class FakeServer {
  final scans = <String, Map<String, dynamic>>{}; // by client_capture_id
  final texts = <String, Uint8List>{}; // by scan id
  final photos = <String, Map<int, String>>{}; // scan id -> slot -> sha
  final calls = <String>[];
  bool online = true;
  bool captive = false;
  int? failNext; // status for the next pilot call
  String failCode = 'contract-not-authorised';
  Set<String> withdrawnContracts = {};

  http.Response _json(Object body, [int status = 200]) =>
      http.Response(jsonEncode(body), status, headers: {'content-type': 'application/json'});
  http.Response _problem(int status, String code) => _json(
      {'type': 'https://pixorex.dev/problems/$code', 'title': code, 'status': status}, status);

  late final client = MockClient((req) async {
    final path = req.url.path.replaceFirst('/api/v1', '');
    if (!online) throw http.ClientException('no network');
    if (captive) {
      return http.Response('<html>Sign in to Wi-Fi</html>', 200, headers: {'content-type': 'text/html'});
    }
    if (path == '/health') return _json({'status': 'ok'});
    calls.add('${req.method} $path');
    if (failNext != null) {
      final s = failNext!;
      failNext = null;
      return _problem(s, s == 401 ? 'unauthorized' : s >= 500 ? 'unavailable' : failCode);
    }
    final parts = path.split('/');
    if (req.method == 'POST' && path.endsWith('/offline-scans')) {
      final body = jsonDecode(req.body) as Map<String, dynamic>;
      expect(req.headers['Idempotency-Key'], body['client_capture_id']);
      if (withdrawnContracts.contains(body['contract_id'])) {
        return _problem(409, 'contract-not-authorised');
      }
      final known = scans[body['client_capture_id']];
      if (known != null) return _json(known);
      final scan = {'scan_id': 'S${scans.length + 1}', 'record_no': 'REC-${scans.length + 1}', ...body};
      scans[body['client_capture_id'] as String] = scan;
      return _json(scan, 201);
    }
    final scanId = parts[2];
    if (req.method == 'POST' && path.endsWith('/ocr-extract')) {
      expect(req.headers['Content-Type'], startsWith('application/json'));
      texts[scanId] = req.bodyBytes;
      final sealed = jsonDecode(utf8.decode(req.bodyBytes)) as Map<String, dynamic>;
      return _json({
        'kind': 'text',
        'scan_id': scanId,
        'record_no': 'REC',
        'attempt_no': sealed['unreadable'] == true ? null : 1,
        'contract_id': sealed['contract_id'],
        'sealed_sha256': hex(req.bodyBytes),
        'photos': [
          for (final p in sealed['photos'] as List) {'photo_no': p['photo_no'], 'sha256': p['jpeg_sha256']},
        ],
        'unreadable': sealed['unreadable'] ?? false,
        'unreadable_reason': sealed['unreadable_reason'],
        'received_at': '2026-12-07T10:00:00Z',
      }, 202);
    }
    if (req.method == 'PUT' && parts[3] == 'audit-photos') {
      if (!texts.containsKey(scanId)) return _problem(409, 'text-not-received');
      final digest = base64.encode(crypto.sha256.convert(req.bodyBytes).bytes);
      expect(req.headers['Content-Digest'], 'sha-256=:$digest:');
      (photos[scanId] ??= {})[int.parse(parts[4])] = hex(req.bodyBytes);
      return http.Response('', 204);
    }
    if (req.method == 'POST' && path.endsWith('/photos-complete')) {
      final got = photos[scanId] ?? {};
      return _json({
        'kind': 'photos',
        'scan_id': scanId,
        'photos': [for (final e in got.entries) {'photo_no': e.key, 'sha256': e.value}],
        'completed_at': '2026-12-07T10:01:00Z',
      });
    }
    return _problem(404, 'not-found');
  });
}

late Directory tmp;
late DraftStore store;
late Vault vault;
late FakeReader reader;
late OfflineCaptureService capture;
late FakeServer server;
late OfflineSender sender;

Future<String> sealedScan({OfflineType type = motor, int photos = 1, String? unreadable}) async {
  final started = await capture.start(
      userId: 'u1', buId: 'b1', type: type, locationNodeId: 'n1', locationPath: 'Plant 04 / Line 2');
  for (var n = 1; n <= photos; n++) {
    await capture.addPhoto(started.localId, n, jpegBytes(n));
  }
  await capture.confirmType(started.localId);
  await capture.seal(started.localId, unreadableReason: unreadable);
  return started.localId;
}

void main() {
  sqfliteFfiInit();

  setUp(() async {
    tmp = await Directory.systemTemp.createTemp('pixorex-offline-');
    final db = await databaseFactoryFfi.openDatabase(inMemoryDatabasePath, options: offlineDatabaseOptions());
    store = DraftStore(db);
    vault = Vault(Directory('${tmp.path}/files'), OfflineKeys(MemorySecureStore()));
    reader = FakeReader();
    capture = OfflineCaptureService(store: store, vault: vault, reader: reader);
    server = FakeServer();
    final api = ApiClient(
      http: server.client,
      deviceId: DeviceIdStore(MemorySecureStore()),
      accessToken: () async => 'tok',
      baseUrl: 'http://api.test/api/v1',
    );
    sender = OfflineSender(store: store, vault: vault, api: OfflineApi(api), owner: 'app');
  });

  tearDown(() async {
    await store.db.close();
    await tmp.delete(recursive: true);
  });

  group('sidecar', () {
    test('GIVEN ML Kit output WHEN built THEN ids are unique per slot and boxes are 0..1', () {
      final t = buildPhotoText(2, 'a' * 64, plate);
      expect([for (final l in t.lines) l.id], ['p2b0l0', 'p2b0l1']);
      expect(t.blocks.single.id, 'p2b0');
      expect(t.barcodes.single.id, 'p2c0');
      expect(t.lines.first.box, [0.1, 0.1, 0.6, 0.2]);
      expect(t.preGate!.scores['lines'], 2);
    });

    test('GIVEN text over the limits WHEN built THEN it is trimmed to what the server accepts', () {
      final long = RawOcr(width: 10, height: 10, blocks: [
        RawBlock([for (var i = 0; i < 10; i++) RawLine('x' * 2000), const RawLine('   ')]),
      ]);
      final t = buildPhotoText(1, 'a' * 64, long,
          limits: const SidecarLimits(maxLines: 4, maxEntryChars: 50, maxPhotoBytes: 300));
      expect(t.lines.every((l) => l.text.length == 50), isTrue);
      expect(t.lines.length, lessThanOrEqualTo(4));
      expect(jsonSize(t.toJson()), lessThanOrEqualTo(300));
    });

    test('ML Kit QR and Data Matrix are named the way the GS1 parser expects', () {
      expect(symbologyName(BarcodeFormat.qrCode), 'qr');
      expect(symbologyName(BarcodeFormat.dataMatrix), 'datamatrix');
      expect(symbologyName(BarcodeFormat.ean13), 'ean13');
    });
  });

  group('pre-gate', () {
    test('a flat image is not sharp, a white one is glare, an empty read has no text', () {
      final flat = measurePreGate(img.Image(width: 64, height: 64)..clear(img.ColorRgb8(120, 120, 120)));
      final white = measurePreGate(img.Image(width: 64, height: 64)..clear(img.ColorRgb8(255, 255, 255)));
      expect(flat['sharpness'], 0);
      expect(white['glare'], 1);
      final blank = buildPhotoText(1, 'a' * 64, RawOcr(width: 64, height: 64, scores: flat));
      expect(const PreGateRules().warnings(blank), [PreGateWarning.blurry, PreGateWarning.noText]);
    });

    test('GIVEN tiny text, or a line touching the edge THEN text size and cut-off warn', () {
      PhotoText read(List<RawLine> lines) => buildPhotoText(
          1, 'a' * 64, RawOcr(width: 800, height: 600, scores: const {'sharpness': 500}, blocks: [RawBlock(lines)]));
      final good = read(const [
        RawLine('MODEL TA941', (left: 100, top: 100, right: 400, bottom: 120)),
        RawLine('S/N C657', (left: 100, top: 140, right: 400, bottom: 160)),
      ]);
      expect(good.preGate!.scores['text_px'], 20);
      expect(good.preGate!.scores['cut_lines'], 0);
      expect(const PreGateRules().warnings(good), isEmpty);

      final tiny = read(const [RawLine('MODEL TA941', (left: 100, top: 100, right: 160, bottom: 108))]);
      expect(const PreGateRules().warnings(tiny), [PreGateWarning.smallText]);

      final cut = read(const [
        RawLine('ZP16K5E-PFV', (left: 0, top: 50, right: 300, bottom: 80)),
        RawLine('SERIAL 08K', (left: 100, top: 100, right: 300, bottom: 130)),
      ]);
      expect(cut.preGate!.scores['cut_lines'], 1);
      expect(const PreGateRules().warnings(cut), [PreGateWarning.cutOff]);
    });
  });

  group('vault', () {
    test('GIVEN a photo WHEN stored THEN the file is encrypted and opens only for its slot', () async {
      final jpeg = jpegBytes(7);
      await vault.put('L1-p1.enc', jpeg, aad: Vault.photoAad('L1', 1));
      final onDisk = await File('${tmp.path}/files/L1-p1.enc').readAsBytes();
      expect(onDisk.length, jpeg.length + 28); // nonce + mac
      expect(String.fromCharCodes(onDisk).contains(String.fromCharCodes(jpeg.sublist(3))), isFalse);
      expect(await vault.get('L1-p1.enc', aad: Vault.photoAad('L1', 1)), jpeg);
      expect(() => vault.get('L1-p1.enc', aad: Vault.photoAad('L1', 2)), throwsA(isA<VaultException>()));
    });
  });

  group('capture', () {
    test('warns from the 15th open scan and refuses the 21st', () async {
      StartedCapture? last;
      for (var i = 0; i < 20; i++) {
        last = await capture.start(
            userId: 'u1', buId: 'b1', type: motor, locationNodeId: 'n1', locationPath: 'P');
        expect(last.nearLimit, i + 1 >= 15);
      }
      expect(last!.openCount, 20);
      expect(
        () => capture.start(userId: 'u1', buId: 'b1', type: motor, locationNodeId: 'n1', locationPath: 'P'),
        throwsA(isA<OfflineCaptureException>().having((e) => e.code, 'code', 'limit-reached')),
      );
      // Another technician on the same phone has their own 20.
      await capture.start(userId: 'u2', buId: 'b1', type: motor, locationNodeId: 'n1', locationPath: 'P');
    });

    test('"Is this the right type?" must be answered before sealing; a new type asks again', () async {
      final s = await capture.start(userId: 'u1', buId: 'b1', type: motor, locationNodeId: 'n1', locationPath: 'P');
      await capture.addPhoto(s.localId, 1, jpegBytes(1));
      await capture.confirmType(s.localId);
      await capture.changeType(s.localId, pump);
      expect(() => capture.seal(s.localId),
          throwsA(isA<OfflineCaptureException>().having((e) => e.code, 'code', 'type-not-confirmed')));
      await capture.confirmType(s.localId);
      await capture.seal(s.localId);
      final c = (await store.capture(s.localId))!;
      final sealed = jsonDecode(utf8.decode(c.sealedText!)) as Map<String, dynamic>;
      expect(sealed['contract_id'], 'c-pump-1');
      expect(sealed['format_version'], 1);
      expect(sealed.containsKey('unreadable'), isFalse);
      expect((sealed['photos'] as List).single['jpeg_sha256'], hex(jpegBytes(1)));
      expect(c.sealedSha256, hex(c.sealedText!));
    });

    test('photos are added in order and a kept warning carries its reason', () async {
      final s = await capture.start(userId: 'u1', buId: 'b1', type: motor, locationNodeId: 'n1', locationPath: 'P');
      expect(() => capture.addPhoto(s.localId, 2, jpegBytes(2)), throwsA(isA<OfflineCaptureException>()));
      reader.next = const RawOcr(width: 10, height: 10, scores: {'sharpness': 5});
      final check = await capture.addPhoto(s.localId, 1, jpegBytes(1));
      expect(check.warnings, contains(PreGateWarning.blurry));
      await capture.keepPhoto(s.localId, 1, 'label_damaged');
      expect((await store.photos(s.localId)).single.text.preGate!.keptReason, 'label_damaged');
    });

    test('kept as unreadable seals the flag and the reason together', () async {
      final id = await sealedScan(unreadable: 'reflective_surface');
      final sealed = jsonDecode(utf8.decode((await store.capture(id))!.sealedText!)) as Map<String, dynamic>;
      expect(sealed['unreadable'], isTrue);
      expect(sealed['unreadable_reason'], 'reflective_surface');
    });
  });

  group('sender', () {
    test('GIVEN two sealed scans WHEN sent THEN every text before any photo, receipts match, files freed',
        () async {
      final a = await sealedScan(photos: 2);
      final b = await sealedScan();
      final report = await sender.run('u1');
      expect(report.stop, SendStop.finished);
      expect(report.completed, 2);
      expect(server.calls, [
        'POST /business-units/b1/offline-scans',
        'POST /scans/S1/ocr-extract',
        'POST /business-units/b1/offline-scans',
        'POST /scans/S2/ocr-extract',
        'PUT /scans/S1/audit-photos/1',
        'PUT /scans/S1/audit-photos/2',
        'POST /scans/S1/photos-complete',
        'PUT /scans/S2/audit-photos/1',
        'POST /scans/S2/photos-complete',
      ], reason: 'a slow photo link must not delay a later scan\'s extraction');
      final ca = (await store.capture(a))!;
      expect(ca.stage, CaptureStage.done);
      expect(ca.recordNo, 'REC-1');
      expect(ca.sealedText, isNull);
      expect(server.texts['S1'], isNotNull);
      expect(await vault.exists(Vault.photoName(a, 1)), isFalse);
      expect((await store.capture(b))!.stage, CaptureStage.done);
      expect(await store.countOpen('u1'), 0);
    });

    test('no network or a captive portal sends nothing and keeps everything', () async {
      final a = await sealedScan();
      server.online = false;
      expect((await sender.run('u1')).stop, SendStop.offline);
      server
        ..online = true
        ..captive = true;
      expect((await sender.run('u1')).stop, SendStop.offline);
      expect(server.calls, isEmpty);
      expect((await store.capture(a))!.stage, CaptureStage.sealed);
      expect(await vault.exists(Vault.photoName(a, 1)), isTrue);
    });

    test('a 401 pauses the whole queue', () async {
      await sealedScan();
      await sealedScan();
      server.failNext = 401;
      expect((await sender.run('u1')).stop, SendStop.signInNeeded);
      expect(server.calls, hasLength(1));
      expect((await sender.run('u1')).completed, 2); // after sign-in
    });

    test('a 409 holds only that scan; the next one is sent', () async {
      server.withdrawnContracts = {'c-motor-2'};
      final a = await sealedScan();
      final b = await sealedScan(type: pump);
      final report = await sender.run('u1');
      expect((report.held, report.completed), (1, 1));
      final held = (await store.capture(a))!;
      expect(held.stage, CaptureStage.held);
      expect(held.heldCode, 'contract-not-authorised');
      expect((await store.capture(b))!.stage, CaptureStage.done);

      // Repair: re-pick the type from the cache; a fresh create, sealed with the new contract.
      final oldId = held.clientCaptureId;
      await capture.repair(a, type: pump);
      final repaired = (await store.capture(a))!;
      expect(repaired.stage, CaptureStage.sealed);
      expect(repaired.clientCaptureId, isNot(oldId));
      expect((await sender.run('u1')).completed, 1);
      expect(jsonDecode(utf8.decode(server.texts['S2']!))['contract_id'], 'c-pump-1');
    });

    test('a 503 backs that scan off and stops the run', () async {
      final a = await sealedScan();
      server.failNext = 503;
      expect((await sender.run('u1')).stop, SendStop.serverTrouble);
      final c = (await store.capture(a))!;
      expect((c.stage, c.tries), (CaptureStage.sealed, 1));
      expect(await store.due('u1'), isEmpty); // waits for its next try
    });

    test('undo and discard work until the text receipt, and not while a send is running', () async {
      final a = await sealedScan();
      await capture.undo(a);
      expect((await store.capture(a))!.stage, CaptureStage.draft);
      await capture.confirmType(a);
      await capture.seal(a);

      expect(await store.takeLease('background', const Duration(minutes: 2)), isTrue);
      expect(() => capture.discard(a),
          throwsA(isA<OfflineCaptureException>().having((e) => e.code, 'code', 'sending-now')));
      expect((await sender.run('u1')).stop, SendStop.busy);
      await store.releaseLease('background');

      await sender.run('u1');
      expect(() => capture.discard(a),
          throwsA(isA<OfflineCaptureException>().having((e) => e.code, 'code', 'not-editable')));

      final b = await sealedScan();
      await capture.discard(b);
      expect(await store.capture(b), isNull);
      expect(await vault.exists(Vault.photoName(b, 1)), isFalse);
    });

    test('a damaged photo file holds the scan instead of sending wrong bytes', () async {
      final a = await sealedScan();
      await File('${tmp.path}/files/${Vault.photoName(a, 1)}').writeAsBytes([1, 2, 3, 4, 5], flush: true);
      final b = await sealedScan(); // a tampered (full-length) file fails its integrity check
      final f = File('${tmp.path}/files/${Vault.photoName(b, 1)}');
      final bytes = await f.readAsBytes();
      await f.writeAsBytes([...bytes.sublist(0, 20), bytes[20] ^ 1, ...bytes.sublist(21)], flush: true);
      final report = await sender.run('u1');
      expect(report.held, 2);
      expect((await store.capture(b))!.heldCode, 'photo-damaged');
      final c = (await store.capture(a))!;
      expect((c.stage, c.heldCode, c.textReceived), (CaptureStage.held, 'photo-damaged', true));
    });
  });
}

