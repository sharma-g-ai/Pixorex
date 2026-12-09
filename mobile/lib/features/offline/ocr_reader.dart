/// On-device reading of a photo: ML Kit text and barcodes, a simple pre-gate, and the sidecar the
/// text track sends (PhotoText). The JPEG is decrypted into memory, decoded to RGBA pixels and
/// handed to ML Kit with InputImage.fromBitmap, so no plain file is ever written.
library;

import 'dart:isolate';
import 'dart:math' as math;
import 'dart:typed_data';

import 'package:google_mlkit_barcode_scanning/google_mlkit_barcode_scanning.dart' as mlb;
import 'package:google_mlkit_text_recognition/google_mlkit_text_recognition.dart' as mlt;
import 'package:image/image.dart' as img;

import 'offline_models.dart';

/// Server sidecar limits (PIXOREX_OCR_SIDECAR_*). The phone trims to them before sealing so a
/// valid capture is never refused for size.
class SidecarLimits {
  const SidecarLimits({
    this.maxPhotoBytes = 64 * 1024,
    this.maxScanBytes = 128 * 1024,
    this.maxLines = 400,
    this.maxBarcodes = 32,
    this.maxEntryChars = 1024,
  });
  final int maxPhotoBytes;
  final int maxScanBytes;
  final int maxLines;
  final int maxBarcodes;
  final int maxEntryChars;
}

/// A rectangle in pixels of the photo.
typedef PixelRect = ({double left, double top, double right, double bottom});

class RawLine {
  const RawLine(this.text, [this.rect]);
  final String text;
  final PixelRect? rect;
}

class RawBlock {
  const RawBlock(this.lines, [this.rect]);
  final List<RawLine> lines;
  final PixelRect? rect;
}

class RawBarcode {
  const RawBarcode(this.symbology, this.raw, [this.rect]);
  final String symbology;
  final String raw;
  final PixelRect? rect;
}

/// What a reader found on one photo, before IDs and normalisation.
class RawOcr {
  const RawOcr({
    required this.width,
    required this.height,
    this.blocks = const [],
    this.barcodes = const [],
    this.scores = const {},
  });
  final int width;
  final int height;
  final List<RawBlock> blocks;
  final List<RawBarcode> barcodes;

  /// Pre-gate scores measured on the pixels (sharpness, glare).
  final Map<String, double> scores;
}

abstract class TextReader {
  Future<RawOcr> read(Uint8List jpeg);
  Future<void> close();
}

// ---------------------------------------------------------------- sidecar

/// The sidecar for one slot: stable IDs (`p<n>b<i>`, `p<n>b<i>l<j>`, `p<n>c<k>`, unique in the
/// scan), boxes normalised to 0..1, and the server limits applied.
PhotoText buildPhotoText(
  int photoNo,
  String jpegSha256,
  RawOcr raw, {
  SidecarLimits limits = const SidecarLimits(),
  String? keptReason,
}) {
  String clip(String s) => s.length <= limits.maxEntryChars ? s : s.substring(0, limits.maxEntryChars);
  Box? norm(PixelRect? r) {
    if (r == null || raw.width <= 0 || raw.height <= 0) return null;
    double f(double v, int size) => (math.min(math.max(v / size, 0.0), 1.0) * 10000).round() / 10000;
    return [f(r.left, raw.width), f(r.top, raw.height), f(r.right, raw.width), f(r.bottom, raw.height)];
  }

  var budget = limits.maxLines;
  final blocks = <OcrBlock>[];
  for (final (i, b) in raw.blocks.indexed) {
    final lines = <OcrLine>[];
    for (final (j, l) in b.lines.indexed) {
      if (budget == 0) break;
      final text = clip(l.text.trim());
      if (text.isEmpty) continue;
      lines.add(OcrLine(id: 'p${photoNo}b${i}l$j', text: text, box: norm(l.rect)));
      budget--;
    }
    if (lines.isNotEmpty) blocks.add(OcrBlock(id: 'p${photoNo}b$i', box: norm(b.rect), lines: lines));
  }
  final barcodes = <OcrBarcode>[
    for (final (k, c) in raw.barcodes.take(limits.maxBarcodes).indexed)
      OcrBarcode(id: 'p${photoNo}c$k', symbology: c.symbology, raw: clip(c.raw), box: norm(c.rect)),
  ];
  var photo = PhotoText(
    photoNo: photoNo,
    jpegSha256: jpegSha256,
    width: raw.width > 0 ? raw.width : null,
    height: raw.height > 0 ? raw.height : null,
    blocks: blocks,
    barcodes: barcodes,
    preGate: PreGate(
      scores: {
        ...raw.scores,
        'lines': blocks.fold(0, (n, b) => n + b.lines.length).toDouble(),
        ...textGeometry(raw),
      },
      keptReason: keptReason,
    ),
  );
  while (jsonSize(photo.toJson()) > limits.maxPhotoBytes) {
    final smaller = dropLastLine(photo);
    if (smaller == null) break;
    photo = smaller;
  }
  return photo;
}

