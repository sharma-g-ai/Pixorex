import 'package:flutter/material.dart';

import 'capture_models.dart';
import 'scan_repository.dart';

/// Colours of the dark capture screens (design 30-32).
class CaptureColors {
  const CaptureColors._();
  static const background = Color(0xFF0D0D10);
  static const sheet = Color(0xFF151517);
  static const line = Color(0xFF3A3D45);
  static const muted = Color(0xFF9AA1AB);
  static const text = Color(0xFFE5E6EA);
  static const selectBorder = Color(0xFF7FA3EA);
}

/// New scan (design 30-32): point and capture. The technician no longer picks the equipment
/// type: it is chosen from the label's text after the photos (auto schema selection, standup
/// 26 Nov 2026; contract 2.28). The camera plugs in through [viewfinder] and the callbacks.
class NewScanScreen extends StatefulWidget {
  const NewScanScreen({
    super.key,
    required this.scans,
    required this.buId,
    required this.unitName,
    this.initialType,
    this.retakeOf,
    this.onShutter,
    this.onGallery,
    this.onCamera,
    this.onMyScans,
    this.viewfinder,
  });
  final ScanRepository scans;
  final String buId;
  final String unitName;

  /// A retake keeps the type of the scan it replaces (design 65); shown, not changeable.
  final EquipmentType? initialType;

  /// Name of the scan this one replaces (design 65).
  final String? retakeOf;
  final VoidCallback? onShutter;
  final VoidCallback? onGallery;

  /// The phone's own camera app; the shutter is the in-app camera.
  final VoidCallback? onCamera;
  final VoidCallback? onMyScans;

  /// The live camera, given the hint to show over it.
  final Widget Function(String hint)? viewfinder;

  @override
  State<NewScanScreen> createState() => _NewScanScreenState();
}

class _NewScanScreenState extends State<NewScanScreen> {
  @override
  Widget build(BuildContext context) {
    return Scaffold(
      backgroundColor: CaptureColors.background,
      body: SafeArea(
        child: DefaultTextStyle.merge(
          style: const TextStyle(color: Colors.white),
          child: Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
            SizedBox(
              height: 56,
              child: Row(children: [
                const BackButton(color: Colors.white),
                Expanded(
                  child: Text(widget.retakeOf == null ? 'New scan' : 'New scan · retake',
                      style: const TextStyle(fontSize: 16, fontWeight: FontWeight.w600)),
                ),
                if (widget.onMyScans != null)
                  Padding(
                    padding: const EdgeInsets.only(right: 16),
                    child: OutlinedButton.icon(
                      onPressed: widget.onMyScans,
                      icon: const Icon(Icons.list_alt, size: 16),
                      label: const Text('My Scans'),
                      style: OutlinedButton.styleFrom(
                        foregroundColor: Colors.white,
                        side: const BorderSide(color: CaptureColors.line),
                        shape: const StadiumBorder(),
                      ),
                    ),
                  ),
              ]),
            ),
            if (widget.retakeOf != null)
              Container(
                margin: const EdgeInsets.fromLTRB(16, 0, 16, 10),
                padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 10),
                decoration: BoxDecoration(
                  color: CaptureColors.selectBorder.withValues(alpha: 0.16),
                  borderRadius: BorderRadius.circular(9),
                  border: Border.all(color: CaptureColors.selectBorder.withValues(alpha: 0.45)),
                ),
                child: Text(
                  'This starts a new scan. The unreadable ${widget.retakeOf} is closed and kept with its history, '
                  'linked to the new one.',
                  style: const TextStyle(fontSize: 12, height: 1.45, color: Color(0xFFD6E1FA)),
                ),
              ),
            Padding(
              padding: const EdgeInsets.fromLTRB(16, 0, 16, 10),
              child: Text.rich(TextSpan(style: const TextStyle(fontSize: 11.5, color: CaptureColors.muted), children: [
                const TextSpan(text: 'Scanning for '),
                TextSpan(text: widget.unitName, style: const TextStyle(fontWeight: FontWeight.w700, color: CaptureColors.text)),

              ])),
            ),
            Padding(
              padding: const EdgeInsets.fromLTRB(16, 0, 16, 10),
              child: _TypeNote(retakeType: widget.initialType?.name),
            ),
            Expanded(
              child: Builder(builder: (_) {
                const hint = 'Fill the screen with the label';
                return widget.viewfinder?.call(hint) ?? const _StaticViewfinder(hint);
              }),
            ),
            const Padding(
              padding: EdgeInsets.fromLTRB(16, 12, 16, 0),
              child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
                Text('Capture tips', style: TextStyle(fontSize: 12.5, fontWeight: FontWeight.w700)),
                SizedBox(height: 4),
                Text('• Fill the frame · hold steady · tilt to reduce glare\n• Add a second angle for engraved or worn text',
                    style: TextStyle(fontSize: 11.5, height: 1.5, color: CaptureColors.muted)),
              ]),
            ),
            Padding(
              padding: const EdgeInsets.fromLTRB(16, 16, 16, 24),
              child: Row(mainAxisAlignment: MainAxisAlignment.spaceAround, children: [
                _RoundButton(
                  icon: Icons.photo_library_outlined,
                  label: 'Gallery',
                  onTap: widget.onGallery,
                ),
                _Shutter(onTap: widget.onShutter),
                _RoundButton(
                  icon: Icons.photo_camera_outlined,
                  label: 'Camera',
                  onTap: widget.onCamera,
                ),
              ]),
            ),
          ]),
        ),
      ),
    );
  }
}

