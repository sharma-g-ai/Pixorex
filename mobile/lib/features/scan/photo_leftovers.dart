import 'dart:io';
import 'dart:typed_data';

import 'package:camera/camera.dart' show XFile;
import 'package:path/path.dart' as p;
import 'package:path_provider/path_provider.dart';

const _imageTypes = {'.jpg', '.jpeg', '.png', '.heic', '.heif', '.webp'};

/// The camera plugin and the photo picker hand over each photo as a plain image file in the
/// app's cache (`CAP*.jpg`, the picker's `<uuid>/` copies and `scaled_` copies) and never delete
/// it. The app only needs the bytes; kept photos live encrypted in the vault, not in the cache.
/// So after each photo, and once at app start, every image file in the cache is deleted.
/// Only the cache is touched: a gallery original elsewhere on the phone never is.
class PhotoLeftovers {
  PhotoLeftovers({Future<Directory> Function()? cacheDir}) : _cacheDir = cacheDir ?? getTemporaryDirectory;
  final Future<Directory> Function() _cacheDir;

  /// The photo's bytes; the cache is cleared even when reading fails.
  Future<Uint8List> read(XFile photo) async {
    try {
      return await photo.readAsBytes();
    } finally {
      await clear();
    }
  }

  /// Deletes image files in the cache and the folders they leave empty. Never throws: a failed
  /// cleanup must not cost the technician a photo. Returns how many files were deleted.
  Future<int> clear() async {
    var removed = 0;
    try {
      final cache = await _cacheDir();
      if (!await cache.exists()) return 0;
      final emptied = <Directory>{};
      await for (final entry in cache.list(recursive: true, followLinks: false)) {
        if (entry is! File || !_imageTypes.contains(p.extension(entry.path).toLowerCase())) continue;
        try {
          await entry.delete();
          removed++;
          if (entry.parent.path != cache.path) emptied.add(entry.parent);
        } on FileSystemException {
          // Already gone or still held open: the next clear gets it.
        }
      }
      for (final dir in emptied) {
        try {
          if (await dir.list().isEmpty) await dir.delete();
        } on FileSystemException {
          // Leave it.
        }
      }
    } on Exception {
      // No cache folder available: nothing to clear.
    }
    return removed;
  }
}
