/// Encrypted files for offline captures: every photo is AES-256-GCM encrypted before it touches
/// the disk, and nothing in plain form is ever written.
///
/// A0 (human review): the keys live in the platform secure store (Keystore / Keychain) through
/// [SecureStore]. This file only adds two new entries; it does not change secure_store.dart.
library;

import 'dart:convert';
import 'dart:io';
import 'dart:math';
import 'dart:typed_data';

import 'package:cryptography/cryptography.dart';
import 'package:path/path.dart' as p;

import '../../core/secure_store.dart';

/// The two offline keys, created on first use: one for files, one for the SQLCipher database.
class OfflineKeys {
  OfflineKeys(this._store, {Random? random}) : _random = random ?? Random.secure();
  final SecureStore _store;
  final Random _random;

  static const fileKeyName = 'pixorex.offline.file_key.v1';
  static const dbKeyName = 'pixorex.offline.db_key.v1';

  Future<SecretKey> fileKey() async => SecretKey(await _bytes(fileKeyName));

  /// SQLCipher passphrase (hex, so it never needs quoting).
  Future<String> dbPassword() async =>
      (await _bytes(dbKeyName)).map((b) => b.toRadixString(16).padLeft(2, '0')).join();

  Future<List<int>> _bytes(String name) async {
    final stored = await _store.read(name);
    if (stored != null) return base64.decode(stored);
    final fresh = List<int>.generate(32, (_) => _random.nextInt(256));
    await _store.write(name, base64.encode(fresh));
    return fresh;
  }

  /// Sign-out on this phone: without the keys, every file and the database are unreadable.
  Future<void> forget() async {
    await _store.delete(fileKeyName);
    await _store.delete(dbKeyName);
  }
}

class VaultException implements Exception {
  VaultException(this.message);
  final String message;
  @override
  String toString() => 'VaultException: $message';
}

/// Files under one folder, each `nonce(12) | ciphertext | mac(16)`. The associated data binds a
/// file to its capture and slot, so a file copied to another slot fails to open.
class Vault {
  Vault(this.dir, this._keys);
  final Directory dir;
  final OfflineKeys _keys;
  final _gcm = AesGcm.with256bits();

  static String photoName(String localId, int photoNo) => '$localId-p$photoNo.enc';
  static String photoAad(String localId, int photoNo) => 'pixorex/photo/v1/$localId/$photoNo';

  File _file(String name) {
    if (name.contains('/') || name.contains(r'\') || name.startsWith('.')) {
      throw VaultException('bad file name');
    }
    return File(p.join(dir.path, name));
  }

  Future<void> put(String name, Uint8List plain, {required String aad}) async {
    await dir.create(recursive: true);
    final box = await _gcm.encrypt(
      plain,
      secretKey: await _keys.fileKey(),
      aad: utf8.encode(aad),
    );
    final target = _file(name);
    final tmp = File('${target.path}.tmp');
    await tmp.writeAsBytes(box.concatenation(), flush: true);
    await tmp.rename(target.path); // the slot is either the old file or the whole new one
  }

  Future<Uint8List> get(String name, {required String aad}) async {
    final file = _file(name);
    if (!await file.exists()) throw VaultException('missing $name');
    final data = await file.readAsBytes();
    if (data.length < _gcm.nonceLength + _gcm.macAlgorithm.macLength) {
      throw VaultException('$name is truncated');
    }
    final box = SecretBox.fromConcatenation(
      data,
      nonceLength: _gcm.nonceLength,
      macLength: _gcm.macAlgorithm.macLength,
    );
    try {
      final plain = await _gcm.decrypt(box, secretKey: await _keys.fileKey(), aad: utf8.encode(aad));
      return Uint8List.fromList(plain);
    } on SecretBoxAuthenticationError {
      throw VaultException('$name failed its integrity check');
    }
  }

  Future<void> delete(String name) async {
    final file = _file(name);
    if (await file.exists()) await file.delete();
  }

  Future<bool> exists(String name) => _file(name).exists();

  /// Bytes on disk, for the device budget.
  Future<int> bytesUsed() async {
    if (!await dir.exists()) return 0;
    var total = 0;
    await for (final e in dir.list()) {
      if (e is File) total += await e.length();
    }
    return total;
  }
}
