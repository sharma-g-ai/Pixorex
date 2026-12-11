import 'dart:async';
import 'dart:convert';
import 'dart:io';
import 'dart:typed_data';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:pixorex_mobile/core/api_client.dart';
import 'package:pixorex_mobile/core/device_id.dart';
import 'package:pixorex_mobile/core/secure_store.dart';
import 'package:pixorex_mobile/features/offline/draft_store.dart';
import 'package:pixorex_mobile/features/offline/ocr_reader.dart';
import 'package:pixorex_mobile/features/offline/offline_api.dart';
import 'package:pixorex_mobile/features/offline/offline_models.dart';
import 'package:pixorex_mobile/features/offline/offline_runtime.dart';
import 'package:pixorex_mobile/features/offline/offline_save.dart';
import 'package:pixorex_mobile/features/offline/offline_scan_repository.dart';
import 'package:pixorex_mobile/features/offline/offline_sync.dart';
import 'package:pixorex_mobile/features/offline/vault.dart';
import 'package:sqflite_common_ffi/sqflite_ffi.dart';

const motor = OfflineType(typeId: 't-motor', name: 'Motor', contractId: 'c-motor');
const pump = OfflineType(typeId: 't-pump', name: 'Pump', contractId: 'c-pump');

class _Reader implements TextReader {
  RawOcr next = const RawOcr(width: 10, height: 10, scores: {'sharpness': 500}, blocks: [
    RawBlock([RawLine('SERIAL 12345')]),
  ]);
  @override
  Future<RawOcr> read(Uint8List jpeg) async => next;
  @override
  Future<void> close() async {}
}

void main() {
  sqfliteFfiInit();
  late Directory tmp;
  late OfflineRuntime runtime;
  late OfflineCapture oc;
  late _Reader reader;

  Future<void> setUpAll(WidgetTester tester, {bool cacheTypes = true}) => tester.runAsync(() async {
        tmp = await Directory.systemTemp.createTemp('pixorex-save-');
        reader = _Reader();
        final api = ApiClient(
          // The phone is offline throughout: every call fails like a dropped connection.
          http: MockClient((req) async => throw http.ClientException('offline')),
          deviceId: DeviceIdStore(MemorySecureStore()),
          accessToken: () async => 'tok',
          baseUrl: 'http://api.test/api/v1',
        );
        final store = DraftStore(await databaseFactoryFfi.openDatabase(inMemoryDatabasePath,
            options: offlineDatabaseOptions()));
        runtime = OfflineRuntime(
          store: store,
          vault: Vault(Directory('${tmp.path}/f'), OfflineKeys(MemorySecureStore())),
          api: OfflineApi(api),
          reader: reader,
        );
        if (cacheTypes) await store.putCache('types:b1', [motor.toJson(), pump.toJson()]);
        oc = OfflineCapture(
          repo: OfflineScanRepository(api, runtime, buId: 'b1'),
          sync: OfflineSync(runtime, networkChanges: const Stream.empty()),
          userId: 'u1',
          buId: 'b1',
        );
      });

  Future<void> tearDownAll(WidgetTester tester) => tester.runAsync(() async {
        await runtime.store.db.close();
        await tmp.delete(recursive: true);
      });

  /// Runs saveOffline from inside a mounted widget, with the dialogs answered by [type]/[reason].
  Future<SaveResult> save(
    WidgetTester tester, {
    OfflineType? Function(OfflineType current)? type,
    String? reason,
    int photos = 1,
    List<Map<int, List<PreGateWarning>>>? seenWarnings,
  }) async {
    late BuildContext ctx;
    await tester.pumpWidget(MaterialApp(home: Builder(builder: (c) {
      ctx = c;
      return const SizedBox();
    })));
    final result = await tester.runAsync(() => saveOffline(
          ctx,
          oc,
          typeId: motor.typeId,
          photos: [for (var i = 0; i < photos; i++) Uint8List.fromList([0xFF, 0xD8, 0xFF, i])],
          locationNodeId: 'n1',
          locationPath: 'Plant 04 / Line 2',
          confirmType: (current, all) async => (type ?? (c) => c)(current),
          keepReason: (w, {required allBlank}) async {
            seenWarnings?.add(w);
            return reason;
          },
        ));
    return result!;
  }

  Future<Map<String, dynamic>> sealedOf(WidgetTester tester) async {
    final rows = (await tester.runAsync(() => runtime.store.open('u1')))!;
    return jsonDecode(utf8.decode(rows.single.sealedText!)) as Map<String, dynamic>;
  }

  testWidgets('GIVEN no connection WHEN Submit THEN the scan is sealed on the phone', (tester) async {
    await setUpAll(tester);
    final r = await save(tester, photos: 2);
    expect((r.saved, r.openCount, r.nearLimit), (true, 1, false));
    final sealed = await sealedOf(tester);
    expect(sealed['contract_id'], 'c-motor');
    expect((sealed['photos'] as List).length, 2);
    await tearDownAll(tester);
  });

  testWidgets('"Is this the right type?" can switch the type, or cancel without saving', (tester) async {
    await setUpAll(tester);
    expect((await save(tester, type: (_) => null)).saved, isFalse);
    expect(await tester.runAsync(() => runtime.store.countOpen('u1')), 0);
    await save(tester, type: (_) => pump);
    expect((await sealedOf(tester))['contract_id'], 'c-pump');
    await tearDownAll(tester);
  });

  testWidgets('a blurry photo: Retake discards; Keep saves the reason', (tester) async {
    await setUpAll(tester);
    reader.next = const RawOcr(width: 10, height: 10, scores: {'sharpness': 3}, blocks: [
      RawBlock([RawLine('SERIAL 1')]),
    ]);
    final seen = <Map<int, List<PreGateWarning>>>[];
    final retake = await save(tester, reason: null, seenWarnings: seen);
    expect(retake.saved, isFalse);
    expect(retake.error, contains('retake'));
    expect(seen.single, {1: [PreGateWarning.blurry]});
    expect(await tester.runAsync(() => runtime.store.countOpen('u1')), 0);

    await save(tester, reason: 'label_damaged');
    final photo = ((await sealedOf(tester))['photos'] as List).single as Map<String, dynamic>;
    expect(photo['pre_gate']['kept_reason'], 'label_damaged');
    await tearDownAll(tester);
  });

  testWidgets('no text on any photo: kept as unreadable', (tester) async {
    await setUpAll(tester);
    reader.next = const RawOcr(width: 10, height: 10, scores: {'sharpness': 500});
    final r = await save(tester, reason: 'reflective_surface');
    expect((r.saved, r.unreadable), (true, true));
    final sealed = await sealedOf(tester);
    expect((sealed['unreadable'], sealed['unreadable_reason']), (true, 'reflective_surface'));
    await tearDownAll(tester);
  });

  testWidgets('a type never cached (first use offline) explains what to do', (tester) async {
    await setUpAll(tester, cacheTypes: false);
    final r = await save(tester);
    expect(r.saved, isFalse);
    expect(r.error, contains('Connect once'));
    await tearDownAll(tester);
  });
}
