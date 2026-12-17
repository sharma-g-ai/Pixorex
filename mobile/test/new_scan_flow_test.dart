import 'dart:convert';
import 'dart:typed_data';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:pixorex_mobile/features/scan/location_pick.dart';

import 'auth_flow_test.dart' show FakeLabelReader, Rig, json, meJson, problem, pumpApp;
import 'location_screen_test.dart' show treeJson;
import 'photo_set_screen_test.dart' show FakePhotoSource, jpeg;
import 'scan_uploader_test.dart' show FakeCaptureApi;

/// Counts the photos ML Kit is asked to read.
class CountingReader extends FakeLabelReader {
  int reads = 0;
  @override
  Future<String> read(Uint8List jpeg) {
    reads++;
    return super.read(jpeg);
  }
}

/// Everything the technician app calls in this flow.
class FlowApi extends FakeCaptureApi {
  final confirmBodies = <Object?>[];

  @override
  Future<http.Response> call(http.BaseRequest r) async {
    final p = r.url.path;
    if (p.endsWith('/me')) return json(meJson());
    if (p.endsWith('/me/scans')) return json({'items': [], 'page': {'next_cursor': null}});
    if (p.endsWith('/locations/published')) return json(treeJson);
    if (p.endsWith('/upload-complete')) {
      final body = (r as http.Request).body;
      confirmBodies.add(body.isEmpty ? null : jsonDecode(body));
    }
    return super.call(r);
  }

  List<String> get capture => calls.where((c) => c.contains('/scans')).where((c) => !c.contains('/me/')).toList();
}

Future<(Rig, FlowApi, FakePhotoSource)> openNewScan(WidgetTester t, {FakeLabelReader? reader}) async {
  t.view.physicalSize = const Size(1170, 2532);
  t.view.devicePixelRatio = 3;
  addTearDown(t.view.reset);
  final api = FlowApi();
  final source = FakePhotoSource([jpeg(40), jpeg(80), jpeg(120)]);
  final rig = Rig(api.call);
  await rig.session.signIn(loginHint: 'j@x.co');
  await pumpApp(t, rig, photoSource: () => source, labelReader: reader == null ? null : () => reader);
  await t.tap(find.byTooltip('New scan'));
  await t.pumpAndSettle();
  return (rig, api, source);
}

Future<void> takeTwoPhotos(WidgetTester t) async {
  await t.tap(find.byKey(const Key('shutter')));
  await t.pumpAndSettle();
  expect(find.text('Photo 1 of 1'), findsOneWidget);

  await t.tap(find.text('Add photo'));
  await t.pumpAndSettle();
  await t.tap(find.byKey(const Key('shutter')));
  await t.pumpAndSettle();
}

Future<void> takeTwoPhotosAndChooseBin05A(WidgetTester t) async {
  await takeTwoPhotos(t);
  await t.tap(find.text('Next · 2 photos'));
  await t.pumpAndSettle();

  expect(find.text('Choose location'), findsOneWidget); // first scan in this unit
  expect(find.text('2 photos · ready to submit'), findsOneWidget);
  await t.tap(find.text('Choose').first);
  await t.pumpAndSettle();
  for (final pick in ['Building C', 'Paint Shop', 'Bin 05', 'A']) {
    await t.tap(find.text(pick));
    await t.pumpAndSettle();
  }
}

