/// The scan repository with an offline cache: the capture screens get the unit's types and
/// published location tree from the API while online, and from the phone's cache offline.
library;

import '../../core/api_client.dart';
import '../../core/api_exception.dart';
import '../scan/capture_models.dart';
import '../scan/scan_repository.dart';
import 'offline_models.dart';
import 'offline_runtime.dart';

class OfflineScanRepository extends ScanRepository {
  OfflineScanRepository(this._api, this.runtime, {super.buId}) : super(_api);
  final ApiClient _api;
  final OfflineRuntime runtime;

  static String _locationsKey(String buId) => 'locations:$buId';

  /// Published types with their active contract (`offline-types`), cached for offline starts.
  @override
  Future<List<EquipmentType>> equipmentTypes(String buId) async {
    final cached = await runtime.types(buId);
    if (cached == null) throw ApiException.network();
    return [for (final t in cached.types) asEquipmentType(t)];
  }

  @override
  Future<LocationTree> publishedLocations(String buId) async {
    final json = await runtime.cachedJson(
        _locationsKey(buId), () => _api.get('/business-units/$buId/locations/published'));
    if (json == null) throw ApiException.network();
    return LocationTree.fromJson(json as Map<String, dynamic>);
  }

  /// Fills the cache while online (sign-in, unit switch, resume), so a scan can start offline.
  Future<void> prefetch(String buId) async {
    try {
      await equipmentTypes(buId);
      await publishedLocations(buId);
    } catch (_) {
      // Offline: whatever is cached stays.
    }
  }

  /// The cached type, with the contract a scan started offline pins.
  Future<OfflineType?> offlineType(String buId, String typeId) async =>
      (await runtime.types(buId, refresh: false))?.types.where((t) => t.typeId == typeId).firstOrNull;

  Future<List<OfflineType>> offlineTypes(String buId) async =>
      (await runtime.types(buId, refresh: false))?.types ?? const [];
}

EquipmentType asEquipmentType(OfflineType t) => EquipmentType(
      typeId: t.typeId,
      name: t.name,
      fields: [
        for (final f in t.fields)
          TypeField(
            fieldKey: f.fieldKey,
            label: f.label,
            dataType: f.dataType,
            isRequired: f.isRequired,
            description: f.description,
            options: f.options,
          ),
      ],
    );
