import 'dart:io';
import 'dart:typed_data';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pixorex_mobile/core/secure_store.dart';
import 'package:pixorex_mobile/features/offline/capture_service.dart';
import 'package:pixorex_mobile/features/offline/draft_store.dart';
import 'package:pixorex_mobile/features/offline/ocr_reader.dart';
import 'package:pixorex_mobile/features/offline/offline_models.dart';
import 'package:pixorex_mobile/features/offline/offline_queue_screen.dart';
import 'package:pixorex_mobile/features/offline/sender.dart';
import 'package:pixorex_mobile/features/offline/vault.dart';
import 'package:sqflite_common_ffi/sqflite_ffi.dart';

class _Reader implements TextReader {
  @override
  Future<RawOcr> read(Uint8List jpeg) async =>
      const RawOcr(width: 10, height: 10, blocks: [RawBlock([RawLine('SERIAL 1')])]);
  @override
  Future<void> close() async {}
}

const motor = OfflineType(typeId: 't1', name: 'Motor', contractId: 'c1');

void main() {
  sqfliteFfiInit();

  testWidgets('GIVEN held, waiting and near-limit scans THEN each group shows with its actions',
      (tester) async {
    late DraftStore store;
    late OfflineCaptureService capture;
    late Directory tmp;
    await tester.runAsync(() async {
      tmp = await Directory.systemTemp.createTemp('pixorex-queue-');
      store = DraftStore(await databaseFactoryFfi.openDatabase(inMemoryDatabasePath,
          options: offlineDatabaseOptions()));
      capture = OfflineCaptureService(
          store: store,
          vault: Vault(Directory('${tmp.path}/f'), OfflineKeys(MemorySecureStore())),
          reader: _Reader(),
          limits: const OfflineLimits(warnAt: 2));
      for (var i = 0; i < 2; i++) {
        final s = await capture.start(
            userId: 'u1', buId: 'b1', type: motor, locationNodeId: 'n1', locationPath: 'Plant 04');
        await capture.addPhoto(s.localId, 1, Uint8List.fromList([0xFF, 0xD8, 0xFF, i]));
        await capture.confirmType(s.localId);
        await capture.seal(s.localId);
        if (i == 0) {
          await store.update(s.localId, {
            'stage': 'held',
            'held_code': 'location-not-published',
            'held_detail': 'Pick the location again.',
          });
        }
      }
    });

    var sends = 0;
    await tester.pumpWidget(MaterialApp(
      home: OfflineQueueScreen(
        userId: 'u1',
        store: store,
        capture: capture,
        limits: const OfflineLimits(warnAt: 2),
        sendNow: () async {
          sends++;
          return SendReport(SendStop.offline);
        },
      ),
    ));
    await tester.runAsync(() => Future<void>.delayed(const Duration(milliseconds: 300)));
    await tester.pump();

    expect(find.text('Needs action (1)'), findsOneWidget);
    expect(find.text('Pick the location again.'), findsOneWidget);
    expect(find.text('Saved on this phone (1)'), findsOneWidget);
    expect(find.text('Undo'), findsOneWidget);
    expect(find.textContaining('2 of 20 scans are waiting'), findsOneWidget);

    await tester.tap(find.text('Send now'));
    await tester.runAsync(() => Future<void>.delayed(const Duration(milliseconds: 300)));
    await tester.pump();
    expect(sends, 1);
    expect(find.textContaining('No connection to Pixorex'), findsOneWidget);

    await tester.runAsync(() async {
      await store.db.close();
      await tmp.delete(recursive: true);
    });
  });

  testWidgets('GIVEN a waiting scan WHEN Undo THEN it stays listed and can be sent again, with the same or a new type',
      (tester) async {
    const pump = OfflineType(typeId: 't2', name: 'Pump', contractId: 'c2');
    late DraftStore store;
    late OfflineCaptureService capture;
    late Directory tmp;
    late String id;
    await tester.runAsync(() async {
      tmp = await Directory.systemTemp.createTemp('pixorex-undo-');
      store = DraftStore(await databaseFactoryFfi.openDatabase(inMemoryDatabasePath,
          options: offlineDatabaseOptions()));
      capture = OfflineCaptureService(
          store: store,
          vault: Vault(Directory('${tmp.path}/f'), OfflineKeys(MemorySecureStore())),
          reader: _Reader());
      final s = await capture.start(
          userId: 'u1', buId: 'b1', type: motor, locationNodeId: 'n1', locationPath: 'Plant 04');
      id = s.localId;
      await capture.addPhoto(id, 1, Uint8List.fromList([0xFF, 0xD8, 0xFF, 1]));
      await capture.confirmType(id);
      await capture.seal(id);
    });
    await tester.pumpWidget(MaterialApp(
      home: OfflineQueueScreen(
        userId: 'u1',
        store: store,
        capture: capture,
        types: () async => const [motor, pump],
        sendNow: () async => SendReport(SendStop.offline),
      ),
    ));
    Future<void> settle() async {
      for (var i = 0; i < 3; i++) {
        await tester.runAsync(() => Future<void>.delayed(const Duration(milliseconds: 200)));
        await tester.pumpAndSettle();
      }
    }

    Future<LocalCapture> row() async => (await tester.runAsync(() => store.all('u1')))!.single;

    await settle();
    await tester.tap(find.text('Undo'));
    await settle();
    expect((await row()).stage, CaptureStage.draft);
    expect(find.text('Not sent yet (1)'), findsOneWidget, reason: 'an undone scan must not disappear');
    expect(find.text('Saved on this phone (1)'), findsNothing);

    // Send again with the same type.
    await tester.tap(find.text('Send'));
    await settle();
    await tester.tap(find.text('Yes, it is'));
    await settle();
    expect((await row()).stage, CaptureStage.sealed);
    expect(find.text('Saved on this phone (1)'), findsOneWidget);

    // Undo, then send again as another type: the sealed text names the new contract.
    await tester.tap(find.text('Undo'));
    await settle();
    await tester.tap(find.text('Send'));
    await settle();
    await tester.tap(find.text('Change type'));
    await settle();
    await tester.tap(find.text('Pump'));
    await settle();
    final resealed = await row();
    expect((resealed.stage, resealed.typeName), (CaptureStage.sealed, 'Pump'));
    expect(String.fromCharCodes(resealed.sealedText!), contains('"contract_id":"c2"'));

    await tester.runAsync(() async {
      await store.db.close();
      await tmp.delete(recursive: true);
    });
  });
}
