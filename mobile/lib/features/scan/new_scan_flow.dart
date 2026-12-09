import 'dart:typed_data';

import 'package:flutter/material.dart';
import 'package:uuid/uuid.dart';

import '../../core/api_exception.dart';
import '../offline/offline_save.dart';
import 'capture_models.dart';
import 'location_pick.dart';
import 'location_screen.dart';
import 'new_scan_screen.dart';
import 'photo_prep.dart';
import 'photo_set_screen.dart';
import 'photo_source.dart';
import 'scan_repository.dart';
import 'scan_uploader.dart';

/// The online capture flow (design 30-46): New scan → photos → location → Submit scan,
/// then back to New scan with the type kept, ready for the next item. The scan is read
/// by the worker in the background; results come back through Home and My Scans.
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
    this.onOfflineQueue,
    this.offline,
    this.retakeOf,
    this.prepare = prepareJpeg,
    this.clock = DateTime.now,
  });
  final ScanRepository scans;
  final LastLocationStore lastLocations;
  final PhotoSource Function() photoSource;
  final String buId;
  final String unitName;
  final String tenantName;
  final VoidCallback? onMyScans;

  /// Offline capture pilot: Submit saves the scan in the phone's encrypted queue, which sends
  /// it now or when the phone is next online. Null: the online path (send at once).
  final OfflineCapture? offline;

  /// Opens "Saved on this phone".
  final VoidCallback? onOfflineQueue;

  /// Retake (design 65-67): same type, starts at the old place, sent with
  /// retake_of_scan_id; the flow closes with `true` once the new scan is sent.
  final RetakeOf? retakeOf;
  final PreparePhoto prepare;
  final DateTime Function() clock;

  @override
  State<NewScanFlow> createState() => _NewScanFlowState();
}

class _NewScanFlowState extends State<NewScanFlow> {
  late final PhotoSource _source = widget.photoSource();
  late final ScanUploader _uploader = ScanUploader(widget.scans);
  bool _busy = false;

  @override
  void dispose() {
    _source.dispose();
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
  Future<void> _start(EquipmentType type, Future<Uint8List?> Function() take) async {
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
      type: type,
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
        onNext: (d) => _confirmLocation(d, route),
      ),
    ));
  }

  void _confirmLocation(CaptureDraft draft, ModalRoute<dynamic> newScan) {
    Navigator.of(context).push(MaterialPageRoute<void>(
      builder: (_) => LocationScreen(
        scans: widget.scans,
        lastLocations: widget.lastLocations,
        buId: widget.buId,
        unitName: widget.unitName,
        tenantName: widget.tenantName,
        typeName: draft.type.name,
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
    if (widget.offline != null) return _saveOffline(draft, pick, newScan);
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

  /// Offline-first Submit: the scan goes into the phone's queue instead of straight to the API.
  Future<String?> _saveOffline(CaptureDraft draft, LocationPick pick, ModalRoute<dynamic> newScan) async {
    final result = await saveOffline(
      context,
      widget.offline!,
      typeId: draft.type.typeId,
      photos: draft.photos,
      locationNodeId: pick.chain.last.nodeId,
      locationPath: pick.chain.map((n) => n.name).join(' / '),
      retakeOfScanId: draft.retakeOfScanId,
    );
    if (!result.saved) return result.error; // null: cancelled, stay on Confirm location
    await widget.lastLocations.save(widget.buId, pick.nodeIds, widget.clock());
    if (!mounted) return null;
    Navigator.of(context).popUntil((r) => r == newScan);
    if (widget.retakeOf != null) {
      Navigator.of(context).pop(true);
      return null;
    }
    final limit = widget.offline!.capture.limits.maxOpen;
    _say(
      result.nearLimit
          ? 'Saved on this phone · ${result.openCount} of $limit waiting. Connect soon to send them.'
          : result.unreadable
              ? 'Saved as unreadable · it goes to your BU Admin'
              : 'Saved on this phone · sends when online',
      action: widget.onOfflineQueue == null ? null : SnackBarAction(label: 'VIEW', onPressed: widget.onOfflineQueue!),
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
          onShutter: (type) => _start(type, _source.shutter),
          onGallery: (type) => _start(type, _source.gallery),
          onCamera: (type) => _start(type, _source.systemCamera),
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
