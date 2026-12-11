/// Capturing a scan with no connection: photos go into the vault, ML Kit reads them on the phone,
/// the technician confirms the type, and the scan is sealed for the sender.
library;

import 'dart:math' as math;
import 'dart:typed_data';

import 'package:crypto/crypto.dart' as crypto;
import 'package:uuid/uuid.dart';

import 'draft_store.dart';
import 'ocr_reader.dart';
import 'offline_models.dart';
import 'vault.dart';

class OfflineLimits {
  const OfflineLimits({
    this.maxOpen = 20,
    this.warnAt = 15,
    this.deviceBudgetBytes = 1 << 30,
    this.maxPhotos = 4,
  });

  /// Scans a technician may have on this phone that the server has not fully received.
  final int maxOpen;

  /// From this many, the capture screen warns that the phone should be synced soon.
  final int warnAt;

  /// Encrypted files this app may keep (all technicians on the phone).
  final int deviceBudgetBytes;
  final int maxPhotos;
}

/// Why a capture cannot start or continue; [code] is shown as a sentence by the screen.
class OfflineCaptureException implements Exception {
  const OfflineCaptureException(this.code, this.message);

  /// `limit-reached`, `storage-full`, `type-not-confirmed`, `no-photos`, `not-editable`,
  /// `sending-now`, `bad-slot`.
  final String code;
  final String message;
  @override
  String toString() => 'OfflineCaptureException($code)';
}

class StartedCapture {
  const StartedCapture(this.localId, {required this.openCount, required this.nearLimit});
  final String localId;
  final int openCount;
  final bool nearLimit;
}

class PhotoCheck {
  const PhotoCheck(this.text, this.warnings);
  final PhotoText text;

  /// Empty when the photo looks fine; otherwise the screen offers Retake or Keep (with a reason).
  final List<PreGateWarning> warnings;
}

String sha256Hex(List<int> bytes) => crypto.sha256.convert(bytes).toString();

class OfflineCaptureService {
  OfflineCaptureService({
    required this.store,
    required this.vault,
    required this.reader,
    this.limits = const OfflineLimits(),
    this.sidecar = const SidecarLimits(),
    this.preGate = const PreGateRules(),
    Uuid uuid = const Uuid(),
    DateTime Function()? clock,
  })  : _uuid = uuid, // ignore: prefer_initializing_formals
        _now = clock ?? DateTime.now;

  final DraftStore store;
  final Vault vault;
  final TextReader reader;
  final OfflineLimits limits;
  final SidecarLimits sidecar;
  final PreGateRules preGate;
  final Uuid _uuid;
  final DateTime Function() _now;

  /// Starts a capture with a type and its contract from the offline cache.
  Future<StartedCapture> start({
    required String userId,
    required String buId,
    required OfflineType type,
    required String locationNodeId,
    required String locationPath,
    String? retakeOfScanId,
  }) async {
    final open = await store.countOpen(userId);
    if (open >= limits.maxOpen) {
      throw OfflineCaptureException('limit-reached',
          'You have ${limits.maxOpen} scans waiting on this phone. Connect to send them first.');
    }
    if (await vault.bytesUsed() >= limits.deviceBudgetBytes) {
      throw const OfflineCaptureException(
          'storage-full', 'This phone has no room for more offline scans. Connect to send them first.');
    }
    final localId = _uuid.v4();
    await store.insertCapture(
      localId: localId,
      clientCaptureId: _uuid.v4(),
      userId: userId,
      buId: buId,
      type: type,
      locationNodeId: locationNodeId,
      locationPath: locationPath,
      capturedAt: _now(),
      retakeOfScanId: retakeOfScanId,
    );
    return StartedCapture(localId, openCount: open + 1, nearLimit: open + 1 >= limits.warnAt);
  }

  /// Stores a prepared JPEG (photo_prep.dart) in slot [photoNo], replacing a retaken one, and
  /// reads it on the phone. Slots are filled in order: 1..n with no gap.
  Future<PhotoCheck> addPhoto(String localId, int photoNo, Uint8List jpeg) async {
    final c = await _editable(localId);
    final have = await store.photos(c.localId);
    if (photoNo < 1 || photoNo > limits.maxPhotos || photoNo > have.length + 1) {
      throw const OfflineCaptureException('bad-slot', 'Photos are added in order, up to 4.');
    }
    final sha = sha256Hex(jpeg);
    await vault.put(Vault.photoName(localId, photoNo), jpeg, aad: Vault.photoAad(localId, photoNo));
    final text = buildPhotoText(photoNo, sha, await reader.read(jpeg), limits: sidecar);
    await store.putPhoto(localId, photoNo, sha, jpeg.length, text);
    return PhotoCheck(text, preGate.warnings(text));
  }

  /// The technician kept a photo the pre-gate warned about; the reason reaches the reviewer.
  Future<void> keepPhoto(String localId, int photoNo, String reason) async {
    if (!keptReasons.contains(reason)) throw ArgumentError.value(reason, 'reason');
    await _editable(localId);
    final photo = (await store.photos(localId)).firstWhere((p) => p.photoNo == photoNo);
    await store.setPhotoText(
        localId, photoNo, photo.text.copyWith(preGate: (photo.text.preGate ?? const PreGate()).kept(reason)));
  }

