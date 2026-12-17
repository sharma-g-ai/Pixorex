import type { RecordField } from '../../api/scans'
import { Badge } from '../../components/Badge'
import { DataTable, type Column } from '../../components/DataTable'
import { flagText, shownValue, verificationStatus } from './fieldText'

const columns: Column<RecordField>[] = [
  { header: 'Field', width: 1, cell: (f) => <span className="font-semibold">{f.label}</span> },
  {
    // One column for the current value. A corrected value shows what the AI read under it,
    // struck through; the State column says "Corrected".
    header: 'Extracted text',
    width: 2,
    cell: (f) => {
      const corrected = f.verification_state === 'corrected'
      const asRead = f.verification_state === 'accepted' || f.verification_state === null
      const low = f.flag_reasons.includes('low_confidence')
      return (
        <div className="flex flex-col gap-0.5">
          <span className="font-mono font-semibold">{shownValue(f) ?? '—'}</span>
          {corrected && f.ai_value !== null && (
            <span className="text-meta text-ink-subtle">
              AI read <span className="font-mono line-through">{f.ai_value}</span>
            </span>
          )}
          {/* The AI's score belongs to the AI's value, so it is shown only when kept. */}
          {asRead && f.ai_value !== null && f.confidence !== null && (
            <span className={`text-meta ${low ? 'font-semibold text-warning' : 'text-ink-subtle'}`}>
              {Math.round(f.confidence * 100)}% confidence
            </span>
          )}
        </div>
      )
    },
  },
  {
    header: 'Why it was flagged',
    width: 1.3,
    cell: (f) => <span className="text-small text-ink-muted">{flagText(f)}</span>,
  },
  {
    header: 'State',
    width: 1.6,
    cell: (f) => {
      const status = verificationStatus(f)
      return <Badge tone={status.tone}>{status.label}</Badge>
    },
  },
]

/** A scan's values: what they are, what the AI read, and why a field was flagged. */
export function ScanFieldsTable({ fields }: { fields: RecordField[] }) {
  return (
    <DataTable
      label="Extracted fields"
      columns={columns}
      rows={fields}
      rowKey={(f) => f.field_key}
      empty="No values: the photos have not been read."
    />
  )
}
