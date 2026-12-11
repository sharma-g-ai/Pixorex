/// The phone's offline queue: captures, their photo slots, the sender lease and the type cache,
/// in one SQLCipher database (encrypted with the key from [OfflineKeys]).
///
/// The store takes an open [Database], so tests use sqflite_common_ffi in memory and the app
/// opens SQLCipher with [openOfflineDatabase].
library;

import 'dart:convert';
import 'dart:typed_data';

import 'package:sqflite_common/sqlite_api.dart';
import 'package:sqflite_sqlcipher/sqflite.dart' as cipher;

import '../../core/oidc_client.dart';
import '../../core/token_refresher.dart';
import 'offline_models.dart';

const _schemaVersion = 1;

Future<void> createOfflineSchema(Database db, int version) async {
  final batch = db.batch()
    ..execute('''
      CREATE TABLE capture (
        local_id TEXT PRIMARY KEY,
        client_capture_id TEXT NOT NULL UNIQUE,
        user_id TEXT NOT NULL,
        bu_id TEXT NOT NULL,
        type_id TEXT NOT NULL,
        type_name TEXT NOT NULL,
        contract_id TEXT NOT NULL,
        type_confirmed INTEGER NOT NULL DEFAULT 0,
        location_node_id TEXT NOT NULL,
        location_path TEXT NOT NULL,
        retake_of_scan_id TEXT,
        captured_at TEXT NOT NULL,
        stage TEXT NOT NULL,
        unreadable_reason TEXT,
        sealed_text BLOB,
        sealed_sha256 TEXT,
        scan_id TEXT,
        record_no TEXT,
        text_received INTEGER NOT NULL DEFAULT 0,
        held_code TEXT,
        held_detail TEXT,
        tries INTEGER NOT NULL DEFAULT 0,
        next_try_at INTEGER NOT NULL DEFAULT 0,
        created_at INTEGER NOT NULL,
        updated_at INTEGER NOT NULL
      )''')
    ..execute('''
      CREATE TABLE photo (
        local_id TEXT NOT NULL REFERENCES capture(local_id) ON DELETE CASCADE,
        photo_no INTEGER NOT NULL,
        sha256 TEXT NOT NULL,
        bytes INTEGER NOT NULL,
        ocr_json TEXT NOT NULL,
        uploaded INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY (local_id, photo_no)
      )''')
    ..execute('CREATE TABLE lease (name TEXT PRIMARY KEY, owner TEXT NOT NULL, expires_at INTEGER NOT NULL)')
    ..execute('CREATE TABLE cache (key TEXT PRIMARY KEY, json TEXT NOT NULL, fetched_at INTEGER NOT NULL)')
    ..execute('CREATE INDEX capture_queue ON capture (stage, created_at)');
  await batch.commit(noResult: true);
}

Future<void> _configure(Database db) async {
  await db.execute('PRAGMA foreign_keys = ON');
  // The app and the WorkManager task each hold a connection: wait for the other's write
  // instead of failing with "database is locked". The sender lease keeps sends apart.
  await db.rawQuery('PRAGMA busy_timeout = 5000');
}

/// The app's database: SQLCipher, keyed with [password]. Never call this with a plain sqflite.
///
/// [shared]: the app's one connection. The WorkManager task runs in the same Android process
/// and must open its own ([shared] false): closing a shared connection closes it for the app.
Future<Database> openOfflineDatabase(String path, String password, {bool shared = true}) => cipher.openDatabase(
      path,
      password: password,
      version: _schemaVersion,
      onConfigure: _configure,
      onCreate: createOfflineSchema,
      singleInstance: shared,
    );

/// Options for any [DatabaseFactory] (tests: sqflite_common_ffi).
OpenDatabaseOptions offlineDatabaseOptions({bool shared = true}) => OpenDatabaseOptions(
      version: _schemaVersion,
      onConfigure: _configure,
      onCreate: createOfflineSchema,
      singleInstance: shared,
    );

class LocalCapture {
  LocalCapture(this._row);
  final Map<String, Object?> _row;

  String get localId => _row['local_id']! as String;
  String get clientCaptureId => _row['client_capture_id']! as String;
  String get userId => _row['user_id']! as String;
  String get buId => _row['bu_id']! as String;
  String get typeId => _row['type_id']! as String;
  String get typeName => _row['type_name']! as String;
  String get contractId => _row['contract_id']! as String;
  bool get typeConfirmed => _row['type_confirmed'] == 1;
  String get locationNodeId => _row['location_node_id']! as String;
  String get locationPath => _row['location_path']! as String;
  String? get retakeOfScanId => _row['retake_of_scan_id'] as String?;
  DateTime get capturedAt => DateTime.parse(_row['captured_at']! as String);
  CaptureStage get stage => stageFrom(_row['stage']! as String);
  String? get unreadableReason => _row['unreadable_reason'] as String?;
  Uint8List? get sealedText => _row['sealed_text'] as Uint8List?;
  String? get sealedSha256 => _row['sealed_sha256'] as String?;
  String? get scanId => _row['scan_id'] as String?;
  String? get recordNo => _row['record_no'] as String?;
  bool get textReceived => _row['text_received'] == 1;
  String? get heldCode => _row['held_code'] as String?;
  String? get heldDetail => _row['held_detail'] as String?;
  int get tries => _row['tries']! as int;
  DateTime get createdAt => DateTime.fromMillisecondsSinceEpoch(_row['created_at']! as int);

