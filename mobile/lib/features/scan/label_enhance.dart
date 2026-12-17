/// Second look at the weak parts of a label (ML Kit accuracy work, Dec 2026).
///
/// ML Kit reads the whole prepared photo once (pass 1). Lines it is unsure of (low confidence),
/// lines printed small, and code-like lines (digits: dates, batch, prices) are cut out of the
/// full-size photo, enlarged to a readable text height, optionally cleaned, and read again
/// (pass 2). The second reading replaces the first where ML Kit is more confident in it.
/// Everything here is plain Dart so it can be tested without a phone; the image work runs in an
/// isolate ([cropRegions]).
library;

import 'dart:math' as math;
import 'dart:typed_data';

import 'package:image/image.dart' as img;

/// One line ML Kit read: text, confidence (null when ML Kit gives none), box in the pixels of
/// the image it read.
class OcrLine {
  const OcrLine(this.text, this.confidence, this.left, this.top, this.right, this.bottom, {this.angle});
  final String text;
  final double? confidence;
  final double left, top, right, bottom;
  final double? angle;

  double get height => bottom - top;
  double get width => right - left;

  Map<String, Object?> toJson() => {
        't': text,
        'c': confidence,
        'b': [left.round(), top.round(), right.round(), bottom.round()],
        'a': angle,
      };
}

/// What counts as weak, and how a weak region is read again. Read from a JSON config so the
/// benchmark can try settings without a new build.
class EnhanceSettings {
  const EnhanceSettings({
    this.name = 'weak',
    this.minConfidence = 0.8,
    this.smallHeightPx = 0,
    this.codeLines = false,
    this.allLines = false,
    this.targetHeightPx = 48,
    this.maxScale = 4,
    this.marginLines = 0.6,
    this.maxRegions = 6,
    this.clean = 'none',
    this.merge = 'replace',
  });

  final String name;

  /// A line read with less confidence than this is read again.
  final double minConfidence;

  /// A line shorter than this (pixels of the prepared photo) is read again; 0: off.
  final double smallHeightPx;

  /// Lines with digits (dates, batch, prices, codes) are read again whatever their confidence.
  final bool codeLines;

  /// Every line is read again (upper bound for this approach; slow).
  final bool allLines;

  /// Enlarge the cut-out so its lines are about this tall (pixels), at most [maxScale] times.
  final double targetHeightPx;
  final double maxScale;

  /// Margin around a region, in line heights.
  final double marginLines;
  final int maxRegions;

  /// `none`, `contrast` (grey, stretched) or `dots` (grey, slight blur, stretched: joins
  /// dot-matrix print into strokes).
  final String clean;

  /// `replace`: a weak line is swapped for the second reading when ML Kit is more confident in
  /// it; `union`: both are kept.
  final String merge;

  factory EnhanceSettings.fromJson(Map<String, dynamic> j) => EnhanceSettings(
        name: j['name'] as String? ?? 'weak',
        minConfidence: (j['min_confidence'] as num?)?.toDouble() ?? 0.8,
        smallHeightPx: (j['small_height_px'] as num?)?.toDouble() ?? 0,
        codeLines: j['code_lines'] as bool? ?? false,
        allLines: j['all_lines'] as bool? ?? false,
        targetHeightPx: (j['target_height_px'] as num?)?.toDouble() ?? 48,
        maxScale: (j['max_scale'] as num?)?.toDouble() ?? 4,
        marginLines: (j['margin_lines'] as num?)?.toDouble() ?? 0.6,
        maxRegions: j['max_regions'] as int? ?? 6,
        clean: j['clean'] as String? ?? 'none',
        merge: j['merge'] as String? ?? 'replace',
      );
}

final _digit = RegExp(r'\d');

bool isWeak(OcrLine l, EnhanceSettings s) =>
    s.allLines ||
    (l.confidence != null && l.confidence! < s.minConfidence) ||
    (s.smallHeightPx > 0 && l.height < s.smallHeightPx) ||
    (s.codeLines && _digit.hasMatch(l.text));

