/// The offline capture pilot's calls (contracts/slice-oq-offline-capture.yaml).
library;

import 'dart:typed_data';

import '../../core/api_client.dart';
import '../scan/scan_repository.dart' show contentDigest;
import 'draft_store.dart';
import 'offline_models.dart';

class OfflineApi {
  OfflineApi(this._api);
  final ApiClient _api;

  /// True only when the Pixorex API itself answers. A captive Wi-Fi portal answers with its own
  /// page (or a redirect to it), which counts as offline.
  Future<bool> reachable() async {
    try {
      final json = await _api.get('/health', authenticated: false);
      return json['status'] == 'ok';
    } catch (_) {
      return false;
    }
  }

  Future<List<OfflineType>> types(String buId) async {
    final json = await _api.get('/business-units/$buId/offline-types');
    return [for (final t in json['items'] as List) OfflineType.fromJson(t as Map<String, dynamic>)];
  }

  /// Step 1. Same [LocalCapture.clientCaptureId] again returns the first scan.
  Future<({String scanId, String recordNo})> createScan(LocalCapture c, int photoCount) async {
    final json = await _api.post(
      '/business-units/${c.buId}/offline-scans',
      idempotencyKey: c.clientCaptureId,
      body: {
        'client_capture_id': c.clientCaptureId,
        'equipment_type_id': c.typeId,
        'contract_id': c.contractId,
        'location_node_id': c.locationNodeId,
        'expected_photo_count': photoCount,
        'captured_at': c.capturedAt.toUtc().toIso8601String(),
        if (c.retakeOfScanId != null) 'retake_of_scan_id': c.retakeOfScanId,
      },
    );
    return (scanId: json['scan_id'] as String, recordNo: json['record_no'] as String);
  }

  /// Step 2: the sealed bytes, exactly as stored.
  Future<TextReceipt> sendText(String scanId, Uint8List sealed) async => TextReceipt.fromJson(
      await _api.postBytes('/scans/$scanId/ocr-extract', sealed,
          headers: {'Content-Type': 'application/json'}));

  /// Step 3: one audit photo; the server checks it against the digest the text declared.
  Future<void> uploadPhoto(String scanId, int photoNo, Uint8List jpeg) => _api.putBytes(
      '/scans/$scanId/audit-photos/$photoNo', jpeg,
      headers: {'Content-Type': 'image/jpeg', 'Content-Digest': contentDigest(jpeg)});

  /// Step 4.
  Future<PhotoReceipt> photosComplete(String scanId) async =>
      PhotoReceipt.fromJson(await _api.post('/scans/$scanId/photos-complete'));
}
