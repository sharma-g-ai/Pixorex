import 'package:camera/camera.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pixorex_mobile/features/scan/photo_source.dart';

const off = 'Camera access is off. Allow it in Settings, or use Gallery.';

void main() {
  late int starts;

  /// Refused the first time; after that the phone answers (with no camera, to stay off the plugin).
  Future<DevicePhotoSource> pumpRefused(WidgetTester t) async {
    starts = 0;
    final source = DevicePhotoSource(cameras: () async {
      if (starts++ == 0) throw CameraException('CameraAccessDenied', 'denied');
      return [];
    });
    addTearDown(() { source.dispose(); }); // not awaited: its start runs on the test clock
    await t.pumpWidget(MaterialApp(home: source.viewfinder(hint: 'Fill the screen')));
    await t.pumpAndSettle();
    expect(find.text(off), findsOneWidget);
    return source;
  }

  void go(WidgetTester t, List<AppLifecycleState> states) =>
      states.forEach(t.binding.handleAppLifecycleStateChanged);

  testWidgets('GIVEN the camera was refused WHEN coming back from Settings THEN it is started again', (t) async {
    await pumpRefused(t);
    go(t, [
      AppLifecycleState.inactive,
      AppLifecycleState.hidden,
      AppLifecycleState.paused,
      AppLifecycleState.hidden,
      AppLifecycleState.inactive,
      AppLifecycleState.resumed,
    ]);
    await t.pumpAndSettle();
    expect(starts, 2);
    expect(find.text(off), findsNothing);
  });

  testWidgets('GIVEN "Don\'t allow" WHEN only the permission dialog closes THEN it is not asked again', (t) async {
    await pumpRefused(t);
    go(t, [AppLifecycleState.inactive, AppLifecycleState.resumed]);
    await t.pumpAndSettle();
    expect(starts, 1);
    expect(find.text(off), findsOneWidget);
  });

  testWidgets('GIVEN the camera was refused WHEN Take photo is tapped THEN it says why', (t) async {
    final source = await pumpRefused(t);
    await expectLater(source.shutter(), throwsA(isA<PhotoSourceException>().having((e) => e.message, 'message', off)));
  });
}
