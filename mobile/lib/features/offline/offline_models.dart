/// Offline capture pilot (docs/offline-queue-pilot): the cached types, the sealed ML Kit text
/// the phone sends on the text track, and the two receipts it gets back.
/// Wire shapes: contracts/slice-oq-offline-capture.yaml.
library;

import 'dart:convert';
import 'dart:typed_data';

/// Sealed-text format the server accepts (SealedText.format_version).
const sealedFormatVersion = 1;

/// Reasons a technician can give for keeping a photo the pre-gate warned about, or for keeping
/// the whole scan as unreadable (KeptReason in the contract).
const keptReasons = ['label_damaged', 'cannot_get_closer', 'reflective_surface', 'other'];

// ---------------------------------------------------------------- cached types

/// One field of a type, as `GET /business-units/{buId}/offline-types` returns it.
class OfflineField {
  const OfflineField({
    required this.fieldKey,
    required this.label,
    required this.dataType,
    required this.isRequired,
    this.options,
    this.description,
    this.barcodeSources = const [],
  });
  final String fieldKey;
  final String label;
  final String dataType;
  final bool isRequired;
  final List<String>? options;
  final String? description;
  final List<Map<String, dynamic>> barcodeSources;

  factory OfflineField.fromJson(Map<String, dynamic> j) => OfflineField(
        fieldKey: j['field_key'] as String,
        label: j['label'] as String,
        dataType: j['data_type'] as String,
        isRequired: j['is_required'] as bool,
        options: (j['options'] as List?)?.map((e) => e.toString()).toList(),
        description: j['description'] as String?,
        barcodeSources: ((j['barcode_sources'] as List?) ?? const [])
            .whereType<Map<String, dynamic>>()
            .toList(),
      );

  Map<String, dynamic> toJson() => {
        'field_key': fieldKey,
        'label': label,
        'data_type': dataType,
        'is_required': isRequired,
        'options': options,
        'description': description,
        'barcode_sources': barcodeSources,
      };
}

/// A published type with the contract a scan started offline pins.
class OfflineType {
  const OfflineType({
    required this.typeId,
    required this.name,
    required this.contractId,
    this.fields = const [],
  });
  final String typeId;
  final String name;
  final String contractId;
  final List<OfflineField> fields;

  factory OfflineType.fromJson(Map<String, dynamic> j) => OfflineType(
        typeId: j['type_id'] as String,
        name: j['name'] as String,
        contractId: j['contract_id'] as String,
        fields: ((j['fields'] as List?) ?? const [])
            .map((e) => OfflineField.fromJson(e as Map<String, dynamic>))
            .toList(),
      );

  Map<String, dynamic> toJson() => {
        'type_id': typeId,
        'name': name,
        'contract_id': contractId,
        'fields': [for (final f in fields) f.toJson()],
      };
}

// ---------------------------------------------------------------- sealed text

/// A box normalised to the photo: [left, top, right, bottom], each 0..1.
typedef Box = List<double>;

class OcrLine {
  const OcrLine({required this.id, required this.text, this.box});
  final String id;
  final String text;
  final Box? box;

  Map<String, dynamic> toJson() => {'id': id, 'text': text, if (box != null) 'box': box};

  factory OcrLine.fromJson(Map<String, dynamic> j) =>
      OcrLine(id: j['id'] as String, text: j['text'] as String, box: _box(j['box']));
}

class OcrBlock {
  const OcrBlock({required this.id, required this.lines, this.box});
  final String id;
  final Box? box;
  final List<OcrLine> lines;

  Map<String, dynamic> toJson() => {
        'id': id,
        if (box != null) 'box': box,
        'lines': [for (final l in lines) l.toJson()],
      };

  factory OcrBlock.fromJson(Map<String, dynamic> j) => OcrBlock(
        id: j['id'] as String,
        box: _box(j['box']),
        lines: [for (final l in j['lines'] as List) OcrLine.fromJson(l as Map<String, dynamic>)],
      );
}

class OcrBarcode {
  const OcrBarcode({required this.id, required this.symbology, required this.raw, this.box});
  final String id;

  /// Lower-case ML Kit format name, e.g. `ean13`, `code128`, `datamatrix`.
  final String symbology;
  final String raw;
  final Box? box;

  Map<String, dynamic> toJson() =>
      {'id': id, 'symbology': symbology, 'raw': raw, if (box != null) 'box': box};

  factory OcrBarcode.fromJson(Map<String, dynamic> j) => OcrBarcode(
        id: j['id'] as String,
        symbology: j['symbology'] as String,
        raw: j['raw'] as String,
        box: _box(j['box']),
      );
}

/// The capture pre-gate's scores, and the reason the technician kept a photo it warned about.
class PreGate {
  const PreGate({this.scores = const {}, this.keptReason});
  final Map<String, double> scores;
  final String? keptReason;

  PreGate kept(String? reason) => PreGate(scores: scores, keptReason: reason);

  Map<String, dynamic> toJson() =>
      {'scores': scores, if (keptReason != null) 'kept_reason': keptReason};

  factory PreGate.fromJson(Map<String, dynamic> j) => PreGate(
        scores: {
          for (final e in ((j['scores'] as Map?) ?? const {}).entries)
            e.key as String: (e.value as num).toDouble(),
        },
        keptReason: j['kept_reason'] as String?,
      );
}

