import 'dart:io';

import 'package:camera/camera.dart' show XFile;
import 'package:flutter_test/flutter_test.dart';
import 'package:path/path.dart' as p;
import 'package:pixorex_mobile/features/scan/photo_leftovers.dart';

void main() {
  late Directory root;
  late Directory cache;
  late PhotoLeftovers leftovers;

  setUp(() async {
    root = await Directory.systemTemp.createTemp('px_leftovers_');
    cache = await Directory(p.join(root.path, 'cache')).create();
    leftovers = PhotoLeftovers(cacheDir: () async => cache);
  });

  tearDown(() => root.delete(recursive: true));

  File put(String relative, [List<int> bytes = const [0xff, 0xd8, 0xff, 1]]) =>
      File(p.join(cache.path, relative))
        ..createSync(recursive: true)
        ..writeAsBytesSync(bytes);

  test('GIVEN the in-app camera left its photo in the cache WHEN it is read THEN the bytes come back '
      'and no plain copy is left', () async {
    final shot = put('CAP123.jpg', [0xff, 0xd8, 0xff, 7]);

    final bytes = await leftovers.read(XFile(shot.path));

    expect(bytes, [0xff, 0xd8, 0xff, 7]);
    expect(shot.existsSync(), isFalse);
  });

  test('GIVEN the photo picker left an original and a scaled copy WHEN its photo is read THEN both '
      'copies and their folder are gone', () async {
    final original = put('3f2a9c1e-uuid/IMG_0001.jpg');
    final scaled = put('scaled_IMG_0001.jpg');
    final cameraApp = put('7b1d-uuid123.jpg');

    await leftovers.read(XFile(scaled.path));

    expect(original.existsSync(), isFalse);
    expect(scaled.existsSync(), isFalse);
    expect(cameraApp.existsSync(), isFalse);
    expect(original.parent.existsSync(), isFalse, reason: 'the emptied picker folder goes too');
  });

  test('GIVEN reading the photo fails WHEN read THEN the error is passed on and the cache is still '
      'cleared', () async {
    final earlier = put('CAP1.jpg');

    await expectLater(leftovers.read(XFile(p.join(cache.path, 'missing.jpg'))), throwsA(isA<Exception>()));

    expect(earlier.existsSync(), isFalse);
  });

  test('GIVEN a photo picked from outside the cache (a gallery original) WHEN read THEN the original '
      'is never touched', () async {
    final gallery = File(p.join(root.path, 'DCIM', 'IMG_0002.jpg'))
      ..createSync(recursive: true)
      ..writeAsBytesSync([1, 2, 3]);

    expect(await leftovers.read(XFile(gallery.path)), [1, 2, 3]);
    expect(gallery.existsSync(), isTrue);
  });

  test('GIVEN other files in the cache WHEN cleared THEN only image files are removed', () async {
    final db = put('data/state.db', [1]);
    final note = put('notes.txt', [1]);
    final heic = put('IMG.HEIC');
    final png = put('shot.png');

    final removed = await leftovers.clear();

    expect(removed, 2);
    expect(heic.existsSync(), isFalse);
    expect(png.existsSync(), isFalse);
    expect(db.existsSync(), isTrue);
    expect(note.existsSync(), isTrue);
    expect(db.parent.existsSync(), isTrue, reason: 'folders that still hold files stay');
  });

  test('GIVEN the cache folder cannot be found WHEN a photo is read THEN the photo still comes back',
      () async {
    final broken = PhotoLeftovers(cacheDir: () async => throw const FileSystemException('no cache'));
    final shot = put('CAP9.jpg', [9]);

    expect(await broken.read(XFile(shot.path)), [9]);
    expect(await broken.clear(), 0);
  });

  test('GIVEN no cache folder yet WHEN cleared at app start THEN nothing fails', () async {
    await cache.delete(recursive: true);

    expect(await leftovers.clear(), 0);
  });
}