  /// Undo and discard work until the server has the text.
  bool get canUndo =>
      !textReceived &&
      (stage == CaptureStage.draft || stage == CaptureStage.sealed || stage == CaptureStage.held);
}

class LocalPhoto {
  const LocalPhoto({
    required this.photoNo,
    required this.sha256,
    required this.bytes,
    required this.text,
    required this.uploaded,
  });
  final int photoNo;
  final String sha256;
  final int bytes;
  final PhotoText text;
  final bool uploaded;
}

class DraftStore {
  DraftStore(this.db, {DateTime Function()? clock}) : _now = clock ?? DateTime.now;
  final Database db;
  final DateTime Function() _now;

  int get _ms => _now().millisecondsSinceEpoch;

  // ------------------------------------------------------------ captures

  Future<void> insertCapture({
    required String localId,
    required String clientCaptureId,
    required String userId,
    required String buId,
    required OfflineType type,
    required String locationNodeId,
    required String locationPath,
    required DateTime capturedAt,
    String? retakeOfScanId,
  }) async {
    final now = _ms;
    await db.insert('capture', {
      'local_id': localId,
      'client_capture_id': clientCaptureId,
      'user_id': userId,
      'bu_id': buId,
      'type_id': type.typeId,
      'type_name': type.name,
      'contract_id': type.contractId,
      'location_node_id': locationNodeId,
      'location_path': locationPath,
      'retake_of_scan_id': retakeOfScanId,
      'captured_at': capturedAt.toUtc().toIso8601String(),
      'stage': CaptureStage.draft.name,
      'created_at': now,
      'updated_at': now,
    });
  }

  Future<LocalCapture?> capture(String localId, {DatabaseExecutor? tx}) async {
    final rows = await (tx ?? db).query('capture', where: 'local_id = ?', whereArgs: [localId]);
    return rows.isEmpty ? null : LocalCapture(rows.first);
  }

  Future<void> update(String localId, Map<String, Object?> values, {DatabaseExecutor? tx}) =>
      (tx ?? db).update('capture', {...values, 'updated_at': _ms},
          where: 'local_id = ?', whereArgs: [localId]);

  /// Everything a technician still owns on this phone (not done, not discarded).
  Future<List<LocalCapture>> open(String userId) async {
    final rows = await db.query('capture',
        where: "user_id = ? AND stage NOT IN ('done', 'discarded')",
        whereArgs: [userId],
        orderBy: 'created_at');
    return rows.map(LocalCapture.new).toList();
  }

  Future<List<LocalCapture>> all(String userId) async {
    final rows = await db.query('capture',
        where: "user_id = ? AND stage != 'discarded'", whereArgs: [userId], orderBy: 'created_at DESC');
    return rows.map(LocalCapture.new).toList();
  }

  /// What the sender should try now, oldest first: held scans are skipped.
  Future<List<LocalCapture>> due(String userId) async {
    final rows = await db.query('capture',
        where: "user_id = ? AND stage IN ('sealed', 'textReceived') AND next_try_at <= ?",
        whereArgs: [userId, _ms],
        orderBy: 'created_at');
    return rows.map(LocalCapture.new).toList();
  }

  Future<int> countOpen(String userId) async {
    final rows = await db.rawQuery(
        "SELECT count(*) AS n FROM capture WHERE user_id = ? AND stage NOT IN ('done', 'discarded')",
        [userId]);
    return rows.first['n']! as int;
  }

  Future<void> deleteCapture(String localId, {DatabaseExecutor? tx}) =>
      (tx ?? db).delete('capture', where: 'local_id = ?', whereArgs: [localId]);

  // ------------------------------------------------------------ photos

  Future<void> putPhoto(String localId, int photoNo, String sha256, int bytes, PhotoText text) =>
      db.insert(
          'photo',
          {
            'local_id': localId,
            'photo_no': photoNo,
            'sha256': sha256,
            'bytes': bytes,
            'ocr_json': jsonEncode(text.toJson()),
          },
          conflictAlgorithm: ConflictAlgorithm.replace);

  Future<void> setPhotoText(String localId, int photoNo, PhotoText text) => db.update(
      'photo', {'ocr_json': jsonEncode(text.toJson())},
      where: 'local_id = ? AND photo_no = ?', whereArgs: [localId, photoNo]);

