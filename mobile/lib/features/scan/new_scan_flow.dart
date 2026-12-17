import 'dart:async';
import 'dart:typed_data';

import 'package:flutter/material.dart';
import 'package:uuid/uuid.dart';

import '../../core/api_exception.dart';
import 'capture_models.dart';
import 'label_reader.dart';
import 'location_pick.dart';
import 'location_screen.dart';
import 'new_scan_screen.dart';
import 'photo_prep.dart';
import 'photo_set_screen.dart';
import 'photo_source.dart';
import 'scan_repository.dart';
import 'scan_send_queue.dart';
import 'scan_uploader.dart';

/// The online capture flow (design 30-46): New scan → photos → the label is read on the
/// phone (ML Kit) → location → Submit scan, then back to New scan for the next item. The scan
/// is sent with the label's text and takes the unit's paint type; the worker fills its fields
/// from that text (15 Dec 2026). Results come back through Home and My Scans.
class NewScanFlow extends StatefulWidget {
  const NewScanFlow({
    super.key,
    required this.scans,
    required this.lastLocations,
    required this.photoSource,
    required this.buId,
    required this.unitName,
    required this.tenantName,
    this.onMyScans,
    this.retakeOf,
    this.prepare = prepareJpeg,
    this.clock = DateTime.now,
    this.labelReader = MlKitLabelReader.new,
    this.sendQueue,
    this.userId,
  });
  final ScanRepository scans;
  final LastLocationStore lastLocations;
  final PhotoSource Function() photoSource;
  final String buId;
  final String unitName;
  final String tenantName;
  final VoidCallback? onMyScans;

  /// Retake (design 65-67): same type, starts at the old place, sent with
  /// retake_of_scan_id; the flow closes with `true` once the new scan is sent.
  final RetakeOf? retakeOf;
  final PreparePhoto prepare;
  final DateTime Function() clock;
  final LabelReader Function() labelReader;

  /// With a queue, Submit scan hands the scan over and goes straight back to the camera; it
  /// is sent in the background as [userId]. A retake still waits until it is sent.
  final ScanSendQueue? sendQueue;
  final String? userId;

  @override
  State<NewScanFlow> createState() => _NewScanFlowState();
}

class _NewScanFlowState extends State<NewScanFlow> {
  late final PhotoSource _source = widget.photoSource();
  late final ScanUploader _uploader = ScanUploader(widget.scans);
  late final LabelReader _reader = widget.labelReader();
  bool _busy = false;

  /// ML Kit starts on each photo as soon as it is prepared, while the technician takes the
  /// next one, so Next rarely waits. Keyed by the photo itself (a removed photo is skipped).
  final _reads = Map<Uint8List, Future<_Read>>.identity();

  Future<_Read> _read(Uint8List jpeg) => _reads[jpeg] ??= _reader.read(jpeg).then(
        (text) => _Read(text),
        onError: (Object e) => _Read('', e is LabelReadException ? e.message : "The label couldn't be read on this phone. Try again."),
      );

  /// The prepare step of both photo screens, with the read started right after.
  Future<Uint8List> _prepareAndRead(Uint8List raw) async {
    final jpeg = await widget.prepare(raw);
    unawaited(_read(jpeg));
    return jpeg;
  }

  @override
  void dispose() {
    _source.dispose();
    _reader.dispose();
    super.dispose();
  }

  /// Floats above the camera controls so the shutter stays usable (design 46), and goes
  /// away by itself: a snack bar with an action would otherwise stay until tapped.
  void _say(String text, {SnackBarAction? action}) => ScaffoldMessenger.of(context).showSnackBar(SnackBar(
        content: Text(text),
        action: action,
        persist: false,
        behavior: SnackBarBehavior.floating,
        margin: const EdgeInsets.fromLTRB(16, 0, 16, 150),
      ));

