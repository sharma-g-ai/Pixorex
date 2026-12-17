import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

import 'auth_flow_test.dart' show json, problem;
import 'review_screen_test.dart' show ReviewApi, fieldJson, pumpReview, submitOn, valve;

/// A scan whose batch, the field scans are counted by, was not read.
ReviewApi batchApi({bool online = true, List<String>? asked}) {
  final api = ReviewApi();
  final batch = fieldJson('batch', 'Batch', null, flags: ['missing_required'], required: true)
    ..['is_primary_key'] = true;
  final size = fieldJson('size', 'Size', null, flags: ['missing_required'], required: true);
  api.scan = valve()..['fields'] = [batch, size];
  api.override = (r) {
    if (!r.url.path.endsWith('/count-values')) return null;
    asked?.add('${r.url.path}?${r.url.queryParameters['q'] ?? ''}');
    if (!online) return problem(503, 'unavailable');
    return json({
      'items': [
        {'value': 'B-1023', 'count': 12},
        {'value': 'B-20', 'count': 1},
      ],
    });
  };
  return api;
}

final batchBox = find.widgetWithText(TextField, 'Add batch');
final list = find.byKey(const Key('used-values'));

void main() {
  testWidgets('GIVEN an empty count field WHEN tapped THEN values already used are offered, and one tap fills it', (t) async {
    final asked = <String>[];
    await pumpReview(t, api: batchApi(asked: asked));
    expect(list, findsNothing);
    expect(submitOn(t), isFalse);
    await t.tap(batchBox);
    await t.pumpAndSettle();
    expect(asked.single, endsWith('/equipment-types/t1/count-values?'));
    expect(find.text('12 scans'), findsOneWidget);
    expect(find.text('1 scan'), findsOneWidget);
    await t.tap(find.text('B-1023'));
    await t.pumpAndSettle();
    expect(list, findsNothing);
    expect(find.text('Corrected'), findsOneWidget);
    expect(find.byKey(const Key('count-field-hint')), findsNothing);
  });

  testWidgets('GIVEN typing THEN it asks once after a pause, for what is typed', (t) async {
    final asked = <String>[];
    await pumpReview(t, api: batchApi(asked: asked));
    await t.tap(batchBox);
    await t.pumpAndSettle();
    await t.enterText(batchBox, 'b-1');
    await t.pump(const Duration(milliseconds: 100));
    await t.enterText(find.byType(TextField).first, 'b-10');
    await t.pumpAndSettle(const Duration(milliseconds: 400));
    expect(asked.map((a) => a.split('?').last), ['', 'b-10']);
  });

  testWidgets('GIVEN no connection THEN nothing is offered and the value can still be typed', (t) async {
    await pumpReview(t, api: batchApi(online: false));
    await t.tap(batchBox);
    await t.pumpAndSettle();
    expect(list, findsNothing);
    await t.enterText(batchBox, 'B-77');
    await t.testTextInput.receiveAction(TextInputAction.done);
    await t.pumpAndSettle(const Duration(milliseconds: 400));
    expect(find.text('B-77'), findsOneWidget);
    expect(find.text('Corrected'), findsOneWidget);
  });

  testWidgets('GIVEN another field THEN nothing is asked or offered', (t) async {
    final asked = <String>[];
    await pumpReview(t, api: batchApi(asked: asked));
    await t.tap(find.widgetWithText(TextField, 'Add size'));
    await t.pumpAndSettle();
    expect(asked, isEmpty);
  });
}