  Future<void> removePhoto(String localId, int photoNo) =>
      db.delete('photo', where: 'local_id = ? AND photo_no = ?', whereArgs: [localId, photoNo]);

  Future<List<LocalPhoto>> photos(String localId) async {
    final rows = await db.query('photo',
        where: 'local_id = ?', whereArgs: [localId], orderBy: 'photo_no');
    return [
      for (final r in rows)
        LocalPhoto(
          photoNo: r['photo_no']! as int,
          sha256: r['sha256']! as String,
          bytes: r['bytes']! as int,
          text: PhotoText.fromJson(jsonDecode(r['ocr_json']! as String) as Map<String, dynamic>),
          uploaded: r['uploaded'] == 1,
        ),
    ];
  }

  Future<void> markUploaded(String localId, int photoNo) => db.update(
      'photo', {'uploaded': 1},
      where: 'local_id = ? AND photo_no = ?', whereArgs: [localId, photoNo]);

  // ------------------------------------------------------------ lease

  /// One sender at a time across the app and WorkManager (they share this database file).
  /// Returns true when [owner] holds the lease for [ttl] from now: it was free, ran out, or is
  /// already [owner]'s (renewed).
  ///
  /// One statement, no transaction: on Android every connection in the process runs on the
  /// plugin's one thread, so a transaction would hold the write lock between calls and the
  /// other connection's busy wait would block the very thread that has to commit it.
  Future<bool> takeLease(String owner, Duration ttl, {String name = 'sender'}) async {
    final now = _ms;
    final changed = await db.rawUpdate(
      'INSERT INTO lease (name, owner, expires_at) VALUES (?, ?, ?) '
      'ON CONFLICT(name) DO UPDATE SET owner = excluded.owner, expires_at = excluded.expires_at '
      'WHERE lease.owner = excluded.owner OR lease.expires_at <= ?',
      [name, owner, now + ttl.inMilliseconds, now],
    );
    return changed > 0;
  }

  Future<void> releaseLease(String owner, {String name = 'sender'}) =>
      db.delete('lease', where: 'name = ? AND owner = ?', whereArgs: [name, owner]);

  /// The token-refresh lock for [who] ('app' or 'background'): the same lease table, so it holds
  /// across the app and the WorkManager isolate. [ttl] outlasts a slow refresh; a holder that
  /// died frees it when it runs out. [wait] is shorter than [ttl]: a waiter gives up as offline
  /// (the app then opens from its cached profile) rather than sit on a lease nobody will free.
  RefreshLock refreshLock(String who,
          {Duration ttl = const Duration(seconds: 60),
          Duration poll = const Duration(milliseconds: 200),
          Duration wait = const Duration(seconds: 30)}) =>
      LeaseRefreshLock._(this, who, ttl, poll, wait);

  // ------------------------------------------------------------ cache

  Future<void> putCache(String key, Object json) => db.insert(
      'cache', {'key': key, 'json': jsonEncode(json), 'fetched_at': _ms},
      conflictAlgorithm: ConflictAlgorithm.replace);

  Future<({Object? json, DateTime fetchedAt})?> getCache(String key) async {
    final rows = await db.query('cache', where: 'key = ?', whereArgs: [key]);
    if (rows.isEmpty) return null;
    return (
      json: jsonDecode(rows.first['json']! as String),
      fetchedAt: DateTime.fromMillisecondsSinceEpoch(rows.first['fetched_at']! as int),
    );
  }
}

/// Lease name of the token-refresh lock.
const refreshLeaseName = 'token-refresh';

class LeaseRefreshLock implements RefreshLock {
  LeaseRefreshLock._(this._store, this._who, this._ttl, this._poll, this._wait);
  final DraftStore _store;
  final String _who;
  final Duration _ttl, _poll, _wait;
  static var _seq = 0;

  @override
  Future<T> hold<T>(Future<T> Function() body) async {
    // A new owner each time, so two holds from the same side never both get in.
    final owner = '$_who-${DateTime.now().microsecondsSinceEpoch}-${_seq++}';
    final giveUp = DateTime.now().add(_wait);
    while (!await _tryTake(owner)) {
      if (DateTime.now().isAfter(giveUp)) {
        throw OidcException(OidcFailure.failed, 'token refresh busy');
      }
      await Future<void>.delayed(_poll);
    }
    try {
      return await body();
    } finally {
      try {
        await _store.releaseLease(owner, name: refreshLeaseName);
      } on DatabaseException {
        // Still busy: the lease frees itself after [_ttl].
      }
    }
  }

  /// "database is locked" (the other connection is writing past busy_timeout) counts as taken:
  /// try again, never fail the caller with a database error.
  Future<bool> _tryTake(String owner) async {
    try {
      return await _store.takeLease(owner, _ttl, name: refreshLeaseName);
    } on DatabaseException {
      return false;
    }
  }
}
