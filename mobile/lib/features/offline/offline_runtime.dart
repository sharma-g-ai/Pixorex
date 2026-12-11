/// Opens the offline queue's pieces once per process: the SQLCipher database, the vault, the
/// capture service and the sender. Used by the app and by the WorkManager task.
library;

import 'dart:io';

import 'package:path/path.dart' as p;
import 'package:path_provider/path_provider.dart';

import '../../core/api_client.dart';
import '../../core/secure_store.dart';
import 'capture_service.dart';
import 'draft_store.dart';
import 'ocr_reader.dart';
import 'offline_api.dart';
import 'offline_models.dart';
import 'sender.dart';
import 'vault.dart';

class OfflineRuntime {
  OfflineRuntime({required this.store, required this.vault, required this.api, required this.reader})
      : capture = OfflineCaptureService(store: store, vault: vault, reader: reader);

  final DraftStore store;
  final Vault vault;
  final OfflineApi api;
  final TextReader reader;
  final OfflineCaptureService capture;

  static const _userKey = 'offline.current_user';

  /// The app's runtime: files under the app's private support folder (not backed up to
  /// external storage, removed with the app).
  static Future<OfflineRuntime> open({
    required SecureStore secure,
    required ApiClient api,
    TextReader? reader,
    bool sharedDb = true,
  }) async {
    final keys = OfflineKeys(secure);
    final root = Directory(p.join((await getApplicationSupportDirectory()).path, 'offline'));
    await root.create(recursive: true);
    final db = await openOfflineDatabase(p.join(root.path, 'queue.db'), await keys.dbPassword(), shared: sharedDb);
    return OfflineRuntime(
      store: DraftStore(db),
      vault: Vault(Directory(p.join(root.path, 'files')), keys),
      api: OfflineApi(api),
      reader: reader ?? MlKitTextReader(),
    );
  }

  OfflineSender sender(String owner) => OfflineSender(store: store, vault: vault, api: api, owner: owner);

  /// The signed-in technician, so the background task knows whose queue to send.
  Future<void> rememberUser(String userId) => store.putCache(_userKey, userId);
  Future<String?> rememberedUser() async => (await store.getCache(_userKey))?.json as String?;

  /// Refreshes the unit's types while online (sign-in, resume, unit switch); falls back to the
  /// cached list when offline. Null when there is neither.
  Future<({List<OfflineType> types, DateTime fetchedAt})?> types(String buId, {bool refresh = true}) async {
    final key = 'types:$buId';
    if (refresh) {
      try {
        final fresh = await api.types(buId);
        await store.putCache(key, [for (final t in fresh) t.toJson()]);
      } catch (_) {
        // Offline or refused: the cached list below still lets a capture start.
      }
    }
    final cached = await store.getCache(key);
    if (cached == null) return null;
    return (
      types: [for (final t in cached.json! as List) OfflineType.fromJson(t as Map<String, dynamic>)],
      fetchedAt: cached.fetchedAt,
    );
  }

  /// Any JSON the capture screens need offline (e.g. the location tree), cached the same way.
  Future<Object?> cachedJson(String key, Future<Object> Function() fetch, {bool refresh = true}) async {
    if (refresh) {
      try {
        await store.putCache(key, await fetch());
      } catch (_) {}
    }
    return (await store.getCache(key))?.json;
  }

  Future<void> close() async {
    await reader.close();
    await store.db.close();
  }
}
