import 'dart:typed_data';

import 'package:flutter_test/flutter_test.dart';
import 'package:image/image.dart' as img;
import 'package:pixorex_mobile/features/scan/label_enhance.dart';

OcrLine line(String t, double? c, double top, {double h = 20, double left = 10, double right = 300}) =>
    OcrLine(t, c, left, top, right, top + h);

void main() {
  const s = EnhanceSettings(minConfidence: 0.8);

  test('GIVEN lines WHEN some are unsure, small or code-like THEN only those count as weak', () {
    expect(isWeak(line('TRACTOR', 0.95, 0), s), isFalse);
    expect(isWeak(line('MFD 08/2023', 0.5, 0), s), isTrue);
    expect(isWeak(line('no confidence', null, 0), s), isFalse);
    expect(isWeak(line('tiny', 0.95, 0, h: 10), const EnhanceSettings(smallHeightPx: 14)), isTrue);
    expect(isWeak(line('BATCH M263', 0.95, 0), const EnhanceSettings(codeLines: true)), isTrue);
  });

  test('GIVEN weak lines that touch WHEN grouped THEN one region covers them, the weakest region first', () {
    final lines = [
      line('ok', 0.99, 0),
      line('a', 0.7, 100),
      line('b', 0.6, 122), // touches "a" once the margin is added
      line('c', 0.3, 400),
    ];
    final r = weakRegions(lines, s, width: 1000, height: 1000);
    expect(r, hasLength(2));
    expect(r.first.lines, [3]); // confidence 0.3 first
    expect(r.last.lines..sort(), [1, 2]);
    expect(r.last.top, lessThan(100));
    expect(r.last.bottom, greaterThan(142));
  });

  test('GIVEN a region WHEN mapped to the full photo THEN its text is enlarged towards the target height, capped', () {
    final r = Region(100, 50, 300, 80, [0])..lineHeight = 12;
    final j = cropJob(r, const EnhanceSettings(targetHeightPx: 48, maxScale: 3), prepScale: 2);
    expect([j.left, j.top, j.width, j.height], [200, 100, 400, 60]);
    expect(j.scale, 2); // 12 px prepared = 24 px full; 48 / 24
    final big = cropJob(Region(0, 0, 10, 10, [0])..lineHeight = 2, const EnhanceSettings(maxScale: 3), prepScale: 1);
    expect(big.scale, 3);
    final wide = cropJob(Region(0, 0, 1500, 20, [0])..lineHeight = 10, const EnhanceSettings(targetHeightPx: 48), prepScale: 1);
    expect(wide.scale, closeTo(2000 / 1500, 0.001)); // capped by the longest side
  });

  test('GIVEN a second reading WHEN merged THEN it replaces the weak lines only if more confident, '
      'or joins them in union mode', () {
    final pass1 = [line('HEAD', 0.99, 0), line('MFG 0B/2O23', 0.5, 100), line('TAIL', 0.99, 200)];
    final regions = weakRegions(pass1, s, width: 1000, height: 1000);
    final better = [
      [line('MFG 08/2023', 0.9, 0)]
    ];
    final worse = [
      [line('MF6 08/2023', 0.3, 0)]
    ];
    expect(mergeReadings(pass1, regions, better, s), 'HEAD\nMFG 08/2023\nTAIL');
    expect(mergeReadings(pass1, regions, worse, s), 'HEAD\nMFG 0B/2O23\nTAIL');
    const union = EnhanceSettings(minConfidence: 0.8, merge: 'union');
    expect(mergeReadings(pass1, regions, worse, union), 'HEAD\nMFG 0B/2O23\nMF6 08/2023\nTAIL');
  });

  test('GIVEN a photo WHEN regions are cut THEN each comes back as a larger JPEG with a white border', () {
    final photo = img.Image(width: 400, height: 300);
    img.fill(photo, color: img.ColorRgb8(30, 30, 30));
    final jpeg = Uint8List.fromList(img.encodeJpg(photo));
    final crops = cropRegions(jpeg, const [CropJob(10, 10, 100, 40, 2)], 'contrast');
    final out = img.decodeJpg(crops.single)!;
    expect([out.width, out.height], [240, 120]); // 2x, plus 20 px each side
    expect(out.getPixel(2, 2).r, greaterThan(240)); // border
  });
}
