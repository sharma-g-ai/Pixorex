import { useId, useState } from 'react'
import { errorMessage } from '../../api/client'
import { useCountValues } from '../../api/inventory'
import { useEditScan, type RecordField } from '../../api/scans'
import { Alert } from '../../components/Alert'
import { Button } from '../../components/Button'
import { Card } from '../../components/Card'
import { SelectField } from '../../components/SelectField'
import { TextField } from '../../components/TextField'

interface ScanEditFormProps {
  scanId: string
  /** The revision on screen: the API refuses the edit when someone saved a newer one. */
  revisionNo: number
  /** Null for a scan without a type: nothing to suggest. */
  typeId: string | null
  fields: RecordField[]
  onCancel: () => void
  onSaved: () => void
}

/** Correct a submitted scan's values (contract 3.5). Only the fields changed are sent. */
export function ScanEditForm({
  scanId,
  revisionNo,
  typeId,
  fields,
  onCancel,
  onSaved,
}: ScanEditFormProps) {
  const edit = useEditScan(scanId)
  const [values, setValues] = useState<Record<string, string>>(() =>
    Object.fromEntries(fields.map((f) => [f.field_key, f.value ?? ''])),
  )
  const [idempotencyKey, setIdempotencyKey] = useState(() => crypto.randomUUID())
  const [error, setError] = useState<string | null>(null)

  const typed = (f: RecordField) => (values[f.field_key] ?? '').trim()
  const changed = fields.filter((f) => typed(f) !== (f.value ?? ''))
  const isMissingKey = (f: RecordField) => f.is_primary_key && typed(f) === ''
  const blocked = fields.some(isMissingKey)

  const change = (key: string, value: string) => {
    setValues((all) => ({ ...all, [key]: value }))
    // Other values are another request: the same key with a new body would be refused.
    setIdempotencyKey(crypto.randomUUID())
  }

  const save = async () => {
    setError(null)
    try {
      await edit.mutateAsync({
        body: {
          revision_no: revisionNo,
          fields: changed.map((f) => ({ field_key: f.field_key, value: typed(f) || null })),
        },
        idempotencyKey,
      })
      onSaved()
    } catch (err) {
      setError(errorMessage(err))
    }
  }

  return (
    <Card title="Edit values">
      <form
        aria-label="Edit values"
        className="flex flex-col gap-4"
        onSubmit={(e) => {
          e.preventDefault()
          if (!blocked && changed.length > 0 && !edit.isPending) void save()
        }}
      >
        <div className="grid gap-4 md:grid-cols-2">
          {fields.map((f) => (
            <FieldInput
              key={f.field_key}
              field={f}
              typeId={typeId}
              value={values[f.field_key] ?? ''}
              onChange={(value) => change(f.field_key, value)}
              error={
                isMissingKey(f)
                  ? 'Scans are counted by this field, so it needs a value.'
                  : undefined
              }
            />
          ))}
        </div>
        <p className="text-small text-ink-muted">
          The scan's history keeps the old values and shows who changed them.
        </p>
        {error && <Alert tone="danger">{error}</Alert>}
        <div className="flex justify-end gap-2.5">
          <Button type="button" variant="secondary" onClick={onCancel}>
            Cancel
          </Button>
          <Button type="submit" disabled={blocked || changed.length === 0 || edit.isPending}>
            {edit.isPending ? 'Saving…' : 'Save changes'}
          </Button>
        </div>
      </form>
    </Card>
  )
}

interface FieldInputProps {
  field: RecordField
  typeId: string | null
  value: string
  onChange: (value: string) => void
  error?: string
}

/** Numbers and dates stay text boxes: a label's "12/2026" would not fit a date picker. */
function FieldInput({ field, typeId, value, onChange, error }: FieldInputProps) {
  const label = field.is_required ? `${field.label} *` : field.label
  const yesNo = field.data_type === 'boolean'
  const choices = yesNo
    ? ['true', 'false']
    : field.data_type === 'dropdown'
      ? (field.options ?? [])
      : null
  if (field.is_primary_key) {
    return (
      <CountFieldInput
        label={label}
        typeId={typeId}
        value={value}
        onChange={onChange}
        error={error}
      />
    )
  }
  if (!choices) {
    return (
      <TextField
        label={label}
        value={value}
        maxLength={2000}
        error={error}
        onChange={(e) => onChange(e.target.value)}
      />
    )
  }
  // A value that is not one of the choices stays selectable, or opening the form would drop it.
  const all = ['', ...choices, ...(value && !choices.includes(value) ? [value] : [])]
  const text = (v: string) => (v === '' ? '—' : !yesNo ? v : v === 'true' ? 'Yes' : 'No')
  return (
    <SelectField
      label={label}
      value={value}
      error={error}
      options={all.map((v) => ({ value: v, label: text(v) }))}
      onChange={(e) => onChange(e.target.value)}
    />
  )
}

interface CountFieldInputProps {
  label: string
  typeId: string | null
  value: string
  onChange: (value: string) => void
  error?: string
}

/** The field Inventory counts by: offers the values already used, so one batch is not spelled
 * in two ways. A new value can still be typed. */
function CountFieldInput({ label, typeId, value, onChange, error }: CountFieldInputProps) {
  const listId = useId()
  const used = useCountValues(typeId, value)
  return (
    <>
      <TextField
        label={label}
        value={value}
        maxLength={2000}
        error={error}
        list={listId}
        autoComplete="off"
        onChange={(e) => onChange(e.target.value)}
      />
      <datalist id={listId}>
        {(used.data ?? []).map((v) => (
          <option key={v.value} value={v.value}>
            {v.count === 1 ? '1 scan' : `${v.count} scans`}
          </option>
        ))}
      </datalist>
    </>
  )
}
