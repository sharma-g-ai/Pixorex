// The WorkManager task runs in the app's Android process. Found on the phone: when it shared the
// app's database connection, closing it at the end closed the app's ("database_closed").
import 'dart:io';

import 'package:flutter_test/flutter_test.dart';
import 'package:pixorex_mobile/features/offline/draft_store.dart';
import 'package:sqflite_common_ffi/sqflite_ffi.dart';

void main() {
  sqfliteFfiInit();
  late Directory tmp;
  late String path;

  setUp(() async {
    tmp = await Directory.systemTemp.createTemp('pixorex-conn-');
    path = '${tmp.path}/queue.db';
  });
  tearDown(() => tmp.delete(recursive: true));

  test('a shared second open is the same connection: closing it closes the app\'s', () async {
    final app = await databaseFactoryFfi.openDatabase(path, options: offlineDatabaseOptions());
    final background = await databaseFactoryFfi.openDatabase(path, options: offlineDatabaseOptions());
    await background.close();
    expect(() => app.query('lease'), throwsA(isA<DatabaseException>()));
  });

  test('GIVEN the background task has its own connection WHEN it closes THEN the app keeps working, '
      'and the lease still keeps the two senders apart', () async {
    final app = DraftStore(await databaseFactoryFfi.openDatabase(path, options: offlineDatabaseOptions()));
    final background = DraftStore(
        await databaseFactoryFfi.openDatabase(path, options: offlineDatabaseOptions(shared: false)));

    expect(await background.takeLease('background', const Duration(minutes: 2)), isTrue);
    expect(await app.takeLease('app', const Duration(minutes: 2)), isFalse);
    await background.releaseLease('background');
    await background.db.close();

    expect(await app.takeLease('app', const Duration(minutes: 2)), isTrue);
    expect(await app.countOpen('u1'), 0);
    await app.db.close();
  });
}