  /// First photo from any of the three buttons; opens the photo set.
  Future<void> _start(Future<Uint8List?> Function() take) async {
    if (_busy) return;
    // The last scan's "Scan queued" would cover the next photo set.
    ScaffoldMessenger.of(context).hideCurrentSnackBar();
    setState(() => _busy = true);
    Uint8List? jpeg;
    try {
      final raw = await take();
      if (raw != null) jpeg = await _prepareAndRead(raw);
    } on PhotoSourceException catch (e) {
      _say(e.message);
    } on PhotoPrepException catch (e) {
      _say(e.message);
    } finally {
      if (mounted) setState(() => _busy = false);
    }
    if (jpeg == null || !mounted) return;

    final draft = CaptureDraft(
      type: widget.retakeOf?.type,
      clientCaptureId: const Uuid().v4(),
      capturedAt: widget.clock(),
      first: jpeg,
      retakeOfScanId: widget.retakeOf?.scanId,
    );
    final route = ModalRoute.of(context)!;
    await Navigator.of(context).push(MaterialPageRoute<void>(
      builder: (_) => PhotoSetScreen(
        draft: draft,
        source: _source,
        prepare: _prepareAndRead,
        onNext: (d) => _identify(d, route),
      ),
    ));
  }

  /// The text on every photo (ML Kit, started when each was taken); it goes with
  /// upload-complete (2.23). The dialog shows only while a read is still running.
  Future<void> _identify(CaptureDraft draft, ModalRoute<dynamic> newScan) async {
    final nav = Navigator.of(context);
    final reads = Future.wait([for (final photo in draft.photos) _read(photo)]);
    var dialog = false;
    final shown = Timer(const Duration(milliseconds: 150), () {
      dialog = true;
      showDialog<void>(context: context, barrierDismissible: false, builder: (_) => const _ReadingLabel());
    });
    final results = await reads;
    shown.cancel();
    String? problem = results.map((r) => r.problem).nonNulls.firstOrNull;
    if (problem == null && results.every((r) => r.text.trim().isEmpty)) {
      problem = 'No text could be read. Retake the photos closer to the label.';
    }
    // A photo that failed is read again on the next Next.
    for (final (i, r) in results.indexed) {
      if (r.problem != null) _reads.remove(draft.photos[i]);
    }
    if (problem == null) draft.ocrTexts = [for (final r in results) r.text];
    if (!mounted) return;
    if (dialog) nav.pop(); // the "Reading the label" dialog
    if (problem != null) {
      _say(problem);
      return;
    }
    _confirmLocation(draft, newScan);
  }

  void _confirmLocation(CaptureDraft draft, ModalRoute<dynamic> newScan) {
    Navigator.of(context).push(MaterialPageRoute<void>(
      builder: (_) => LocationScreen(
        scans: widget.scans,
        lastLocations: widget.lastLocations,
        buId: widget.buId,
        unitName: widget.unitName,
        tenantName: widget.tenantName,
        typeName: draft.type?.name ?? 'Paint label',
        photoCount: draft.photos.length,
        thumbnail: Image.memory(draft.photos.first, fit: BoxFit.cover),
        startAtNodeId: widget.retakeOf?.locationNodeId,
        clock: widget.clock,
        onSubmit: (pick) => _submit(draft, pick, newScan),
      ),
    ));
  }

  /// Returns what went wrong, shown on Confirm location; pressing Submit again resends safely.
  Future<String?> _submit(CaptureDraft draft, LocationPick pick, ModalRoute<dynamic> newScan) async {
    final queue = widget.sendQueue;
    if (queue != null && widget.userId != null && widget.retakeOf == null) {
      // Each scan gets its own uploader: it remembers what it has already sent.
      final uploader = ScanUploader(widget.scans);
      final nodeId = pick.chain.last.nodeId;
      queue.add(QueuedScan(
        userId: widget.userId!,
        send: () => uploader.send(draft, buId: widget.buId, locationNodeId: nodeId),
        onDiscard: () async {
          if (draft.sentScanId != null) await widget.scans.discard(draft.sentScanId!);
        },
      ));
      await widget.lastLocations.save(widget.buId, pick.nodeIds, widget.clock());
      if (!mounted) return null;
      Navigator.of(context).popUntil((r) => r == newScan);
      _say(
        'Scan queued — extracting in background',
        action: widget.onMyScans == null ? null : SnackBarAction(label: 'VIEW', onPressed: widget.onMyScans!),
      );
      return null;
    }
    try {
      await _uploader.send(draft, buId: widget.buId, locationNodeId: pick.chain.last.nodeId);
    } on ApiException catch (e) {
      return e.isNetwork ? "Couldn't send the scan. Check your connection and tap Submit scan again." : e.message;
    }
    await widget.lastLocations.save(widget.buId, pick.nodeIds, widget.clock());
    if (!mounted) return null;
    Navigator.of(context).popUntil((r) => r == newScan);
    if (widget.retakeOf != null) {
      Navigator.of(context).pop(true);
      return null;
    }
    _say(
      'Scan queued — extracting in background',
      action: widget.onMyScans == null ? null : SnackBarAction(label: 'VIEW', onPressed: widget.onMyScans!),
    );
    return null;
  }

