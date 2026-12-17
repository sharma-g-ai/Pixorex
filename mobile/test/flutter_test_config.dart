import 'dart:async';

import 'package:pixorex_mobile/features/scan/photo_prep.dart';

/// Runs before every test file: photo preparation stays on the test's own (fake) clock.
Future<void> testExecutable(FutureOr<void> Function() testMain) async {
  prepareInIsolate = false;
  await testMain();
}