/// Where the type comes from: the label itself, or (retake) the scan being replaced.
class _TypeNote extends StatelessWidget {
  const _TypeNote({this.retakeType});
  final String? retakeType;

  @override
  Widget build(BuildContext context) => Row(children: [
        const Icon(Icons.auto_awesome, size: 16, color: CaptureColors.selectBorder),
        const SizedBox(width: 8),
        Expanded(
          child: Text(
            retakeType == null
                ? 'Equipment type is picked from the label automatically'
                : 'Equipment type · $retakeType (same as the scan it replaces)',
            style: const TextStyle(fontSize: 12.5, color: CaptureColors.text),
          ),
        ),
      ]);
}

class _StaticViewfinder extends StatelessWidget {
  const _StaticViewfinder(this.hint);
  final String hint;

  @override
  Widget build(BuildContext context) => DecoratedBox(
        decoration: const BoxDecoration(
          gradient: RadialGradient(center: Alignment(-0.2, -0.4), colors: [Color(0xFF22262E), CaptureColors.background]),
        ),
        child: Center(
          child: Container(
            padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 6),
            decoration: BoxDecoration(color: Colors.black54, borderRadius: BorderRadius.circular(6)),
            child: Text(hint, style: const TextStyle(fontSize: 12, color: Colors.white)),
          ),
        ),
      );
}

class _RoundButton extends StatelessWidget {
  const _RoundButton({required this.icon, required this.label, required this.onTap});
  final IconData icon;
  final String label;
  final VoidCallback? onTap;

  @override
  Widget build(BuildContext context) => Opacity(
        opacity: onTap == null ? 0.4 : 1,
        child: InkWell(
          onTap: onTap,
          customBorder: const CircleBorder(),
          child: Column(mainAxisSize: MainAxisSize.min, children: [
            Container(
              width: 52,
              height: 52,
              decoration: BoxDecoration(shape: BoxShape.circle, border: Border.all(color: CaptureColors.line, width: 1.5)),
              child: Icon(icon, color: Colors.white, size: 22),
            ),
            const SizedBox(height: 6),
            Text(label, style: const TextStyle(fontSize: 11, color: CaptureColors.muted)),
          ]),
        ),
      );
}

class _Shutter extends StatelessWidget {
  const _Shutter({required this.onTap});
  final VoidCallback? onTap;

  @override
  Widget build(BuildContext context) => Semantics(
        button: true,
        label: 'Take photo',
        child: GestureDetector(
          key: const Key('shutter'),
          onTap: onTap,
          child: Column(mainAxisSize: MainAxisSize.min, children: [
            Container(
              width: 64,
              height: 64,
              decoration: BoxDecoration(
                shape: BoxShape.circle,
                color: onTap == null ? CaptureColors.line : Colors.white,
                border: onTap == null ? null : Border.all(color: CaptureColors.line, width: 4),
              ),
            ),
            const SizedBox(height: 6),
            Text(onTap == null ? 'Pick a type first' : 'Take photo',
                style: const TextStyle(fontSize: 11, fontWeight: FontWeight.w600, color: CaptureColors.muted)),
          ]),
        ),
      );
}
