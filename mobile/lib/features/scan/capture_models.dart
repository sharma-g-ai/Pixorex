/// What the technician picks before capturing: equipment types (contract 2.10) and the
/// published location tree (contract 2.9), and the scan being captured.
library;

import 'dart:typed_data';

/// One field of an equipment type (contract 2.10 with `include=fields`).
class TypeField {
  const TypeField({
    required this.fieldKey,
    required this.label,
    required this.dataType,
    required this.isRequired,
    this.description,
    this.options,
  });
  final String fieldKey;
  final String label;
  final String dataType;
  final bool isRequired;

  /// What the field is and where it usually appears on the label; may be absent.
  /// ("critical" was removed on 18 Nov 2026: the API may still send it, it is ignored.)
  final String? description;
  final List<String>? options;

  factory TypeField.fromJson(Map<String, dynamic> j) => TypeField(
        fieldKey: j['field_key'] as String,
        label: j['label'] as String,
        dataType: j['data_type'] as String,
        isRequired: j['is_required'] as bool,
        description: j['description'] as String?,
        options: (j['options'] as List?)?.map((e) => e.toString()).toList(),
      );
}

class EquipmentType {
  const EquipmentType({required this.typeId, required this.name, this.fields = const []});
  final String typeId;
  final String name;
  final List<TypeField> fields;

  factory EquipmentType.fromJson(Map<String, dynamic> j) => EquipmentType(
        typeId: j['type_id'] as String,
        name: j['name'] as String,
        fields: ((j['fields'] as List?) ?? const [])
            .map((e) => TypeField.fromJson(e as Map<String, dynamic>))
            .toList(),
      );
}

/// A node of the published location tree (`tree_snapshot`).
class LocationNode {
  const LocationNode({required this.nodeId, required this.levelId, required this.name, this.children = const []});
  final String nodeId;
  final String levelId;
  final String name;
  final List<LocationNode> children;

  factory LocationNode.fromJson(Map<String, dynamic> j) => LocationNode(
        nodeId: j['node_id'] as String,
        levelId: j['level_id'] as String,
        name: j['name'] as String,
        children: _nodes(j['children']),
      );
}

class LocationLevel {
  const LocationLevel({required this.levelId, required this.name, required this.order, required this.requirement});
  final String levelId;
  final String name;
  final int order;

  /// `required`, `optional` or `off` (an `off` level holds no nodes).
  final String requirement;

  bool get isOptional => requirement == 'optional';

  factory LocationLevel.fromJson(Map<String, dynamic> j) => LocationLevel(
        levelId: j['level_id'] as String,
        name: j['level_name'] as String,
        order: j['level_order'] as int,
        requirement: j['requirement'] as String,
      );
}

class LocationTree {
  const LocationTree({required this.levels, required this.roots});

  /// Levels in use, top first.
  final List<LocationLevel> levels;
  final List<LocationNode> roots;

  factory LocationTree.fromJson(Map<String, dynamic> j) {
    final snapshot = (j['tree_snapshot'] as Map<String, dynamic>?) ?? const {};
    return LocationTree(
      levels: (j['levels'] as List)
          .map((e) => LocationLevel.fromJson(e as Map<String, dynamic>))
          .where((l) => l.requirement != 'off')
          .toList()
        ..sort((a, b) => a.order.compareTo(b.order)),
      roots: _nodes(snapshot['nodes']),
    );
  }
}

/// A scan being captured, before it is sent. [clientCaptureId] is made with the first
/// photo and is the scan's identity for life (docs/mobile-api.md section 5).
class CaptureDraft {
  CaptureDraft({
    this.type,
    required this.clientCaptureId,
    required this.capturedAt,
    required Uint8List first,
    this.retakeOfScanId,
  }) : photos = [first];

  static const maxPhotos = 4;

  /// Picked from the label's text by the API after the photos (auto schema selection,
  /// contract 2.28); known from the start only for a retake, which keeps the old type.
  EquipmentType? type;

  /// What [type] came from: `matched` an existing type, `created` a new one (2.28).
  String? typeOutcome;

  /// The phone's OCR of each photo, in order; sent with upload-complete (2.23).
  List<String>? ocrTexts;
  String clientCaptureId;
  final DateTime capturedAt;

  /// Set when this scan replaces one that couldn't be read or was rejected (design 65).
  final String? retakeOfScanId;

  /// Prepared JPEGs, in order: photo 1 first.
  final List<Uint8List> photos;

  /// Set once the API has created the scan, so a retry can tell whether the
  /// details it was created with have changed since.
  String? sentScanId;
  String? sentLocationId;
  int? sentPhotoCount;

  bool get isFull => photos.length >= maxPhotos;
}

/// Contract 2.28: the type a label's text fits, or the one made for it.
class SchemaMatch {
  const SchemaMatch({required this.type, required this.outcome, this.confidence, this.detectedLabel});
  final EquipmentType type;

  /// `matched` or `created`.
  final String outcome;
  final double? confidence;
  final String? detectedLabel;

  bool get isNew => outcome == 'created';

  factory SchemaMatch.fromJson(Map<String, dynamic> j) => SchemaMatch(
        type: EquipmentType(typeId: j['equipment_type_id'] as String, name: j['equipment_type_name'] as String),
        outcome: j['outcome'] as String,
        confidence: (j['match_confidence'] as num?)?.toDouble(),
        detectedLabel: j['detected_label'] as String?,
      );
}

List<LocationNode> _nodes(Object? raw) =>
    ((raw as List?) ?? const []).map((e) => LocationNode.fromJson(e as Map<String, dynamic>)).toList();
