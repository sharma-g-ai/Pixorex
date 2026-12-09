/// "Saved on this phone": the technician's offline queue, in five groups — Needs action,
/// Not sent yet (undone, back to a draft), Saved on this phone (waiting to send), Text received
/// (photos uploading) and Sent.
library;

import 'package:flutter/material.dart';

import '../../core/theme.dart';
import '../../widgets/auth_widgets.dart';
import 'capture_service.dart';
import 'draft_store.dart';
import 'offline_models.dart';
import 'sender.dart';

/// "Is this the right type?" before sealing. True: keep it; false: pick another.
Future<bool?> confirmTypeDialog(BuildContext context, String typeName) => showDialog<bool>(
      context: context,
      builder: (context) => AlertDialog(
        title: const Text('Is this the right type?'),
        content: Text('This scan will be read as "$typeName". '
            'The type cannot be changed after it is sent.'),
        actions: [
          TextButton(onPressed: () => Navigator.pop(context, false), child: const Text('Change type')),
          FilledButton(onPressed: () => Navigator.pop(context, true), child: const Text('Yes, it is')),
        ],
      ),
    );

class QueueEntry {
  const QueueEntry(this.capture, this.photos);
  final LocalCapture capture;
  final List<LocalPhoto> photos;
  int get uploaded => photos.where((p) => p.uploaded).length;
}

class OfflineQueueScreen extends StatefulWidget {
  const OfflineQueueScreen({
    super.key,
    required this.userId,
    required this.store,
    required this.capture,
    required this.sendNow,
    this.limits = const OfflineLimits(),
    this.refresh,
    this.types,
  });
  final String userId;
  final DraftStore store;
  final OfflineCaptureService capture;
  final Future<SendReport> Function() sendNow;
  final OfflineLimits limits;

  /// Reloads the list when it fires (a background send finished).
  final Listenable? refresh;

  /// The unit's cached types, for "Change type" when an undone scan is sent again.
  final Future<List<OfflineType>> Function()? types;

  @override
  State<OfflineQueueScreen> createState() => _OfflineQueueScreenState();
}

class _OfflineQueueScreenState extends State<OfflineQueueScreen> {
  List<QueueEntry>? _entries;
  bool _sending = false;
  SendStop? _paused;

  @override
  void initState() {
    super.initState();
    widget.refresh?.addListener(_load);
    _load();
  }

  @override
  void dispose() {
    widget.refresh?.removeListener(_load);
    super.dispose();
  }

  Future<void> _load() async {
    final all = await widget.store.all(widget.userId);
    final entries = [for (final c in all) QueueEntry(c, await widget.store.photos(c.localId))];
    if (mounted) setState(() => _entries = entries);
  }

  Future<void> _send() async {
    setState(() => _sending = true);
    try {
      final report = await widget.sendNow();
      _paused = report.stop == SendStop.finished ? null : report.stop;
    } finally {
      await _load();
      if (mounted) setState(() => _sending = false);
    }
  }

  Future<void> _act(Future<void> Function() action) async {
    try {
      await action();
    } on OfflineCaptureException catch (e) {
      if (mounted) ScaffoldMessenger.of(context).showSnackBar(SnackBar(content: Text(e.message)));
    }
    await _load();
  }

  Future<void> _discard(LocalCapture c) async {
    final yes = await showDialog<bool>(
      context: context,
      builder: (context) => AlertDialog(
        title: const Text('Discard this scan?'),
        content: const Text('Its photos are deleted from this phone. This cannot be undone.'),
        actions: [
          TextButton(onPressed: () => Navigator.pop(context, false), child: const Text('Keep')),
          FilledButton(onPressed: () => Navigator.pop(context, true), child: const Text('Discard')),
        ],
      ),
    );
    if (yes == true) await _act(() => widget.capture.discard(c.localId));
  }

  @override
  Widget build(BuildContext context) {
    final entries = _entries;
    return Scaffold(
      appBar: AppBar(title: const Text('Saved on this phone')),
      body: entries == null
          ? const Center(child: CircularProgressIndicator())
          : RefreshIndicator(onRefresh: _load, child: _list(entries)),
    );
  }