  @override
  Widget build(BuildContext context) => Stack(children: [
        NewScanScreen(
          scans: widget.scans,
          retakeOf: widget.retakeOf?.name,
          buId: widget.buId,
          unitName: widget.unitName,
          viewfinder: (hint) => _source.viewfinder(hint: hint),
          onShutter: () => _start(_source.shutter),
          onGallery: () => _start(_source.gallery),
          onCamera: () => _start(_source.systemCamera),
          onMyScans: widget.onMyScans,
          status: widget.sendQueue == null ? null : SendStatus(queue: widget.sendQueue!),
        ),
        if (_busy) const Positioned.fill(child: ColoredBox(color: Colors.black38, child: Center(child: CircularProgressIndicator()))),
      ]);
}

/// The scan a retake replaces.
class RetakeOf {
  const RetakeOf({required this.scanId, required this.name, required this.type, this.locationNodeId});
  final String scanId;
  final String name;

  /// Null when the old scan failed before the AI picked its type: the new one is picked again.
  final EquipmentType? type;
  final String? locationNodeId;
}

/// Scans still being sent, and any that couldn't be (with Retry and Discard), over the camera.
class SendStatus extends StatelessWidget {
  const SendStatus({super.key, required this.queue});
  final ScanSendQueue queue;

  @override
  Widget build(BuildContext context) => ListenableBuilder(
        listenable: queue,
        builder: (context, _) {
          final failed = queue.failed;
          final pending = queue.pending;
          if (failed.isEmpty && pending == 0) return const SizedBox.shrink();
          return Container(
            margin: const EdgeInsets.fromLTRB(16, 0, 16, 10),
            padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 8),
            decoration: BoxDecoration(
              color: Colors.white.withValues(alpha: 0.08),
              borderRadius: BorderRadius.circular(9),
              border: Border.all(color: CaptureColors.line),
            ),
            child: Column(mainAxisSize: MainAxisSize.min, crossAxisAlignment: CrossAxisAlignment.stretch, children: [
              if (pending > 0)
                Row(children: [
                  const SizedBox(width: 14, height: 14, child: CircularProgressIndicator(strokeWidth: 2)),
                  const SizedBox(width: 10),
                  Text('Sending $pending scan${pending == 1 ? '' : 's'}…',
                      style: const TextStyle(fontSize: 12.5, color: Colors.white)),
                ]),
              for (final scan in failed)
                Row(children: [
                  const Icon(Icons.error_outline, size: 16, color: Color(0xFFFF8A80)),
                  const SizedBox(width: 8),
                  Expanded(
                    child: Text("Couldn't send a scan: ${scan.problem}",
                        style: const TextStyle(fontSize: 12.5, color: Colors.white)),
                  ),
                  TextButton(onPressed: () => queue.retry(scan), child: const Text('Retry')),
                  TextButton(onPressed: () => queue.discard(scan), child: const Text('Discard')),
                ]),
            ]),
          );
        },
      );
}

/// What ML Kit read from one photo, or why it couldn't.
class _Read {
  const _Read(this.text, [this.problem]);
  final String text;
  final String? problem;
}

/// Shown while the phone reads the label (on the phone, about a second a photo).
class _ReadingLabel extends StatelessWidget {
  const _ReadingLabel();

  @override
  Widget build(BuildContext context) => const PopScope(
        canPop: false,
        child: AlertDialog(
          content: Row(children: [
            SizedBox(width: 22, height: 22, child: CircularProgressIndicator(strokeWidth: 2.5)),
            SizedBox(width: 16),
            Expanded(child: Text('Reading the label…')),
          ]),
        ),
      );
}
