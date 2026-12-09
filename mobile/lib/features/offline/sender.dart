/// Sends sealed scans, oldest first, on two tracks: the text (small, extraction starts at once)
/// and then the audit photos. One sender at a time across the app and WorkManager: the lease
/// lives in the shared database.
library;

import '../../core/api_exception.dart';
import 'capture_service.dart' show retryDelay, sha256Hex;
import 'draft_store.dart';
import 'offline_api.dart';
import 'offline_models.dart';
import 'vault.dart';

enum SendStop {
  /// Every due scan was tried.
  finished,

  /// No connection, or a captive portal: try again when the network changes.
  offline,

  /// A 401: the whole queue waits for sign-in.
  signInNeeded,

  /// The server or the rate limit refused; that scan backs off.
  serverTrouble,

  /// Another sender (foreground or background) holds the lease.
  busy,
}

class SendReport {
  SendReport(this.stop);
  SendStop stop;
  int textsSent = 0;
  int photosSent = 0;
  int completed = 0;
  int held = 0;

  @override
  String toString() =>
      'SendReport(${stop.name}, texts $textsSent, photos $photosSent, done $completed, held $held)';
}

class _Pause implements Exception {
  const _Pause(this.stop);
  final SendStop stop;
}

class OfflineSender {
  OfflineSender({
    required this.store,
    required this.vault,
    required this.api,
    required this.owner,
    this.leaseTtl = const Duration(minutes: 2),
    DateTime Function()? clock,
  }) : _now = clock ?? DateTime.now;

  final DraftStore store;
  final Vault vault;
  final OfflineApi api;

  /// `app` or `background-<id>`: who holds the lease.
  final String owner;
  final Duration leaseTtl;
  final DateTime Function() _now;

  Future<SendReport> run(String userId) async {
    if (!await store.takeLease(owner, leaseTtl)) return SendReport(SendStop.busy);
    final report = SendReport(SendStop.finished);
    try {
      final due = await store.due(userId);
      if (due.isEmpty) return report;
      if (!await api.reachable()) return report..stop = SendStop.offline;
      // Two passes: every scan's text first, so a slow photo link never delays extraction
      // of a later scan; then the audit photos, oldest scan first.
      for (final textOnly in [true, false]) {
        for (final c in textOnly ? due : await store.due(userId)) {
          if (textOnly && c.textReceived) continue;
          if (!await store.takeLease(owner, leaseTtl)) return report..stop = SendStop.busy;
          try {
            await _send(c, report, textOnly: textOnly);
          } on _Pause catch (p) {
            return report..stop = p.stop;
          }
        }
      }
      return report;
    } finally {
      await store.releaseLease(owner);
    }
  }

  Future<void> _send(LocalCapture c, SendReport report, {bool textOnly = false}) async {
    final photos = await store.photos(c.localId);
    final mine = {for (final p in photos) p.photoNo: p.sha256};
    try {
      var scanId = c.scanId;
      if (scanId == null) {
        final created = await api.createScan(c, photos.length);
        scanId = created.scanId;
        await store.update(c.localId, {'scan_id': scanId, 'record_no': created.recordNo});
      }

      if (!c.textReceived) {
        final receipt = await api.sendText(scanId, c.sealedText!);
        if (receipt.sealedSha256 != c.sealedSha256 || !digestsMatch(receipt.photos, mine)) {
          await _hold(c, 'receipt-mismatch', 'The server received different text. Report this scan.');
          report.held++;
          return;
        }
        await store.update(c.localId, {
          'stage': CaptureStage.textReceived.name,
          'text_received': 1,
          'tries': 0,
        });
        report.textsSent++;
      }
      if (textOnly) return;

      for (final p in photos.where((p) => !p.uploaded)) {
        final jpeg = await vault.get(Vault.photoName(c.localId, p.photoNo),
            aad: Vault.photoAad(c.localId, p.photoNo));
        if (sha256Hex(jpeg) != p.sha256) {
          await _hold(c, 'photo-damaged', 'Photo ${p.photoNo} on this phone is damaged.');
          report.held++;
          return;
        }
        await api.uploadPhoto(scanId, p.photoNo, jpeg);
        await store.markUploaded(c.localId, p.photoNo);
        report.photosSent++;
        if (!await store.takeLease(owner, leaseTtl)) throw const _Pause(SendStop.busy);
      }

      final receipt = await api.photosComplete(scanId);
      if (!digestsMatch(receipt.photos, mine)) {
        await _hold(c, 'receipt-mismatch', 'The server has different photos. Report this scan.');
        report.held++;
        return;
      }
      // The receipt matches slot by slot: only now are the photos freed.
      for (final p in photos) {
        await vault.delete(Vault.photoName(c.localId, p.photoNo));
      }
      await store.update(c.localId, {'stage': CaptureStage.done.name, 'sealed_text': null});
      report.completed++;
    } on VaultException catch (e) {
      await _hold(c, 'photo-damaged', e.message);
      report.held++;
    } on ApiException catch (e) {
      if (e.isNetwork) throw const _Pause(SendStop.offline);
      if (e.isUnauthorized) throw const _Pause(SendStop.signInNeeded);
      if (e.status == 429 || e.status >= 500) {
        await _later(c);
        throw const _Pause(SendStop.serverTrouble);
      }
      if (e.code == 'text-not-received') {
        // The server has no text for this scan: send it again on the next run.
        await store.update(c.localId, {'stage': CaptureStage.sealed.name, 'text_received': 0});
        return;
      }
      if (e.code == 'photos-missing') {
        await store.db.update('photo', {'uploaded': 0}, where: 'local_id = ?', whereArgs: [c.localId]);
        await _later(c);
        return;
      }
      // Any other refusal (409, 403, 404, 400, 413, 422) holds only this scan.
      await _hold(c, e.code, e.message);
      report.held++;
    }
  }

  Future<void> _hold(LocalCapture c, String code, String detail) => store.update(c.localId, {
        'stage': CaptureStage.held.name,
        'held_code': code,
        'held_detail': detail,
      });

  Future<void> _later(LocalCapture c) => store.update(c.localId, {
        'tries': c.tries + 1,
        'next_try_at': _now().add(retryDelay(c.tries)).millisecondsSinceEpoch,
      });
}
