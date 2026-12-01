import 'dart:convert';

import 'package:crypto/crypto.dart';
import 'package:uuid/uuid.dart';

import '../../core/api_client.dart';
import '../../core/api_exception.dart';
import '../../core/india_time.dart';
import '../review/delegated_models.dart';
import 'capture_models.dart';
import 'scan_models.dart';

/// The scan endpoints the app calls (docs/mobile-api.md sections 5-6).
/// Online only: the offline queue is a separate piece of work.
class ScanRepository {
  ScanRepository(this._api, {this.buId});
  final ApiClient _api;

  /// The unit the technician works in: My Scans (and Home) show only its scans. Null: all units.
  final String? buId;
  static const _uuid = Uuid();

  /// Max photo size the API accepts (contract 2.22).
  static const maxPhotoBytes = 2 * 1024 * 1024;

  // ---- what the technician picks before capturing -------------------------------------

  /// Published types only, with their fields (contract 2.10), every page.
  Future<List<EquipmentType>> equipmentTypes(String buId) async {
    final types = <EquipmentType>[];
    String? cursor;
    do {
      final page = Page.fromJson(
        await _api.get('/business-units/$buId/equipment-types',
            query: {'status': 'published', 'include': 'fields', 'limit': '100', 'cursor': cursor}),
        EquipmentType.fromJson,
      );
      types.addAll(page.items);
      cursor = page.nextCursor;
    } while (cursor != null);
    return types;
  }

  /// Contract 2.9: the tree frozen at publish.
  Future<LocationTree> publishedLocations(String buId) async =>
      LocationTree.fromJson(await _api.get('/business-units/$buId/locations/published'));

  // ---- capture -------------------------------------------------------------------------

  /// Contract 2.21. [clientCaptureId] is made when the photos are taken and doubles as the
  /// Idempotency-Key, so sending it again after a lost connection returns the same scan.
  Future<Scan> createScan({
    required String buId,
    required String clientCaptureId,
    required String equipmentTypeId,
    required String locationNodeId,
    required int photoCount,
    required DateTime capturedAt,
    String? retakeOfScanId,
  }) async =>
      Scan.fromJson(await _api.post(
        '/business-units/$buId/scans',
        idempotencyKey: clientCaptureId,
        body: {
          'client_capture_id': clientCaptureId,
          'equipment_type_id': equipmentTypeId,
          'location_node_id': locationNodeId,
          'photo_count': photoCount,
          'captured_at': capturedAt.toUtc().toIso8601String(),
          'retake_of_scan_id': ?retakeOfScanId,
        },
      ));

  /// AUTO SCHEMA SELECTION (contracts/slice-s3-auto-schema-selection.yaml): createScan
  /// without a type. The scan starts as "Other equipment"; the type is selected from the photos.
  Future<Scan> createScanAutoType({
    required String buId,
    required String clientCaptureId,
    required String locationNodeId,
    required int photoCount,
    required DateTime capturedAt,
    String? retakeOfScanId,
  }) async =>
      Scan.fromJson(await _api.post(
        '/business-units/$buId/scans/auto-type',
        idempotencyKey: clientCaptureId,
        body: {
          'client_capture_id': clientCaptureId,
          'location_node_id': locationNodeId,
          'photo_count': photoCount,
          'captured_at': capturedAt.toUtc().toIso8601String(),
          'retake_of_scan_id': ?retakeOfScanId,
        },
      ));

  /// AUTO SCHEMA SELECTION: how the type was selected; null when the technician chose it
  /// (404).
  Future<TypeSelection?> typeSelection(String scanId) async {
    try {
      return TypeSelection.fromJson(await _api.get('/scans/$scanId/type-selection'));
    } on ApiException catch (e) {
      if (e.status == 404) return null;
      rethrow;
    }
  }

  /// Contract 2.22: raw JPEG with an RFC 9530 digest. Sending a number again replaces it.
  Future<void> uploadPhoto(String scanId, int photoNo, List<int> jpeg) => _api.putBytes(
        '/scans/$scanId/photos/$photoNo',
        jpeg,
        headers: {'Content-Type': 'image/jpeg', 'Content-Digest': contentDigest(jpeg)},
      );

  /// Contract 2.23: queues the AI extraction (the API writes the outbox event). Safe to repeat.
  Future<void> confirmUpload(String scanId) => _api.post('/scans/$scanId/upload-complete');

  /// Contract 3.28: the scan's events, oldest first, and where it is now.
  Future<ScanHistory> history(String scanId) async => ScanHistory.fromJson(await _api.get('/scans/$scanId/history'));

