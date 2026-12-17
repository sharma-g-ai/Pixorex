import { describe, expect, it } from 'vitest'
import type { RecordField } from '../../api/scans'
import { flagText, shownValue, verificationStatus } from './fieldText'

const field = (over: Partial<RecordField>): RecordField => ({
  field_key: 'k',
  label: 'Model number',
  ai_value: 'A',
  confidence: 0.42,
  flag_reasons: [],
  data_type: 'text',
  options: null,
  is_required: false,
  is_primary_key: false,
  value: null,
  verification_state: 'accepted',
  unreadable_reason: null,
  note: null,
  ...over,
})
describe('field texts', () => {
  it('explains flags in words', () => {
    expect(flagText(field({ flag_reasons: ['low_confidence'] }))).toBe('Low confidence · 42%')
    expect(flagText(field({ flag_reasons: ['format_failed'] }))).toBe(
      "Doesn't match the field type",
    )
    expect(flagText(field({ flag_reasons: ['critical_not_found'] }))).toBe(
      'Critical field · not found',
    )
    expect(flagText(field({}))).toBe('—')
  })

  it('names what was done with the field', () => {
    expect(verificationStatus(field({ verification_state: 'corrected' })).label).toBe('Corrected')
    expect(
      verificationStatus(
        field({ verification_state: 'unreadable', unreadable_reason: 'label_worn' }),
      ).label,
    ).toBe('Unreadable · label worn')
    expect(verificationStatus(field({ flag_reasons: ['no_confidence'] })).label).toBe(
      'Kept as read',
    )
    expect(verificationStatus(field({})).label).toBe('Looks right')
  })

  it('shows what the AI read until the scan is submitted, then the saved value', () => {
    const read = field({ verification_state: null, ai_value: 'A' })
    expect(shownValue(read)).toBe('A')
    expect(verificationStatus(read).label).toBe('Not checked yet')
    expect(shownValue(field({ verification_state: 'corrected', value: 'B' }))).toBe('B')
    expect(shownValue(field({ verification_state: 'unreadable', value: null }))).toBeNull()
  })
})