/// A part of the photo to read again, in prepared-photo pixels, with the lines it covers.
class Region {
  Region(this.left, this.top, this.right, this.bottom, this.lines);
  double left, top, right, bottom;
  final List<int> lines;
  double lineHeight = 0;
}

/// Weak lines grouped into regions: lines that touch (after the margin) share one, so one read
/// covers a block of small print. The weakest regions first, at most [EnhanceSettings.maxRegions].
List<Region> weakRegions(List<OcrLine> lines, EnhanceSettings s, {required double width, required double height}) {
  final regions = <Region>[];
  for (var i = 0; i < lines.length; i++) {
    final l = lines[i];
    if (!isWeak(l, s) || l.height <= 0) continue;
    final m = l.height * s.marginLines;
    final r = Region(math.max(0, l.left - m), math.max(0, l.top - m), math.min(width, l.right + m),
        math.min(height, l.bottom + m), [i])
      ..lineHeight = l.height;
    regions.add(r);
  }
  // Merge overlapping regions of similar text height (very different sizes need different zooms).
  var merged = true;
  while (merged) {
    merged = false;
    for (var a = 0; a < regions.length && !merged; a++) {
      for (var b = a + 1; b < regions.length && !merged; b++) {
        final x = regions[a], y = regions[b];
        final overlap = x.left < y.right && y.left < x.right && x.top < y.bottom && y.top < x.bottom;
        final ratio = x.lineHeight / y.lineHeight;
        if (overlap && ratio > 0.6 && ratio < 1.67) {
          x
            ..left = math.min(x.left, y.left)
            ..top = math.min(x.top, y.top)
            ..right = math.max(x.right, y.right)
            ..bottom = math.max(x.bottom, y.bottom)
            ..lineHeight = math.min(x.lineHeight, y.lineHeight)
            ..lines.addAll(y.lines);
          regions.removeAt(b);
          merged = true;
        }
      }
    }
  }
  double worst(Region r) => r.lines.map((i) => lines[i].confidence ?? 1).reduce(math.min);
  regions.sort((a, b) => worst(a).compareTo(worst(b)));
  return regions.take(s.maxRegions).toList();
}

/// Longest side of an enlarged cut-out.
const maxCropSide = 2000;

/// A region as a crop job for the isolate: a rectangle of the full-size photo and the scale
/// that brings its text to the target height.
class CropJob {
  const CropJob(this.left, this.top, this.width, this.height, this.scale);
  final int left, top, width, height;
  final double scale;
}

/// [prepScale]: full-size pixels per prepared pixel (≥ 1 when the photo was shrunk to 2400 px).
CropJob cropJob(Region r, EnhanceSettings s, {required double prepScale}) {
  final lineFull = r.lineHeight * prepScale;
  final w = ((r.right - r.left) * prepScale).ceil(), h = ((r.bottom - r.top) * prepScale).ceil();
  // ML Kit shrinks large inputs itself: a cut-out larger than [maxCropSide] only costs time.
  final fit = maxCropSide / math.max(1, math.max(w, h));
  final scale = math.min((s.targetHeightPx / math.max(1, lineFull)).clamp(1.0, s.maxScale), math.max(1.0, fit)).toDouble();
  return CropJob((r.left * prepScale).floor(), (r.top * prepScale).floor(), w, h, scale);
}