  /// Contract 2.24. Poll until [Scan.isSettled]: there is no push.
  Future<Scan> scan(String scanId) async => Scan.fromJson(await _api.get('/scans/$scanId'));

  // ---- after extraction ----------------------------------------------------------------

  /// Contract 2.25, only when `failed`.
  Future<void> retry(String scanId) =>
      _api.post('/scans/$scanId/retry-extraction', idempotencyKey: _uuid.v4());

  /// Contract 2.26, only when `ready_to_review`: read again as another type (type mismatch).
  Future<void> reExtract(String scanId, String equipmentTypeId) => _api.post(
        '/scans/$scanId/re-extract',
        idempotencyKey: _uuid.v4(),
        body: {'equipment_type_id': equipmentTypeId},
      );

  /// AUTO SCHEMA SELECTION (gaps fix, 1 Dec 2026): the type chosen after the selection asked.
  /// The asked attempt runs again with it: no new attempt is used.
  Future<void> chooseType(String scanId, String equipmentTypeId) => _api.post(
        '/scans/$scanId/type-selection/choice',
        idempotencyKey: _uuid.v4(),
        body: {'equipment_type_id': equipmentTypeId},
      );

  /// Contract 2.27, only before submitting.
  Future<void> discard(String scanId) => _api.post('/scans/$scanId/discard');

  /// Contract 3.2. [fields] are the `FieldVerdict` maps (section 6). Keep [idempotencyKey]
  /// for one press of Submit so a retry after a lost answer isn't a second revision.
  Future<Map<String, dynamic>> submitRevision(
    String scanId, {
    required List<Map<String, dynamic>> fields,
    required String idempotencyKey,
    bool submitAnyway = false,
  }) =>
      _api.post(
        '/scans/$scanId/revisions',
        idempotencyKey: idempotencyKey,
        body: {'fields': fields, 'submit_anyway': submitAnyway},
      );

  // ---- My Scans ------------------------------------------------------------------------

  /// Contract 3.1, newest change first. [tab]: `needs_action`, `in_progress`, `approved`,
  /// or null for all. [from] filters on the capture date.
  Future<Page<MyScan>> myScans({String? tab, DateTime? from, String? q, String? cursor, int limit = 25}) async =>
      Page.fromJson(
        await _api.get('/me/scans', query: {
          'tab': tab,
          'bu_id': buId,
          'from': from == null ? null : _date(from),
          'q': q,
          'cursor': cursor,
          'limit': '$limit',
        }),
        MyScan.fromJson,
      );

  // ---- delegated review: scans a BU Admin gave me to approve or reject ------------------

  /// Contract 3.15: my active batches (one page is plenty: a technician has a few at most).
  Future<List<ReviewBatch>> myReviewBatches() async =>
      Page.fromJson(await _api.get('/me/review-batches', query: {'limit': '50'}), ReviewBatch.fromJson).items;

  /// Contract 3.11: one batch with its scans.
  Future<(ReviewBatch, List<Assignment>)> reviewBatch(String batchId) async {
    final j = await _api.get('/review-batches/$batchId');
    return (
      ReviewBatch.fromJson(j['batch'] as Map<String, dynamic>),
      (j['assignments'] as List).map((e) => Assignment.fromJson(e as Map<String, dynamic>)).toList(),
    );
  }

  /// Contract 3.21: "Got it" on a changed decision (T 77) marks its notification read.
  Future<void> markNotificationRead(String notificationId) =>
      _api.post('/me/notifications/$notificationId/read');

  /// Contract 3.4: the scan as submitted, read only.
  Future<DelegatedScan> scanReview(String scanId) async =>
      DelegatedScan.fromJson(await _api.get('/scans/$scanId/review'));

  /// Contract 3.5. Keep [idempotencyKey] for one decision so a retry isn't a second one.
  /// [rejectCategory] is required when rejecting; [note] is sent as typed (O-21 is open).
  Future<void> decide(
    String scanId, {
    required bool approve,
    required String idempotencyKey,
    String? rejectCategory,
    String? note,
  }) =>
      _api.post(
        '/scans/$scanId/decisions',
        idempotencyKey: idempotencyKey,
        body: approve
            ? {'decision': 'approved'}
            : {'decision': 'rejected', 'reject_category': rejectCategory, 'note': note},
      );
}

/// The Indian day of an instant, YYYY-MM-DD.
String _date(DateTime d) => istDay(d);

/// `sha-256=:<base64>:` (RFC 9530), checked by the API against the body.
String contentDigest(List<int> bytes) => 'sha-256=:${base64.encode(sha256.convert(bytes).bytes)}:';
