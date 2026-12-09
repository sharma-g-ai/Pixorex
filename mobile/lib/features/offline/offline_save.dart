/// Submit in the capture flow, offline-first: "Is this the right type?", the photos read on the
/// phone (with Retake or Keep for a photo the pre-gate warns about), then sealed into the
/// encrypted queue. The sender takes it from there, now or when the phone is next online.
library;

import 'dart:async';
import 'dart:typed_data';

import 'package:flutter/material.dart';

import 'background_sender.dart';
import 'capture_service.dart';
import 'ocr_reader.dart';
import 'offline_models.dart';
import 'offline_scan_repository.dart';
import 'offline_sync.dart';

/// What the capture flow needs to save a scan on the phone.
class OfflineCapture {
  const OfflineCapture({required this.repo, required this.sync, required this.userId, required this.buId});
  final OfflineScanRepository repo;
  final OfflineSync sync;
  final String userId;
  final String buId;

  OfflineCaptureService get capture => repo.runtime.capture;
}

class SaveResult {
  const SaveResult.saved({required this.openCount, required this.nearLimit, this.unreadable = false})
      : error = null,
        saved = true;
  const SaveResult.notSaved([this.error])
      : saved = false,
        openCount = 0,
        nearLimit = false,
        unreadable = false;
  final bool saved;

  /// A sentence for the technician; null when they cancelled.
  final String? error;
  final int openCount;
  final bool nearLimit;
  final bool unreadable;
}

const keptReasonLabels = {
  'label_damaged': 'The label is damaged',
  'cannot_get_closer': "I can't get closer",
  'reflective_surface': 'The surface is reflective',
  'other': 'Other reason',
};

String warningLabel(PreGateWarning w) => switch (w) {
      PreGateWarning.blurry => 'blurry',
      PreGateWarning.glare => 'glare',
      PreGateWarning.noText => 'no text found',
      PreGateWarning.smallText => 'text too small, move closer',
      PreGateWarning.cutOff => 'label cut off at the edge',
    };

Future<SaveResult> saveOffline(
  BuildContext context,
  OfflineCapture oc, {
  required String typeId,
  required List<Uint8List> photos,
  required String locationNodeId,
  required String locationPath,
  String? retakeOfScanId,
  Future<OfflineType?> Function(OfflineType current, List<OfflineType> all)? confirmType,
  Future<String?> Function(Map<int, List<PreGateWarning>> warnings, {required bool allBlank})? keepReason,
}) async {
  final all = await oc.repo.offlineTypes(oc.buId);
  final current = all.where((t) => t.typeId == typeId).firstOrNull;
  if (current == null) {
    return const SaveResult.notSaved('This type is not on this phone yet. Connect once so the phone can refresh its types.');
  }
  if (!context.mounted) return const SaveResult.notSaved();
  final type = await (confirmType ?? (c, a) => showTypeCheck(context, c, a))(current, all);
  if (type == null) return const SaveResult.notSaved();

  final capture = oc.capture;
  String? localId;
  String? unreadable;
  try {
    final started = await capture.start(
      userId: oc.userId,
      buId: oc.buId,
      type: type,
      locationNodeId: locationNodeId,
      locationPath: locationPath,
      retakeOfScanId: retakeOfScanId,
    );
    localId = started.localId;
    final warnings = <int, List<PreGateWarning>>{};
    var blank = 0;
    for (final (i, jpeg) in photos.indexed) {
      final check = await capture.addPhoto(localId, i + 1, jpeg);
      if (check.warnings.isNotEmpty) warnings[i + 1] = check.warnings;
      if (check.text.isBlank) blank++;
    }
    final allBlank = blank == photos.length;
    if (warnings.isNotEmpty) {
      if (!context.mounted) throw StateError('closed');
      final reason =
          await (keepReason ?? (w, {required allBlank}) => showKeepReason(context, w, allBlank: allBlank))(warnings, allBlank: allBlank);
      if (reason == null) {
        await capture.discard(localId);
        return const SaveResult.notSaved('Go back to the photos and retake the ones marked as hard to read.');
      }
      if (allBlank) {
        unreadable = reason; // no text at all: kept as unreadable, the BU Admin sees the photos
      } else {
        for (final n in warnings.keys) {
          await capture.keepPhoto(localId, n, reason);
        }
      }
    }
    await capture.confirmType(localId);
    await capture.seal(localId, unreadableReason: unreadable);
  } on OfflineCaptureException catch (e) {
    if (localId != null) await _quietDiscard(capture, localId);
    return SaveResult.notSaved(e.message);
  } catch (e) {
    if (localId != null) await _quietDiscard(capture, localId);
    return const SaveResult.notSaved("Couldn't save the scan on this phone. Try again.");
  }

  oc.sync.changed();
  unawaited(oc.sync.sendNow());
  unawaited(kickBackgroundSend().catchError((_) {}));
  final open = await oc.repo.runtime.store.countOpen(oc.userId);
  return SaveResult.saved(
    openCount: open,
    nearLimit: open >= capture.limits.warnAt,
    unreadable: unreadable != null,
  );
}