/// Cuts the jobs out of the full-size photo (EXIF turn baked in), enlarges and cleans each, and
/// returns one JPEG per job. Run it in an isolate: it decodes the full photo once.
List<Uint8List> cropRegions(Uint8List original, List<CropJob> jobs, String clean) {
  final decoded = img.decodeImage(original);
  if (decoded == null) return const [];
  final turned = decoded.exif.imageIfd.hasOrientation && decoded.exif.imageIfd.orientation != 1;
  final photo = turned ? img.bakeOrientation(decoded) : decoded;
  final out = <Uint8List>[];
  for (final j in jobs) {
    final x = j.left.clamp(0, photo.width - 1), y = j.top.clamp(0, photo.height - 1);
    final w = j.width.clamp(1, photo.width - x), h = j.height.clamp(1, photo.height - y);
    var crop = img.copyCrop(photo, x: x, y: y, width: w, height: h);
    if (j.scale > 1.05) {
      crop = img.copyResize(crop,
          width: (w * j.scale).round(), height: (h * j.scale).round(), interpolation: img.Interpolation.linear);
    }
    if (clean == 'contrast' || clean == 'dots') {
      crop = img.grayscale(crop);
      if (clean == 'dots') crop = img.gaussianBlur(crop, radius: math.max(1, (j.scale * 0.8).round()));
      crop = img.normalize(crop, min: 0, max: 255);
    }
    // A white border: ML Kit misses text that touches the edge.
    final padded = img.Image(width: crop.width + 40, height: crop.height + 40, numChannels: crop.numChannels);
    img.fill(padded, color: img.ColorRgb8(255, 255, 255));
    img.compositeImage(padded, crop, dstX: 20, dstY: 20);
    out.add(img.encodeJpg(padded, quality: 95));
  }
  return out;
}

/// The pass-1 lines, with each region's weak lines swapped for (or joined by) its second reading
/// when that reading is more confident. Lines stay in pass-1 order; a region's new lines take the
/// place of its first weak line.
String mergeReadings(List<OcrLine> pass1, List<Region> regions, List<List<OcrLine>> pass2, EnhanceSettings s) {
  double mean(Iterable<OcrLine> ls) {
    final c = ls.map((l) => l.confidence).nonNulls.toList();
    return c.isEmpty ? 0 : c.reduce((a, b) => a + b) / c.length;
  }

  final replaced = <int, List<String>>{};
  final dropped = <int>{};
  for (var r = 0; r < regions.length && r < pass2.length; r++) {
    final again = pass2[r].where((l) => l.text.trim().isNotEmpty).toList();
    if (again.isEmpty) continue;
    final weak = regions[r].lines.where((i) => isWeak(pass1[i], s)).toList()..sort();
    if (weak.isEmpty) continue;
    final better = mean(again) > mean(weak.map((i) => pass1[i]));
    if (s.merge == 'union' || better) {
      replaced[weak.first] = again.map((l) => l.text).toList();
      if (s.merge == 'replace') dropped.addAll(weak.skip(1));
    }
  }
  final out = <String>[];
  for (var i = 0; i < pass1.length; i++) {
    if (dropped.contains(i)) continue;
    final again = replaced[i];
    if (again == null || s.merge == 'union') out.add(pass1[i].text);
    if (again != null) out.addAll(again);
  }
  return out.join('\n');
}

// ---- Round 2: cheap second readings from pixels already decoded (ML Kit work, Dec 2026) ------

/// RGBA pixels of a photo shrunk so its longest side is at most [maxSide], decoded by the engine
/// (native code, off the UI thread, EXIF turn applied) instead of the Dart decoder.
class Pixels {
  const Pixels(this.rgba, this.width, this.height);
  final Uint8List rgba;
  final int width, height;
}

img.Image pixelsToImage(Pixels p) =>
    img.Image.fromBytes(width: p.width, height: p.height, bytes: p.rgba.buffer, numChannels: 4, order: img.ChannelOrder.rgba);

/// The prepared JPEG plus one JPEG per [views] name, from the same pixels:
///   contrast  grey, levels stretched between the 1st and 99th percentile
///   sharpen   unsharp: the image plus its difference from a slight blur
///   half      the longest side at 1200 px (a second, smaller look)
List<Uint8List> encodeViews(Pixels p, List<String> views, {int quality = 88}) {
  final image = pixelsToImage(p);
  final out = <Uint8List>[img.encodeJpg(image, quality: quality)];
  for (final v in views) {
    out.add(img.encodeJpg(viewOf(image, v), quality: 90));
  }
  return out;
}

/// One view only (see [encodeViews]), as a JPEG.
Uint8List encodeView(Pixels p, String view) => img.encodeJpg(viewOf(pixelsToImage(p), view), quality: 90);

