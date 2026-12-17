import 'dart:io';
import 'dart:typed_data';

import 'package:google_mlkit_text_recognition/google_mlkit_text_recognition.dart';

/// Reads the text on a label photo on the phone (ML Kit, standup 26 Nov 2026). The text of
/// every photo picks the scan's equipment type (contract 2.28) and is what the AI extracts
/// the fields from (2.23), so only text, not photos, goes to the AI.
abstract class LabelReader {
  /// The text on one prepared JPEG, lines in reading order; empty when nothing is read.
  Future<String> read(Uint8List jpeg);

  void dispose();
}

class LabelReadException implements Exception {
  const LabelReadException(this.message);
  final String message;
}

/// On-device ML Kit text recognition (Latin script). Nothing leaves the phone here.
///
/// Each read still pauses the UI for 50-200 ms once (async check on the RMX3710, 4 Dec 2026):
/// the plugin builds its answer on Android's main thread, which since Flutter 3.29 also runs
/// Dart. Reading from a background isolate or from raw NV21 pixels did not change that, and NV21
/// changed the text read; only a change inside the plugin would.
class MlKitLabelReader implements LabelReader {
  final _recognizer = TextRecognizer();

  @override
  Future<String> read(Uint8List jpeg) async {
    // ML Kit reads files; the photo is in memory, so it goes to a temp file and back out.
    final dir = await Directory.systemTemp.createTemp('pixorex_ocr');
    try {
      final file = File('${dir.path}/label.jpg');
      await file.writeAsBytes(jpeg, flush: true);
      final result = await _recognizer.processImage(InputImage.fromFilePath(file.path));
      return result.text.trim();
    } on Exception {
      throw const LabelReadException("The label couldn't be read on this phone. Try again.");
    } finally {
      await dir.delete(recursive: true);
    }
  }

  @override
  void dispose() => _recognizer.close();
}