/// The photo with its last line removed (and an emptied block dropped); null when no line is left.
PhotoText? dropLastLine(PhotoText photo) {
  if (photo.blocks.isEmpty) return null;
  final blocks = [...photo.blocks];
  final last = blocks.removeLast();
  if (last.lines.length > 1) {
    blocks.add(OcrBlock(id: last.id, box: last.box, lines: last.lines.sublist(0, last.lines.length - 1)));
  }
  return photo.copyWith(blocks: blocks);
}

// ---------------------------------------------------------------- pre-gate

/// The proposal's text-size and cut-off-edge pre-gates, measured on ML Kit's line boxes:
/// `text_px` is the median line height in pixels of the prepared photo, and `cut_lines` the
/// number of lines whose box touches the photo's edge (within 0.5% of its size).
Map<String, double> textGeometry(RawOcr raw) {
  final rects = [
    for (final b in raw.blocks)
      for (final l in b.lines)
        if (l.rect != null && l.text.trim().isNotEmpty) l.rect!,
  ];
  if (rects.isEmpty || raw.width <= 0 || raw.height <= 0) return const {};
  final heights = [for (final r in rects) r.bottom - r.top]..sort();
  final mid = heights.length ~/ 2;
  final median = heights.length.isOdd ? heights[mid] : (heights[mid - 1] + heights[mid]) / 2;
  final mx = raw.width * 0.005, my = raw.height * 0.005;
  final cut = rects
      .where((r) => r.left <= mx || r.top <= my || r.right >= raw.width - mx || r.bottom >= raw.height - my)
      .length;
  return {'text_px': (median * 10).round() / 10, 'cut_lines': cut.toDouble()};
}

/// Warnings the capture screen shows; the technician can retake or keep with a reason.
enum PreGateWarning { blurry, glare, noText, smallText, cutOff }

class PreGateRules {
  const PreGateRules({this.minSharpness = 60, this.maxGlare = 0.08, this.minTextPx = 10, this.maxCutLines = 0});

  /// Variance of the Laplacian on a 512-px grey copy; below this the label is likely blurred.
  final double minSharpness;

  /// Share of near-white pixels; above this a reflection may hide text.
  final double maxGlare;

  /// Median line height in pixels; below this the text is too small to read reliably. Set
  /// from the device run on 8 Dec 2026: every synthetic label (11 px and up) read at 96%.
  final double minTextPx;

  /// Lines touching the photo's edge; more than this means the label is cut off.
  final double maxCutLines;

  List<PreGateWarning> warnings(PhotoText photo) {
    final s = photo.preGate?.scores ?? const {};
    return [
      if ((s['sharpness'] ?? double.infinity) < minSharpness) PreGateWarning.blurry,
      if ((s['glare'] ?? 0) > maxGlare) PreGateWarning.glare,
      if (photo.isBlank) PreGateWarning.noText,
      if ((s['text_px'] ?? double.infinity) < minTextPx) PreGateWarning.smallText,
      if ((s['cut_lines'] ?? 0) > maxCutLines) PreGateWarning.cutOff,
    ];
  }
}