img.Image viewOf(img.Image image, String v) => switch (v) {
      'contrast' => stretch(img.grayscale(image.clone())),
      'sharpen' => img.convolution(image.clone(), filter: const [0, -1, 0, -1, 5, -1, 0, -1, 0]),
      'half' => img.copyResize(image, width: image.width >= image.height ? 1200 : null, height: image.height > image.width ? 1200 : null),
      _ => image,
    };

/// Grey levels stretched so the 1st percentile becomes black and the 99th white.
img.Image stretch(img.Image grey) {
  final hist = List<int>.filled(256, 0);
  for (final px in grey) {
    hist[px.r.toInt()]++;
  }
  final total = grey.width * grey.height;
  var lo = 0, hi = 255, acc = 0;
  for (var i = 0; i < 256; i++) {
    acc += hist[i];
    if (acc >= total * 0.01) {
      lo = i;
      break;
    }
  }
  acc = 0;
  for (var i = 255; i >= 0; i--) {
    acc += hist[i];
    if (acc >= total * 0.01) {
      hi = i;
      break;
    }
  }
  if (hi - lo < 16) return grey;
  final scale = 255 / (hi - lo);
  for (final px in grey) {
    final v = ((px.r - lo) * scale).clamp(0, 255);
    px
      ..r = v
      ..g = v
      ..b = v;
  }
  return grey;
}

/// Cut-outs from the prepared pixels (no second decode), enlarged and contrast-stretched.
List<Uint8List> cropFromPixels(Pixels p, List<CropJob> jobs) {
  final image = pixelsToImage(p);
  final out = <Uint8List>[];
  for (final j in jobs) {
    final x = j.left.clamp(0, image.width - 1), y = j.top.clamp(0, image.height - 1);
    final w = j.width.clamp(1, image.width - x), h = j.height.clamp(1, image.height - y);
    var crop = img.copyCrop(image, x: x, y: y, width: w, height: h);
    if (j.scale > 1.05) crop = img.copyResize(crop, width: (w * j.scale).round(), height: (h * j.scale).round());
    crop = stretch(img.grayscale(crop));
    final padded = img.Image(width: crop.width + 40, height: crop.height + 40);
    img.fill(padded, color: img.ColorRgb8(255, 255, 255));
    img.compositeImage(padded, crop, dstX: 20, dstY: 20);
    out.add(img.encodeJpg(padded, quality: 92));
  }
  return out;
}

/// Lines worth a cheap second look, by what they hold rather than ML Kit's confidence (which
/// carried no signal in run 1): lines with digits first, then the smallest, at most [max].
List<Region> contentRegions(List<OcrLine> lines, {int max = 3, double width = 1e9, double height = 1e9, double margin = 0.5}) {
  final order = [for (var i = 0; i < lines.length; i++) i]
    ..sort((a, b) {
      final da = _digit.hasMatch(lines[a].text) ? 0 : 1, db = _digit.hasMatch(lines[b].text) ? 0 : 1;
      return da != db ? da - db : lines[a].height.compareTo(lines[b].height);
    });
  return [
    for (final i in order.where((i) => _digit.hasMatch(lines[i].text) && lines[i].height > 0).take(max))
      Region(math.max(0, lines[i].left - lines[i].height * margin), math.max(0, lines[i].top - lines[i].height * margin),
          math.min(width, lines[i].right + lines[i].height * margin), math.min(height, lines[i].bottom + lines[i].height * margin), [i])
        ..lineHeight = lines[i].height,
  ];
}

/// [second] lines that add something: dropped when their letters and digits already appear in
/// [first] (so a repeat costs the AI no tokens).
String appendNew(String first, Iterable<String> second) {
  String key(String s) => s.toLowerCase().replaceAll(RegExp(r'[^a-z0-9]'), '');
  final have = key(first);
  final extra = [
    for (final l in second)
      if (key(l).length >= 3 && !have.contains(key(l))) l.trim(),
  ];
  return extra.isEmpty ? first : '$first\n${extra.join('\n')}';
}
