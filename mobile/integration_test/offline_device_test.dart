// Offline capture pilot, on a real Android phone: ML Kit, SQLCipher, the vault and sealing on
// test images pushed to the app's own external folder (no client data):
//   adb push <images> /sdcard/Android/data/com.pixorex.mobile/files/oq-test/<set>/...
// Writes one JSON line per image to oq-test/results.jsonl, for scoring on the computer.
import 'dart:convert';
import 'dart:io';
import 'dart:typed_data';

import 'package:flutter_test/flutter_test.dart';
import 'package:integration_test/integration_test.dart';
import 'package:path/path.dart' as p;
import 'package:path_provider/path_provider.dart';
import 'package:pixorex_mobile/core/secure_store.dart';
import 'package:pixorex_mobile/features/offline/capture_service.dart';
import 'package:pixorex_mobile/features/offline/draft_store.dart';
import 'package:pixorex_mobile/features/offline/ocr_reader.dart';
import 'package:pixorex_mobile/features/offline/offline_models.dart';
import 'package:pixorex_mobile/features/offline/vault.dart';
import 'package:pixorex_mobile/features/scan/photo_prep.dart';

const type = OfflineType(typeId: 'device-test', name: 'Device test', contractId: 'device-test');

void main() {
  IntegrationTestWidgetsFlutterBinding.ensureInitialized();

  testWidgets('real ML Kit, SQLCipher and vault on every pushed image', (tester) async {
    final ext = (await getExternalStorageDirectory())!;
    final root = Directory(p.join(ext.path, 'oq-test'));
    final images = root.existsSync()
        ? (root.listSync(recursive: true).whereType<File>().where((f) => f.path.toLowerCase().endsWith('.jpg')).toList()
          ..sort((a, b) => a.path.compareTo(b.path)))
        : <File>[];
    expect(images, isNotEmpty, reason: 'push the test images first');

    // The real stack: keys in the Android Keystore, SQLCipher database, encrypted vault.
    final work = Directory(p.join((await getApplicationSupportDirectory()).path, 'oq-device-test'));
    if (work.existsSync()) work.deleteSync(recursive: true);
    work.createSync(recursive: true);
    final keys = OfflineKeys(const PlatformSecureStore());
    final dbPath = p.join(work.path, 'queue.db');
    final db = await openOfflineDatabase(dbPath, await keys.dbPassword());
    final store = DraftStore(db);
    final vault = Vault(Directory(p.join(work.path, 'files')), keys);
    final reader = MlKitTextReader();
    final capture = OfflineCaptureService(store: store, vault: vault, reader: reader);

    final out = File(p.join(root.path, 'results.jsonl')).openWrite();
    var checkedVault = false;
    for (final file in images) {
      final rel = p.relative(file.path, from: root.path).replaceAll(r'\', '/');
      final row = <String, Object?>{'file': rel};
      try {
        final original = await file.readAsBytes();
        final sw = Stopwatch()..start();
        final jpeg = await prepareJpeg(original);
        final prepMs = sw.elapsedMilliseconds;
        final started = await capture.start(
            userId: 'device-test', buId: 'b', type: type, locationNodeId: 'n', locationPath: 'Test');
        sw.reset();
        final check = await capture.addPhoto(started.localId, 1, jpeg);
        final ocrMs = sw.elapsedMilliseconds;
        await capture.confirmType(started.localId);
        await capture.seal(started.localId);
        final sealed = (await store.capture(started.localId))!.sealedText!;

        if (!checkedVault) {
          // The stored photo must not be a readable JPEG on disk, and must open again exactly.
          final onDisk = await File(p.join(vault.dir.path, Vault.photoName(started.localId, 1))).readAsBytes();
          row['vault_encrypted'] = !(onDisk[0] == 0xFF && onDisk[1] == 0xD8);
          row['vault_roundtrip'] = _same(
              await vault.get(Vault.photoName(started.localId, 1), aad: Vault.photoAad(started.localId, 1)), jpeg);
          checkedVault = true;
        }
        final t = check.text;
        row.addAll({
          'ok': true,
          'original_bytes': original.length,
          'prepared_bytes': jpeg.length,
          'width': t.width,
          'height': t.height,
          'prep_ms': prepMs,
          'ocr_ms': ocrMs,
          'lines': t.lines.length,
          'barcodes': [for (final b in t.barcodes) {'symbology': b.symbology, 'raw': b.raw}],
          'scores': t.preGate?.scores,
          'warnings': [for (final w in check.warnings) w.name],
          'sealed_bytes': sealed.length,
          'text': [for (final l in t.lines) l.text],
        });
        await capture.discard(started.localId); // keeps the queue under the 20-scan limit
      } catch (e) {
        row.addAll({'ok': false, 'error': e.toString()});
      }
      out.writeln(jsonEncode(row));
      // ignore: avoid_print
      print('OQROW ${jsonEncode(row)}'); // backup copy in the test log
    }

    // The database file must be encrypted: a plain SQLite file starts with "SQLite format 3".
    await db.close();
    final header = String.fromCharCodes((await File(dbPath).openRead(0, 15).first).take(15));
    out.writeln(jsonEncode({'summary': true, 'images': images.length, 'db_plain_header': header == 'SQLite format 3'}));
    await out.close();
    await reader.close();
  }, timeout: const Timeout(Duration(minutes: 30)));
}

bool _same(Uint8List a, Uint8List b) {
  if (a.length != b.length) return false;
  for (var i = 0; i < a.length; i++) {
    if (a[i] != b[i]) return false;
  }
  return true;
}