/// The ML Kit text of one photo slot, and the SHA-256 of the exact JPEG it was read from.
class PhotoText {
  const PhotoText({
    required this.photoNo,
    required this.jpegSha256,
    this.width,
    this.height,
    this.blocks = const [],
    this.barcodes = const [],
    this.preGate,
  });
  final int photoNo;
  final String jpegSha256;
  final int? width;
  final int? height;
  final List<OcrBlock> blocks;
  final List<OcrBarcode> barcodes;
  final PreGate? preGate;

  Iterable<OcrLine> get lines => blocks.expand((b) => b.lines);
  bool get isBlank => lines.isEmpty && barcodes.isEmpty;

  PhotoText copyWith({List<OcrBlock>? blocks, List<OcrBarcode>? barcodes, PreGate? preGate}) =>
      PhotoText(
        photoNo: photoNo,
        jpegSha256: jpegSha256,
        width: width,
        height: height,
        blocks: blocks ?? this.blocks,
        barcodes: barcodes ?? this.barcodes,
        preGate: preGate ?? this.preGate,
      );

  Map<String, dynamic> toJson() => {
        'photo_no': photoNo,
        'jpeg_sha256': jpegSha256,
        if (width != null) 'width': width,
        if (height != null) 'height': height,
        'blocks': [for (final b in blocks) b.toJson()],
        'barcodes': [for (final c in barcodes) c.toJson()],
        if (preGate != null) 'pre_gate': preGate!.toJson(),
      };

  factory PhotoText.fromJson(Map<String, dynamic> j) => PhotoText(
        photoNo: j['photo_no'] as int,
        jpegSha256: j['jpeg_sha256'] as String,
        width: j['width'] as int?,
        height: j['height'] as int?,
        blocks: [
          for (final b in (j['blocks'] as List?) ?? const [])
            OcrBlock.fromJson(b as Map<String, dynamic>),
        ],
        barcodes: [
          for (final c in (j['barcodes'] as List?) ?? const [])
            OcrBarcode.fromJson(c as Map<String, dynamic>),
        ],
        preGate: j['pre_gate'] == null
            ? null
            : PreGate.fromJson(j['pre_gate'] as Map<String, dynamic>),
      );
}

/// Everything the text track sends in one `POST /scans/{id}/ocr-extract`.
class SealedText {
  const SealedText({required this.contractId, required this.photos, this.unreadableReason});
  final String contractId;
  final List<PhotoText> photos;

  /// Set when the technician kept the scan as unreadable: no extraction job, the BU Admin
  /// sees the photos.
  final String? unreadableReason;

  Map<String, dynamic> toJson() => {
        'format_version': sealedFormatVersion,
        'contract_id': contractId,
        'photos': [for (final p in photos) p.toJson()],
        if (unreadableReason != null) 'unreadable': true,
        if (unreadableReason != null) 'unreadable_reason': unreadableReason,
      };

  /// The exact bytes that are sealed, stored and sent; a resend must send these same bytes.
  Uint8List encode() => Uint8List.fromList(utf8.encode(jsonEncode(toJson())));
}

// ---------------------------------------------------------------- receipts

class PhotoDigest {
  const PhotoDigest(this.photoNo, this.sha256);
  final int photoNo;
  final String sha256;

  factory PhotoDigest.fromJson(Map<String, dynamic> j) =>
      PhotoDigest(j['photo_no'] as int, j['sha256'] as String);
}

class TextReceipt {
  const TextReceipt({
    required this.scanId,
    required this.recordNo,
    required this.sealedSha256,
    required this.photos,
    this.attemptNo,
    this.unreadable = false,
  });
  final String scanId;
  final String recordNo;
  final String sealedSha256;
  final List<PhotoDigest> photos;
  final int? attemptNo;
  final bool unreadable;

  factory TextReceipt.fromJson(Map<String, dynamic> j) => TextReceipt(
        scanId: j['scan_id'] as String,
        recordNo: j['record_no'] as String,
        sealedSha256: j['sealed_sha256'] as String,
        photos: [for (final p in j['photos'] as List) PhotoDigest.fromJson(p as Map<String, dynamic>)],
        attemptNo: j['attempt_no'] as int?,
        unreadable: (j['unreadable'] as bool?) ?? false,
      );
}

class PhotoReceipt {
  const PhotoReceipt({required this.scanId, required this.photos});
  final String scanId;
  final List<PhotoDigest> photos;

  factory PhotoReceipt.fromJson(Map<String, dynamic> j) => PhotoReceipt(
        scanId: j['scan_id'] as String,
        photos: [for (final p in j['photos'] as List) PhotoDigest.fromJson(p as Map<String, dynamic>)],
      );
}

/// True when [receipt] names exactly the slots and digests in [mine].
bool digestsMatch(List<PhotoDigest> receipt, Map<int, String> mine) =>
    receipt.length == mine.length && receipt.every((d) => mine[d.photoNo] == d.sha256);

// ---------------------------------------------------------------- local state

/// Where a capture is on this phone.
enum CaptureStage {
  /// Being captured: photos can be added, retaken and the type changed.
  draft,

  /// Sealed and waiting to send. Undo and discard still work until the text receipt.
  sealed,

  /// The server has the text and is extracting; photos are still uploading.
  textReceived,

  /// The photo receipt matched: the photo files are freed.
  done,

  /// The server refused it (a 409, 403, 404 or 4xx): waiting for the technician.
  held,

  discarded,
}

CaptureStage stageFrom(String s) => CaptureStage.values.byName(s);

/// UTF-8 size of compact JSON, as the server measures it.
int jsonSize(Object? json) => utf8.encode(jsonEncode(json)).length;

Box? _box(Object? v) => v is List ? [for (final n in v) (n as num).toDouble()] : null;
