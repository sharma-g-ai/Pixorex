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
import 'scan_uploader.dart';

/// The online capture flow (design 30-46): New scan → photos → the label is read on the
/// phone (ML Kit) and its type picked from the text (auto schema selection, contract 2.28)
/// → location → Submit scan, then back to New scan for the next item. The worker fills the
/// fields from the same text in the background; results come back through Home and My Scans.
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

  @override
  State<NewScanFlow> createState() => _NewScanFlowState();
}

class _NewScanFlowState extends State<NewScanFlow> {
  late final PhotoSource _source = widget.photoSource();
  late final ScanUploader _uploader = ScanUploader(widget.scans);
  late final LabelReader _reader = widget.labelReader();
  bool _busy = false;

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
      if (raw != null) jpeg = await widget.prepare(raw);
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
        prepare: widget.prepare,
        onNext: (d) => _identify(d, route),
      ),
    ));
  }

  /// Reads every photo with ML Kit, then asks the API which type the text fits (2.28); the
  /// API makes a new type when none does. A retake keeps its type and only reads the text.
  /// Pressing Next again with the same photos does not ask again (no second new type).
  Future<void> _identify(CaptureDraft draft, ModalRoute<dynamic> newScan) async {
    final nav = Navigator.of(context);
    showDialog<void>(context: context, barrierDismissible: false, builder: (_) => const _ReadingLabel());
    String? problem;
    try {
      final texts = [for (final photo in draft.photos) await _reader.read(photo)];
      final same = draft.ocrTexts != null && _sameTexts(draft.ocrTexts!, texts);
      draft.ocrTexts = texts;
      if (widget.retakeOf == null && !(same && draft.type != null)) {
        if (texts.every((t) => t.trim().isEmpty)) {
          throw const LabelReadException('No text could be read. Retake the photos closer to the label.');
        }
        final match = await widget.scans.matchSchema(widget.buId, texts);
        draft
          ..type = match.type
          ..typeOutcome = match.outcome;
      }
    } on LabelReadException catch (e) {
      problem = e.message;
    } on ApiException catch (e) {
      problem = e.isNetwork ? "Couldn't reach Pixorex. Check your connection and tap Next again." : e.message;
    }
    if (!mounted) return;
    nav.pop(); // the "Reading the label" dialog
    if (problem != null) {
      _say(problem);
      return;
    }
    _confirmLocation(draft, newScan);
  }

  static bool _sameTexts(List<String> a, List<String> b) =>
      a.length == b.length && [for (var i = 0; i < a.length; i++) a[i] == b[i]].every((x) => x);

  void _confirmLocation(CaptureDraft draft, ModalRoute<dynamic> newScan) {
    Navigator.of(context).push(MaterialPageRoute<void>(
      builder: (_) => LocationScreen(
        scans: widget.scans,
        lastLocations: widget.lastLocations,
        buId: widget.buId,
        unitName: widget.unitName,
        tenantName: widget.tenantName,
        typeName: draft.typeOutcome == 'created' ? '${draft.type!.name} · new type' : draft.type!.name,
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
          initialType: widget.retakeOf?.type,
          retakeOf: widget.retakeOf?.name,
          buId: widget.buId,
          unitName: widget.unitName,
          viewfinder: (hint) => _source.viewfinder(hint: hint),
          onShutter: () => _start(_source.shutter),
          onGallery: () => _start(_source.gallery),
          onCamera: () => _start(_source.systemCamera),
          onMyScans: widget.onMyScans,
        ),
        if (_busy) const Positioned.fill(child: ColoredBox(color: Colors.black38, child: Center(child: CircularProgressIndicator()))),
      ]);
}

/// The scan a retake replaces.
class RetakeOf {
  const RetakeOf({required this.scanId, required this.name, required this.type, this.locationNodeId});
  final String scanId;
  final String name;
  final EquipmentType type;
  final String? locationNodeId;
}

/// Shown while the phone reads the label and the API picks its type (a few seconds).
class _ReadingLabel extends StatelessWidget {
  const _ReadingLabel();

  @override
  Widget build(BuildContext context) => const PopScope(
        canPop: false,
        child: AlertDialog(
          content: Row(children: [
            SizedBox(width: 22, height: 22, child: CircularProgressIndicator(strokeWidth: 2.5)),
            SizedBox(width: 16),
            Expanded(child: Text('Reading the label and picking its type…')),
          ]),
        ),
      );
}