  Widget _list(List<QueueEntry> entries) {
    List<QueueEntry> where(bool Function(CaptureStage s) f) => entries.where((e) => f(e.capture.stage)).toList();
    final held = where((s) => s == CaptureStage.held);
    final undone = where((s) => s == CaptureStage.draft);
    final waiting = where((s) => s == CaptureStage.sealed);
    final uploading = where((s) => s == CaptureStage.textReceived);
    final sent = where((s) => s == CaptureStage.done).take(10).toList();
    final open = entries.where((e) => e.capture.stage != CaptureStage.done).length;

    return ListView(padding: const EdgeInsets.all(16), children: [
      if (_paused != null) ...[_pausedBanner(_paused!), const SizedBox(height: 12)],
      if (open >= widget.limits.warnAt) ...[
        InfoBanner(
          error: open >= widget.limits.maxOpen,
          icon: Icons.warning_amber_rounded,
          text: open >= widget.limits.maxOpen
              ? '$open of ${widget.limits.maxOpen} scans are waiting. Connect to send them before scanning more.'
              : '$open of ${widget.limits.maxOpen} scans are waiting. Connect soon to send them.',
        ),
        const SizedBox(height: 12),
      ],
      PillButton(
        label: 'Send now',
        loading: _sending,
        onPressed: waiting.isEmpty && uploading.isEmpty ? null : _send,
      ),
      const SizedBox(height: 16),
      if (entries.isEmpty)
        const Padding(
          padding: EdgeInsets.only(top: 40),
          child: Center(child: Text('Nothing saved on this phone.', style: TextStyle(color: Brand.muted))),
        ),
      ..._group('Needs action', held, (e) => _row(e,
          status: e.capture.heldDetail ?? e.capture.heldCode ?? 'Refused',
          warn: true,
          actions: [
            if (e.capture.canUndo) _button('Discard', () => _discard(e.capture)),
          ])),
      ..._group('Not sent yet', undone, (e) => _row(e,
          status: 'Undone · send it again, or discard it',
          warn: true,
          actions: [
            _button('Send', () => _sendAgain(e.capture)),
            _button('Discard', () => _discard(e.capture)),
          ])),
      ..._group('Saved on this phone', waiting, (e) => _row(e,
          status: e.capture.unreadableReason != null ? 'Waiting to send · kept as unreadable' : 'Waiting to send',
          actions: [
            _button('Undo', () => _act(() => widget.capture.undo(e.capture.localId))),
            _button('Discard', () => _discard(e.capture)),
          ])),
      ..._group('Text received', uploading, (e) => _row(e,
          status: 'Reading the label · photos ${e.uploaded} of ${e.photos.length} uploaded')),
      ..._group('Sent', sent, (e) => _row(e, status: 'Sent ${e.capture.recordNo ?? ''}'.trim())),
    ]);
  }

  /// An undone scan goes back in the queue after "Is this the right type?" (Yes, or a new type).
  Future<void> _sendAgain(LocalCapture c) async {
    final keep = await confirmTypeDialog(context, c.typeName);
    if (keep == null || !mounted) return;
    OfflineType? type;
    if (!keep) {
      final types = await widget.types?.call() ?? const <OfflineType>[];
      if (!mounted) return;
      type = await showDialog<OfflineType>(
        context: context,
        builder: (context) => SimpleDialog(
          title: const Text('Equipment type'),
          children: [
            for (final t in types)
              SimpleDialogOption(onPressed: () => Navigator.pop(context, t), child: Text(t.name)),
            if (types.isEmpty)
              const Padding(
                padding: EdgeInsets.all(16),
                child: Text('No types saved on this phone. Connect once to load them.'),
              ),
          ],
        ),
      );
      if (type == null) return;
    }
    await _act(() async {
      if (type != null) await widget.capture.changeType(c.localId, type);
      await widget.capture.confirmType(c.localId);
      await widget.capture.seal(c.localId, unreadableReason: c.unreadableReason);
    });
  }

  Widget _pausedBanner(SendStop stop) => InfoBanner(
        error: stop == SendStop.signInNeeded,
        text: switch (stop) {
          SendStop.offline => 'No connection to Pixorex (or the Wi-Fi needs you to sign in). Scans stay on this phone.',
          SendStop.signInNeeded => 'Sign in again to send your scans.',
          SendStop.serverTrouble => 'Pixorex is busy. Sending will try again shortly.',
          SendStop.busy => 'Already sending in the background.',
          SendStop.finished => '',
        },
      );

  Iterable<Widget> _group(String title, List<QueueEntry> items, Widget Function(QueueEntry) row) sync* {
    if (items.isEmpty) return;
    yield Padding(
      padding: const EdgeInsets.only(top: 8, bottom: 8),
      child: Text('$title (${items.length})',
          style: const TextStyle(fontSize: 13, fontWeight: FontWeight.w700, color: Brand.body)),
    );
    yield* items.map(row);
  }

  Widget _button(String label, VoidCallback onPressed) =>
      TextButton(onPressed: _sending ? null : onPressed, child: Text(label));

  Widget _row(QueueEntry e, {required String status, bool warn = false, List<Widget> actions = const []}) =>
      Container(
        key: ValueKey(e.capture.localId),
        margin: const EdgeInsets.only(bottom: 10),
        padding: const EdgeInsets.fromLTRB(12, 10, 4, 6),
        decoration: BoxDecoration(
          color: Colors.white,
          borderRadius: BorderRadius.circular(10),
          border: Border.all(color: warn ? Brand.warn : Brand.lineSoft, width: warn ? 1.5 : 1),
        ),
        child: Row(children: [
          Expanded(
            child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
              Text(e.capture.typeName, style: const TextStyle(fontSize: 13.5, fontWeight: FontWeight.w700)),
              Text('${e.capture.locationPath} · ${e.photos.length} photo${e.photos.length == 1 ? '' : 's'}',
                  style: const TextStyle(fontSize: 11, color: Brand.hint)),
              const SizedBox(height: 2),
              Text(status, style: TextStyle(fontSize: 12, color: warn ? Brand.errorInk : Brand.body)),
            ]),
          ),
          ...actions,
        ]),
      );
}
