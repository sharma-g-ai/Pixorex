import { Link, useLocation } from 'react-router'
import { useInventoryScans, type CountedScan, type InventoryQuery } from '../../api/inventory'
import { Button } from '../../components/Button'
import { DataTable, type Column } from '../../components/DataTable'
import { Dialog } from '../../components/Dialog'
import { LoadMore } from '../../components/LoadMore'
import { formatScanId } from '../../lib/scanId'
import { dateTime } from '../../lib/time'

interface CountedScansDialogProps {
  buId: string
  value: string
  countedBy: string
  /** The search is not part of it: a count is always the whole group. */
  query: Omit<InventoryQuery, 'q'>
  onClose: () => void
}

/** The scans behind one count, newest first, beside the Inventory list (contract 3.30). */
export function CountedScansDialog(props: CountedScansDialogProps) {
  const { buId, value, countedBy, query, onClose } = props
  const scans = useInventoryScans(buId, value, query)
  const { pathname, search } = useLocation()
  const columns: Column<CountedScan>[] = [
    {
      header: 'Scan ID',
      width: 1.3,
      cell: (s) => (
        <Link
          to={`/scans/${s.scan_id}`}
          state={{ inventory: `${pathname}${search}` }}
          className="font-mono font-semibold text-ink hover:underline"
        >
          {formatScanId(s.record_no)}
        </Link>
      ),
    },
    { header: 'As written', cell: (s) => <span className="font-mono">{s.value}</span> },
    { header: 'Location', width: 1.4, cell: (s) => s.location_path },
    {
      header: 'Captured',
      width: 1.2,
      cell: (s) => (
        <>
          {s.captured_by_name}
          <span className="block font-mono text-meta">{dateTime(s.captured_at)}</span>
        </>
      ),
    },
  ]
  return (
    <Dialog
      look="side"
      title={`${countedBy}: ${value}`}
      onClose={onClose}
      footer={
        <Button variant="secondary" onClick={onClose}>
          Close
        </Button>
      }
    >
      {scans.isPending ? (
        'Loading scans…'
      ) : scans.isError ? (
        "We couldn't load these scans. Please try again."
      ) : (
        <div className="flex flex-col gap-4">
          <DataTable
            label="Scans counted"
            columns={columns}
            rows={scans.items}
            rowKey={(s) => s.scan_id}
            empty="No scans here under these filters any more."
          />
          <LoadMore {...scans} />
        </div>
      )}
    </Dialog>
  )
}
