import 'dart:async';

import 'package:flutter/foundation.dart';

import '../../core/api_exception.dart';

/// One captured scan waiting to be sent (create, photos, upload-complete: [send]).
class QueuedScan {
  QueuedScan({required this.userId, required this.send, this.onSent, this.onDiscard});

  /// The technician who captured it: it is only sent while they are signed in (PRD AT-02).
  final String userId;
  final Future<void> Function() send;
  final VoidCallback? onSent;

  /// Undoes a half-sent scan on the server (best effort) when the technician discards it.
  final Future<void> Function()? onDiscard;

  QueuedScanState state = QueuedScanState.waiting;

  /// Why the last try failed; shown with Retry and Discard when [state] is failed.
  String? problem;
  int _networkTries = 0;
}

enum QueuedScanState { waiting, sending, failed }

/// Sends captured scans in the background so the technician can go on scanning
/// (async check, 4 Dec 2026). Oldest first and at most [maxAtOnce] at a time
/// (docs/mobile-api.md, "Sending a backlog"). A lost connection is retried by itself, with a
/// growing wait; any other refusal waits for the technician (Retry or Discard), and nothing is
/// dropped silently (PRD FR-4.3).
///
/// Held in memory for the app's run: a scan still here when the app is closed is lost, as it
/// was before this queue. The encrypted queue saved on the phone (PRD FR-4.3, MOB-04) is A0
/// work (CONSTITUTION §5: mobile secure storage).
class ScanSendQueue extends ChangeNotifier {
  ScanSendQueue({required this.currentUserId, this.maxAtOnce = 2, this.backoff = _backoff});
  final String? Function() currentUserId;
  final int maxAtOnce;
  final Duration Function(int tries) backoff;

  final _items = <QueuedScan>[];
  final _timers = <QueuedScan, Timer>{};

  static Duration _backoff(int tries) => Duration(seconds: const [3, 10, 30, 60][tries.clamp(1, 4) - 1]);

  List<QueuedScan> get items => List.unmodifiable(_items);
  int get pending => _items.where((s) => s.state != QueuedScanState.failed).length;
  List<QueuedScan> get failed => _items.where((s) => s.state == QueuedScanState.failed).toList();

  void add(QueuedScan scan) {
    _items.add(scan);
    notifyListeners();
    pump();
  }

  void retry(QueuedScan scan) {
    if (scan.state != QueuedScanState.failed) return;
    scan
      ..state = QueuedScanState.waiting
      ..problem = null;
    notifyListeners();
    pump();
  }

  /// Only the technician's own choice removes a scan that couldn't be sent.
  void discard(QueuedScan scan) {
    if (scan.state == QueuedScanState.sending) return;
    _timers.remove(scan)?.cancel();
    _items.remove(scan);
    notifyListeners();
    scan.onDiscard?.call().catchError((Object _) {});
  }

  /// Starts what may start now. Also call it after sign-in, so a technician's held scans go.
  void pump() {
    final user = currentUserId();
    var sending = _items.where((s) => s.state == QueuedScanState.sending).length;
    for (final scan in List.of(_items)) {
      if (sending >= maxAtOnce) break;
      if (scan.state != QueuedScanState.waiting || _timers.containsKey(scan) || scan.userId != user) continue;
      sending++;
      unawaited(_run(scan));
    }
  }

  Future<void> _run(QueuedScan scan) async {
    scan.state = QueuedScanState.sending;
    notifyListeners();
    try {
      await scan.send();
      _items.remove(scan);
      scan.onSent?.call();
    } on ApiException catch (e) {
      if (e.isNetwork) {
        scan
          ..state = QueuedScanState.waiting
          ..problem = 'Waiting for a connection'
          .._networkTries += 1;
        _timers[scan] = Timer(backoff(scan._networkTries), () {
          _timers.remove(scan);
          pump();
        });
      } else {
        scan
          ..state = QueuedScanState.failed
          ..problem = e.message;
      }
    } catch (_) {
      scan
        ..state = QueuedScanState.failed
        ..problem = "The scan couldn't be sent.";
    }
    notifyListeners();
    pump();
  }

  @override
  void dispose() {
    for (final t in _timers.values) {
      t.cancel();
    }
    super.dispose();
  }
}
