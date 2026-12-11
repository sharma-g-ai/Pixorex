/// Runs the sender while the app is open: after a scan is sealed, when the app comes back to
/// the foreground, when the network changes, and every minute. WorkManager covers the time the
/// app is closed (background_sender.dart); the database lease keeps the two from overlapping.
library;

import 'dart:async';

import 'package:connectivity_plus/connectivity_plus.dart';
import 'package:flutter/widgets.dart';

import 'offline_runtime.dart';
import 'sender.dart';

class OfflineSync with WidgetsBindingObserver {
  OfflineSync(this.runtime, {this.networkChanges, this.every = const Duration(minutes: 1)});

  final OfflineRuntime runtime;
  final Duration every;
  /// Tests pass their own; the app listens to connectivity_plus.
  final Stream<Object?>? networkChanges;

  /// Bumped after every run and every local change, so counts and lists refresh.
  final changes = ValueNotifier<int>(0);

  /// How the last run ended (offline, sign-in needed, ...), for the queue screen.
  SendReport? last;

  String? _userId;
  Future<SendReport?>? _running;
  StreamSubscription<Object?>? _net;
  Timer? _timer;

  String? get userId => _userId;

  void start() {
    WidgetsBinding.instance.addObserver(this);
    _net = (networkChanges ?? Connectivity().onConnectivityChanged).listen((_) => sendNow());
    _timer = Timer.periodic(every, (_) => sendNow());
  }

  /// The signed-in technician; the queue sends only their scans.
  void signedIn(String userId) {
    if (_userId == userId) return;
    _userId = userId;
    unawaited(runtime.rememberUser(userId));
    sendNow();
  }

  void signedOut() => _userId = null;

  /// One run at a time; a second call while running gets the same run.
  Future<SendReport?> sendNow() {
    final user = _userId;
    if (user == null) return Future.value(null);
    return _running ??= () async {
      try {
        last = await runtime.sender('app').run(user);
        return last;
      } catch (_) {
        return null; // a failed run leaves everything queued; the next trigger tries again
      } finally {
        _running = null;
        changed();
      }
    }();
  }

  void changed() => changes.value++;

  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    if (state == AppLifecycleState.resumed) sendNow();
  }

  void dispose() {
    WidgetsBinding.instance.removeObserver(this);
    _net?.cancel();
    _timer?.cancel();
    changes.dispose();
  }
}
