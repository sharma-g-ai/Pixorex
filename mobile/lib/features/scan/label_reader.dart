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
