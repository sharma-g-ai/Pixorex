// The queue's lease (one sender at a time; also the token-refresh lock) across the app's and the
// WorkManager task's connections to the same database file. On Android every connection in the
// process runs on one shared plugin thread, so a lease taken in a multi-statement transaction
// holds the write lock between calls and stalls the other connections (seen on the phone: the
// app waited about 4.5 minutes at launch). takeLease is one statement, so the same rules must
// hold without a transaction.
import 'dart:io';

import 'package:flutter_test/flutter_test.dart';
import 'package:pixorex_mobile/features/offline/draft_store.dart';
import 'package:sqflite_common_ffi/sqflite_ffi.dart';

void main() {
  late Directory dir;
  late DraftStore app;
  late DraftStore background;
  var now = DateTime.utc(2026, 12, 11, 9);

  setUp(() async {
    sqfliteFfiInit();
    dir = await Directory.systemTemp.createTemp('oq_lease');
    final path = '${dir.path}/queue.db';
    // Two connections to one file, as the app and the WorkManager task open it.
    app = DraftStore(await databaseFactoryFfi.openDatabase(path, options: offlineDatabaseOptions(shared: false)),
        clock: () => now);
    background = DraftStore(
        await databaseFactoryFfi.openDatabase(path, options: offlineDatabaseOptions(shared: false)),
        clock: () => now);
  });

  tearDown(() async {
    await app.db.close();
    await background.db.close();
    await dir.delete(recursive: true);
  });

  const ttl = Duration(minutes: 2);

  test('GIVEN no lease WHEN taken THEN it is held', () async {
    expect(await app.takeLease('app', ttl), isTrue);
  });

  test('GIVEN the other side holds it WHEN taken THEN refused, and the holder keeps it', () async {
    expect(await background.takeLease('background', ttl), isTrue);

    expect(await app.takeLease('app', ttl), isFalse);
    final rows = await app.db.query('lease', where: 'name = ?', whereArgs: ['sender']);
    expect(rows.single['owner'], 'background');
  });

  test('GIVEN the holder takes it again WHEN still held THEN renewed to a later expiry', () async {
    expect(await app.takeLease('app', ttl), isTrue);
    now = now.add(const Duration(minutes: 1));

    expect(await app.takeLease('app', ttl), isTrue);
    final rows = await app.db.query('lease');
    expect(rows.single['expires_at'], now.add(ttl).millisecondsSinceEpoch);
  });

  test('GIVEN the holder died WHEN its lease ran out THEN the other side takes it', () async {
    expect(await background.takeLease('background', ttl), isTrue);
    now = now.add(ttl);

    expect(await app.takeLease('app', ttl), isTrue);
    expect(await background.takeLease('background', ttl), isFalse);
  });

  test('GIVEN leases with different names WHEN taken THEN they do not block each other', () async {
    expect(await app.takeLease('app', ttl), isTrue);
    expect(await background.takeLease('background', ttl, name: 'token-refresh'), isTrue);
  });

  test('GIVEN released WHEN the other side asks THEN it gets it; a release by a non-holder does nothing',
      () async {
    expect(await app.takeLease('app', ttl), isTrue);
    await background.releaseLease('background');
    expect(await background.takeLease('background', ttl), isFalse);

    await app.releaseLease('app');
    expect(await background.takeLease('background', ttl), isTrue);
  });

  test('GIVEN many owners on two connections WHEN they race THEN exactly one holds it', () async {
    final results = await Future.wait([
      for (var i = 0; i < 20; i++) (i.isEven ? app : background).takeLease('owner-$i', ttl),
    ]);

    expect(results.where((r) => r), hasLength(1));
  });

  test('GIVEN a lease WHEN taken THEN no transaction is used (one statement, no lock held between '
      'calls)', () async {
    final source = await File('lib/features/offline/draft_store.dart').readAsString();
    final start = source.indexOf('Future<bool> takeLease(');
    final end = source.indexOf('Future<void> releaseLease(', start);
    expect(start, isNonNegative);

    expect(source.substring(start, end), isNot(contains('transaction')));
  });
}
