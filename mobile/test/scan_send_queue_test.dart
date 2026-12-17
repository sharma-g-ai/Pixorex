import 'dart:async';

import 'package:flutter_test/flutter_test.dart';
import 'package:pixorex_mobile/core/api_exception.dart';
import 'package:pixorex_mobile/features/scan/scan_send_queue.dart';

/// A send the test finishes by hand.
class Send {
  final _done = Completer<void>();
  bool started = false;
  Future<void> call() {
    started = true;
    return _done.future;
  }

  void finish() => _done.complete();
  void fail(ApiException e) => _done.completeError(e);
}

void main() {
  String? user = 'u1';
  late ScanSendQueue queue;
  setUp(() {
    user = 'u1';
    queue = ScanSendQueue(currentUserId: () => user, backoff: (_) => const Duration(milliseconds: 300));
  });

  test('GIVEN three scans WHEN queued THEN two are sent at once, oldest first, then the third', () async {
    final sends = [Send(), Send(), Send()];
    for (final s in sends) {
      queue.add(QueuedScan(userId: 'u1', send: s.call));
    }
    expect([for (final s in sends) s.started], [true, true, false]);
    expect(queue.pending, 3);

    sends[0].finish();
    await pumpEventQueue();
    expect(sends[2].started, isTrue);
    sends[1].finish();
    sends[2].finish();
    await pumpEventQueue();
    expect(queue.items, isEmpty);
  });

  test('GIVEN another technician is signed in WHEN a scan is queued THEN it waits for its own technician', () async {
    user = 'u2';
    final s = Send();
    queue.add(QueuedScan(userId: 'u1', send: s.call));
    expect(s.started, isFalse);

    user = 'u1';
    queue.pump(); // the app pumps on every session change
    expect(s.started, isTrue);
  });

  test('GIVEN a lost connection WHEN sending THEN it is tried again by itself', () async {
    var tries = 0;
    queue.add(QueuedScan(
      userId: 'u1',
      send: () async {
        tries++;
        if (tries == 1) throw ApiException.network();
      },
    ));
    await pumpEventQueue();
    expect(tries, 1);
    expect(queue.failed, isEmpty); // waiting, not failed
    expect(queue.pending, 1);
    await Future<void>.delayed(const Duration(milliseconds: 600));
    await pumpEventQueue();
    expect(tries, 2);
    expect(queue.items, isEmpty);
  });

  test('GIVEN a refusal WHEN sending THEN it stays as failed until Retry, and is never dropped by itself', () async {
    final first = Send();
    final scan = QueuedScan(userId: 'u1', send: first.call);
    queue.add(scan);
    first.fail(ApiException(status: 422, code: 'photo-invalid', title: 'Photo 1 is not a JPEG.'));
    await pumpEventQueue();
    expect(queue.failed.single.problem, 'Photo 1 is not a JPEG.');

    queue.retry(scan);
    expect(scan.state, QueuedScanState.sending);
  });
}