/// Sharpness (variance of the Laplacian) and glare (share of pixels with luma >= 250), measured
/// on a grey copy at most 512 px on its long side. A pilot heuristic, tuned on the gate set.
Map<String, double> measurePreGate(img.Image image) {
  final scale = 512 / math.max(image.width, image.height);
  final small = scale < 1
      ? img.copyResize(image, width: (image.width * scale).round(), height: (image.height * scale).round())
      : image;
  final grey = img.grayscale(small);
  final w = grey.width, h = grey.height;
  if (w < 3 || h < 3) return {'sharpness': 0, 'glare': 0};
  final luma = List<double>.generate(w * h, (i) => grey.getPixel(i % w, i ~/ w).r.toDouble());
  var bright = 0;
  for (final v in luma) {
    if (v >= 250) bright++;
  }
  var sum = 0.0, sumSq = 0.0, n = 0;
  for (var y = 1; y < h - 1; y++) {
    for (var x = 1; x < w - 1; x++) {
      final i = y * w + x;
      final lap = luma[i - 1] + luma[i + 1] + luma[i - w] + luma[i + w] - 4 * luma[i];
      sum += lap;
      sumSq += lap * lap;
      n++;
    }
  }
  final mean = sum / n;
  return {
    'sharpness': ((sumSq / n - mean * mean) * 100).round() / 100,
    'glare': (bright / luma.length * 10000).round() / 10000,
  };
}

// ---------------------------------------------------------------- ML Kit

/// ML Kit format name as the server's GS1 parser expects it (lower case; `qr`, `datamatrix`).
String symbologyName(mlb.BarcodeFormat f) => switch (f) {
      mlb.BarcodeFormat.qrCode => 'qr',
      mlb.BarcodeFormat.dataMatrix => 'datamatrix',
      _ => f.name.toLowerCase(),
    };

class _Pixels {
  const _Pixels(this.rgba, this.width, this.height, this.scores);
  final Uint8List rgba;
  final int width;
  final int height;
  final Map<String, double> scores;
}

_Pixels _decode(Uint8List jpeg) {
  final decoded = img.decodeJpg(jpeg);
  if (decoded == null) throw const FormatException('not a JPEG');
  final upright = img.bakeOrientation(decoded);
  final rgba = upright.convert(numChannels: 4).getBytes(order: img.ChannelOrder.rgba);
  return _Pixels(rgba, upright.width, upright.height, measurePreGate(upright));
}

/// The production reader (Android first: fromBitmap reads raw RGBA there).
class MlKitTextReader implements TextReader {
  MlKitTextReader()
      : _text = mlt.TextRecognizer(script: mlt.TextRecognitionScript.latin),
        _barcodes = mlb.BarcodeScanner(formats: [mlb.BarcodeFormat.all]);
  final mlt.TextRecognizer _text;
  final mlb.BarcodeScanner _barcodes;

  @override
  Future<RawOcr> read(Uint8List jpeg) async {
    final px = await Isolate.run(() => _decode(jpeg));
    final input = mlt.InputImage.fromBitmap(bitmap: px.rgba, width: px.width, height: px.height);
    final text = await _text.processImage(input);
    final codes = await _barcodes.processImage(input);
    PixelRect r(dynamic rect) =>
        (left: rect.left as double, top: rect.top as double, right: rect.right as double, bottom: rect.bottom as double);
    return RawOcr(
      width: px.width,
      height: px.height,
      scores: px.scores,
      blocks: [
        for (final b in text.blocks)
          RawBlock([for (final l in b.lines) RawLine(l.text, r(l.boundingBox))], r(b.boundingBox)),
      ],
      barcodes: [
        for (final c in codes)
          if (c.rawValue != null) RawBarcode(symbologyName(c.format), c.rawValue!, r(c.boundingBox)),
      ],
    );
  }

  @override
  Future<void> close() async {
    await _text.close();
    await _barcodes.close();
  }
}