Future<void> _quietDiscard(OfflineCaptureService capture, String localId) async {
  try {
    await capture.discard(localId);
  } catch (_) {}
}

/// "Is this the right type?": the type chosen before the photos, with the others to switch to.
Future<OfflineType?> showTypeCheck(BuildContext context, OfflineType current, List<OfflineType> all) =>
    showDialog<OfflineType>(
      context: context,
      builder: (context) {
        var picked = current;
        return StatefulBuilder(
          builder: (context, setState) => AlertDialog(
            title: const Text('Is this the right type?'),
            content: SizedBox(
              width: double.maxFinite,
              child: ListView(shrinkWrap: true, children: [
                const Padding(
                  padding: EdgeInsets.only(bottom: 8),
                  child: Text('The label is read as this type. It cannot be changed after the scan is sent.'),
                ),
                for (final t in all)
                  ListTile(
                    key: ValueKey('type-${t.typeId}'),
                    dense: true,
                    contentPadding: EdgeInsets.zero,
                    title: Text(t.name),
                    trailing: t.typeId == picked.typeId ? const Icon(Icons.check_circle, color: Colors.green) : null,
                    onTap: () => setState(() => picked = t),
                  ),
              ]),
            ),
            actions: [
              TextButton(onPressed: () => Navigator.pop(context), child: const Text('Cancel')),
              FilledButton(onPressed: () => Navigator.pop(context, picked), child: const Text('Yes, save scan')),
            ],
          ),
        );
      },
    );

/// A photo the pre-gate warns about: Retake (null), or Keep with a reason the reviewer sees.
Future<String?> showKeepReason(BuildContext context, Map<int, List<PreGateWarning>> warnings, {required bool allBlank}) =>
    showDialog<String>(
      context: context,
      builder: (context) {
        String? reason;
        return StatefulBuilder(
          builder: (context, setState) => AlertDialog(
            title: Text(allBlank ? 'No text found on the label' : 'Some photos may be hard to read'),
            content: SizedBox(
              width: double.maxFinite,
              child: ListView(shrinkWrap: true, children: [
                for (final e in warnings.entries)
                  Text('Photo ${e.key}: ${e.value.map(warningLabel).join(', ')}'),
                const SizedBox(height: 8),
                Text(allBlank
                    ? 'Retake the photos, or keep the scan as unreadable: it goes to your BU Admin with the photos.'
                    : 'Retake them, or keep them and say why.'),
                for (final r in keptReasonLabels.entries)
                  ListTile(
                    key: ValueKey('reason-${r.key}'),
                    dense: true,
                    contentPadding: EdgeInsets.zero,
                    title: Text(r.value),
                    trailing: reason == r.key ? const Icon(Icons.check_circle, color: Colors.green) : null,
                    onTap: () => setState(() => reason = r.key),
                  ),
              ]),
            ),
            actions: [
              TextButton(onPressed: () => Navigator.pop(context), child: const Text('Retake photos')),
              FilledButton(
                onPressed: reason == null ? null : () => Navigator.pop(context, reason),
                child: Text(allBlank ? 'Keep as unreadable' : 'Keep and save'),
              ),
            ],
          ),
        );
      },
    );
