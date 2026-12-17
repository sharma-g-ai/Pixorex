import type { RecordField } from '../../api/scans'
import type { BadgeStatus } from '../../components/Badge'

const unreadableLabels: Record<string, string> = {
  label_worn: 'label worn',
  not_on_nameplate: 'not on the nameplate',
  covered_or_unreachable: 'covered or unreachable',
  other: 'other',
}

/** The value to show: the current one, or what the AI read while the scan is not submitted. */
export function shownValue(
  field: Pick<RecordField, 'value' | 'ai_value' | 'verification_state'>,
): string | null {
  return field.verification_state === null ? field.ai_value : field.value
}

/** Why the AI value was flagged, in words (data model: ai_field_value.flag_reasons). */
export function flagText(field: Pick<RecordField, 'flag_reasons' | 'confidence'>): string {
  const texts = field.flag_reasons.map((reason) => {
    switch (reason) {
      case 'low_confidence':
        return field.confidence === null
          ? 'Low confidence'
          : `Low confidence · ${Math.round(field.confidence * 100)}%`
      case 'format_failed':
        // The value does not fit the field's type (a number, a date, ...). There is no
        // format check feature any more, so the old wording would mislead.
        return "Doesn't match the field type"
      case 'no_confidence':
        return 'No confidence score'
      case 'missing_required':
        return 'Missing · required'
      case 'critical_not_found':
        // Only on scans made before "critical" was removed (18 Nov 2026).
        return 'Critical field · not found'
      default:
        return reason
    }
  })
  return texts.join(' · ') || '—'
}

/** What was done with the field (data model: revision_field.verification_state). */
export function verificationStatus(
  field: Pick<RecordField, 'verification_state' | 'unreadable_reason' | 'flag_reasons'>,
): BadgeStatus {
  switch (field.verification_state) {
    case null:
      return { label: 'Not checked yet', tone: 'neutral' }
    case 'corrected':
      return { label: 'Corrected', tone: 'neutral' }
    case 'unreadable': {
      const reason = field.unreadable_reason ? unreadableLabels[field.unreadable_reason] : null
      return { label: reason ? `Unreadable · ${reason}` : 'Unreadable', tone: 'neutral' }
    }
    case 'left_empty':
      return { label: 'Left empty', tone: 'warning' }
    default:
      return field.flag_reasons.length > 0
        ? { label: 'Kept as read', tone: 'success' }
        : { label: 'Looks right', tone: 'success' }
  }
}