  /// Removes the last photo (slots must stay 1..n).
  Future<void> removeLastPhoto(String localId) async {
    await _editable(localId);
    final have = await store.photos(localId);
    if (have.isEmpty) return;
    final last = have.last.photoNo;
    await store.removePhoto(localId, last);
    await vault.delete(Vault.photoName(localId, last));
  }

  /// "Is this the right type?": a different type replaces the contract and asks again.
  Future<void> changeType(String localId, OfflineType type) async {
    await _editable(localId);
    await store.update(localId, {
      'type_id': type.typeId,
      'type_name': type.name,
      'contract_id': type.contractId,
      'type_confirmed': 0,
    });
  }

  Future<void> confirmType(String localId) async {
    await _editable(localId);
    await store.update(localId, {'type_confirmed': 1});
  }

  /// Seals the scan for sending: the sealed bytes are stored and never change.
  /// [unreadableReason] keeps the scan as unreadable (no extraction; the BU Admin sees it).
  Future<void> seal(String localId, {String? unreadableReason}) async {
    if (unreadableReason != null && !keptReasons.contains(unreadableReason)) {
      throw ArgumentError.value(unreadableReason, 'unreadableReason');
    }
    final c = await _editable(localId);
    if (!c.typeConfirmed) {
      throw const OfflineCaptureException('type-not-confirmed', 'Confirm the equipment type first.');
    }
    final photos = await store.photos(localId);
    if (photos.isEmpty) throw const OfflineCaptureException('no-photos', 'Take at least one photo.');
    final sealed = _fit(SealedText(
      contractId: c.contractId,
      photos: [for (final p in photos) p.text],
      unreadableReason: unreadableReason,
    ));
    final bytes = sealed.encode();
    await store.update(localId, {
      'stage': CaptureStage.sealed.name,
      'unreadable_reason': unreadableReason,
      'sealed_text': bytes,
      'sealed_sha256': sha256Hex(bytes),
      'held_code': null,
      'held_detail': null,
      'tries': 0,
      'next_try_at': 0,
    });
  }

  /// Back to editing, until the server has the text.
  Future<void> undo(String localId) => _whileQuiet(localId, (c) async {
        await store.update(localId, {
          'stage': CaptureStage.draft.name,
          'sealed_text': null,
          'sealed_sha256': null,
          ..._newCreateIfNotCreated(c),
        });
      });

  /// Deletes the capture and its photos, until the server has the text.
  Future<void> discard(String localId) => _whileQuiet(localId, (c) async {
        for (final p in await store.photos(localId)) {
          await vault.delete(Vault.photoName(localId, p.photoNo));
        }
        await store.deleteCapture(localId);
      });

  /// A held scan (Needs action) with a new type or location: sealed again and queued.
  Future<void> repair(String localId, {OfflineType? type, String? locationNodeId, String? locationPath}) =>
      _whileQuiet(localId, (c) async {
        await store.update(localId, {
          'stage': CaptureStage.draft.name,
          if (type != null) ...{
            'type_id': type.typeId,
            'type_name': type.name,
            'contract_id': type.contractId,
          },
          'location_node_id': ?locationNodeId,
          'location_path': ?locationPath,
          ..._newCreateIfNotCreated(c),
        });
        await seal(localId, unreadableReason: c.unreadableReason);
      });

  // ------------------------------------------------------------------------

  /// No scan was created yet, so a fresh client_capture_id makes the changed create request a
  /// new one (the server compares a replay with the first request).
  Map<String, Object?> _newCreateIfNotCreated(LocalCapture c) =>
      c.scanId == null ? {'client_capture_id': _uuid.v4()} : const {};

  Future<LocalCapture> _editable(String localId) async {
    final c = await store.capture(localId);
    if (c == null || c.stage != CaptureStage.draft) {
      throw const OfflineCaptureException('not-editable', 'This scan can no longer be changed.');
    }
    return c;
  }

  /// Runs [change] holding the sender lease, so no send is in flight for this scan.
  Future<void> _whileQuiet(String localId, Future<void> Function(LocalCapture c) change) async {
    final owner = 'ui-${_uuid.v4()}';
    if (!await store.takeLease(owner, const Duration(seconds: 30))) {
      throw const OfflineCaptureException('sending-now', 'Sending now. Try again in a moment.');
    }
    try {
      final c = await store.capture(localId);
      if (c == null || !c.canUndo) {
        throw const OfflineCaptureException('not-editable', 'The server already has this scan.');
      }
      await change(c);
    } finally {
      await store.releaseLease(owner);
    }
  }

  /// Trims lines (from the photo with the most) until the whole scan fits the server's cap.
  SealedText _fit(SealedText s) {
    var photos = [...s.photos];
    SealedText make() => SealedText(contractId: s.contractId, photos: photos, unreadableReason: s.unreadableReason);
    while (jsonSize(make().toJson()) > sidecar.maxScanBytes) {
      final i = photos.indexed.reduce((a, b) => b.$2.lines.length > a.$2.lines.length ? b : a).$1;
      final smaller = dropLastLine(photos[i]);
      if (smaller == null) break;
      photos = [...photos]..[i] = smaller;
    }
    return make();
  }
}

/// Wait before the next try of one scan after a server or rate problem: 30 s doubling, 30 min cap.
Duration retryDelay(int tries) => Duration(seconds: math.min(30 * (1 << math.min(tries, 10)), 1800));