void main() {
  testWidgets('GIVEN a technician WHEN they capture, choose a location and submit '
      'THEN the scan is created, photos uploaded, extraction queued, and New scan is ready again', (t) async {
    final (rig, api, _) = await openNewScan(t);
    await takeTwoPhotosAndChooseBin05A(t);
    expect(api.capture, isEmpty); // nothing is sent before Submit

    await t.tap(find.text('Submit scan'));
    await t.pumpAndSettle();

    expect(api.capture, [
      'POST /business-units/b1/scans',
      'PUT /scans/scan-1/photos/1',
      'PUT /scans/scan-1/photos/2',
      'POST /scans/scan-1/upload-complete',
    ]);
    expect(api.bodies.single['client_capture_id'], api.keys.single);
    expect(api.bodies.single['location_node_id'], 'A');
    // No type: the worker's one AI call picks it from the text sent with upload-complete.
    expect(api.bodies.single.containsKey('equipment_type_id'), isFalse);
    expect(api.confirmBodies.single, {'ocr_texts': ['LABEL TEXT 1', 'LABEL TEXT 2']});

    expect(find.text('Scan queued — extracting in background'), findsOneWidget);
    expect(find.text('New scan'), findsOneWidget);

    final saved = await LastLocationStore(rig.mem, userId: 'u1').read('b1');
    expect(saved?.nodeIds, ['Plant 04', 'Building C', 'Paint Shop', 'Bin 05', 'A']);

    // It goes away by itself, so the shutter and the next photo set stay clear.
    await t.pump(const Duration(seconds: 6));
    await t.pumpAndSettle();
    expect(find.text('Scan queued — extracting in background'), findsNothing);
  });

  testWidgets('GIVEN the connection drops WHEN Submit is pressed THEN New scan is ready at once, '
      'and the scan is sent once the connection is back', (t) async {
    final (_, api, _) = await openNewScan(t);
    await takeTwoPhotosAndChooseBin05A(t);
    var down = true;
    api.override = (r) => down && r.method == 'PUT' ? throw http.ClientException('down') : null;

    await t.tap(find.text('Submit scan'));
    // Not pumpAndSettle: the "Sending" spinner turns until the scan is sent.
    await t.pump();
    await t.pump(const Duration(seconds: 1));
    expect(find.text('New scan'), findsOneWidget); // the technician goes on scanning
    expect(find.text('Choose location'), findsNothing);
    expect(find.text('Sending 1 scan…'), findsOneWidget); // waiting for a connection, not lost

    down = false;
    await t.pump(const Duration(seconds: 3)); // the queue tries again by itself
    await t.pump();
    await t.pumpAndSettle();
    expect(api.keys.toSet(), hasLength(1)); // same client_capture_id both times
    expect(api.calls.where((c) => c.endsWith('/upload-complete')), hasLength(1));
    expect(find.text('Sending 1 scan…'), findsNothing);
  });

  testWidgets('GIVEN the API refuses a scan WHEN it is sent in the background THEN it stays on screen '
      'with Retry and Discard, and Discard removes it on the phone and the server', (t) async {
    final (_, api, _) = await openNewScan(t);
    await takeTwoPhotosAndChooseBin05A(t);
    api.override = (r) => r.method == 'PUT' ? problem(422, 'photo-invalid') : null;

    await t.tap(find.text('Submit scan'));
    await t.pumpAndSettle();
    expect(find.text("Couldn't send a scan: detail for photo-invalid"), findsOneWidget);
    await t.pump(const Duration(minutes: 2)); // no retry by itself: it needs the technician
    expect(api.calls.where((c) => c.startsWith('PUT')), hasLength(1));

    await t.tap(find.text('Discard'));
    await t.pumpAndSettle();
    expect(find.textContaining("Couldn't send a scan"), findsNothing);
    expect(api.calls, contains('POST /scans/scan-1/discard'));
  });

  testWidgets('GIVEN photos are taken WHEN Next is pressed THEN their labels were already read '
      'while the technician was still capturing', (t) async {
    final reader = CountingReader();
    await openNewScan(t, reader: reader);
    await takeTwoPhotos(t);
    expect(reader.reads, 2); // both read before Next
    await t.tap(find.text('Next · 2 photos'));
    await t.pumpAndSettle();
    expect(reader.reads, 2); // not read again
    expect(find.text('Choose location'), findsOneWidget);
  });

  testWidgets('GIVEN a second scan WHEN it reaches the location THEN the last one is pre-selected', (t) async {
    final (_, _, source) = await openNewScan(t);
    await takeTwoPhotosAndChooseBin05A(t);
    await t.tap(find.text('Submit scan'));
    await t.pumpAndSettle();

    source.shots.add(jpeg(160));
    await t.tap(find.byKey(const Key('shutter')));
    await t.pumpAndSettle();
    await t.tap(find.text('Next · 1 photo'));
    await t.pumpAndSettle();
    expect(find.text('Confirm location'), findsOneWidget);
    expect(find.text('Bin 05 · A'), findsOneWidget);
    expect(find.textContaining(RegExp(r'^Used for your last scan, \d{1,2} \w{3} \d{2}:\d{2}:\d{2}$')), findsOneWidget);
  });

  testWidgets('GIVEN the camera is closed without a photo WHEN back on New scan THEN nothing happens', (t) async {
    final (_, api, source) = await openNewScan(t);
    source.shots.clear();
    await t.tap(find.text('Gallery'));
    await t.pumpAndSettle();
    expect(find.text('New scan'), findsOneWidget);
    expect(api.capture, isEmpty);
  });

  testWidgets('GIVEN a new scan WHEN on the location screen THEN it is shown as a paint label',
      (t) async {
    final (_, api, _) = await openNewScan(t);
    await takeTwoPhotosAndChooseBin05A(t);
    expect(find.text('Paint label'), findsOneWidget);
    expect(api.calls.where((c) => c.contains('equipment-types')), isEmpty); // no type list to load
  });

  testWidgets('GIVEN nothing is read from the photos WHEN Next is pressed THEN a message, and the API is not asked',
      (t) async {
    final (_, api, _) = await openNewScan(t, reader: FakeLabelReader(['', '  ']));
    await takeTwoPhotos(t);
    await t.tap(find.text('Next · 2 photos'));
    await t.pumpAndSettle();
    expect(find.text('No text could be read. Retake the photos closer to the label.'), findsOneWidget);
    expect(find.text('Choose location'), findsNothing);
    expect(api.capture, isEmpty);
  });
}
