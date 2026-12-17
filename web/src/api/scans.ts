import { useQuery } from '@tanstack/react-query'
import { api, unwrap } from './client'
import type { components, operations } from './generated/s4'
import { usePagedList } from './paging'
import { useRefreshingMutation } from './useRefreshingMutation'

export type ScanRow = components['schemas']['ScanRow']
export type ReviewStatus = components['schemas']['ReviewStatus']
export type ScanRecord = components['schemas']['ScanRecord']
export type RecordField = components['schemas']['RecordField']
export type EditInput = components['schemas']['EditInput']
export type HistoryEvent = components['schemas']['HistoryEvent']
export type ScanQuery = Omit<
  NonNullable<operations['listScans']['parameters']['query']>,
  'cursor' | 'limit'
>

/** How often an open list asks again: new scans join it while it is on screen. */
const REFRESH_MS = 30_000
const PAGE = 50

/** Contract 3.18: scans the admin may see (EA: all units, BU Admin: the units they run). */
export function useScans(query: ScanQuery) {
  return usePagedList(
    ['scans', query],
    async (cursor) =>
      unwrap(await api.GET('/scans', { params: { query: { ...query, cursor, limit: PAGE } } })),
    { refetchMs: REFRESH_MS },
  )
}

/** Contract 3.4: one scan with its photos and current values. */
export function useScanRecord(scanId: string) {
  return useQuery({
    queryKey: ['scan-record', scanId],
    queryFn: async () =>
      unwrap(await api.GET('/scans/{scanId}/record', { params: { path: { scanId } } })),
  })
}

/** Contract 3.28: what happened to a scan, oldest first. */
export function useScanHistory(scanId: string) {
  return useQuery({
    queryKey: ['scan-record', scanId, 'history'],
    queryFn: async () =>
      unwrap(await api.GET('/scans/{scanId}/history', { params: { path: { scanId } } })),
  })
}

/** Contract 3.5: an admin corrects a submitted scan. Every edit is a new revision. */
export function useEditScan(scanId: string) {
  return useRefreshingMutation(
    async ({ body, idempotencyKey }: { body: EditInput; idempotencyKey: string }) =>
      unwrap(
        await api.POST('/scans/{scanId}/edits', {
          params: { path: { scanId }, header: { 'Idempotency-Key': idempotencyKey } },
          body,
        }),
      ),
    [['scans'], ['scan-record', scanId], ['inventory'], ['count-values'], ['audit-log']],
  )
}
