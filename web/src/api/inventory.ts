import { keepPreviousData, useQuery } from '@tanstack/react-query'
import { useEffect, useState } from 'react'
import { api, unwrap } from './client'
import type { components, operations } from './generated/s4'
import { usePagedList } from './paging'

export type Inventory = components['schemas']['Inventory']
export type InventoryRow = components['schemas']['InventoryRow']
export type CountedScan = components['schemas']['CountedScan']
export type InventoryQuery = Omit<
  NonNullable<operations['getInventory']['parameters']['query']>,
  'cursor' | 'limit'
>

const REFRESH_MS = 30_000
const PAGE = 50
const TYPING_MS = 300

/** Contract 3.29: how many submitted scans there are of each value of a type's count field. */
export function useInventory(buId: string, query: InventoryQuery) {
  return usePagedList(
    ['inventory', buId, query],
    async (cursor) =>
      unwrap(
        await api.GET('/business-units/{buId}/inventory', {
          params: { path: { buId }, query: { ...query, cursor, limit: PAGE } },
        }),
      ),
    { refetchMs: REFRESH_MS },
  )
}

/** Contract 3.30: the scans behind one count, under the same filters. */
export function useInventoryScans(buId: string, value: string, query: Omit<InventoryQuery, 'q'>) {
  return usePagedList(['inventory', buId, 'scans', value, query], async (cursor) =>
    unwrap(
      await api.GET('/business-units/{buId}/inventory/scans', {
        params: { path: { buId }, query: { ...query, value, cursor, limit: PAGE } },
      }),
    ),
  )
}

/** Contract 3.31: values already used in a type's count field that match what is typed. */
export function useCountValues(typeId: string | null, typed: string) {
  const [q, setQ] = useState(typed)
  useEffect(() => {
    const timer = setTimeout(() => setQ(typed), TYPING_MS)
    return () => clearTimeout(timer)
  }, [typed])
  const term = q.trim().slice(0, 200)
  return useQuery({
    queryKey: ['count-values', typeId, term],
    enabled: typeId !== null,
    placeholderData: keepPreviousData,
    queryFn: async () =>
      unwrap(
        await api.GET('/equipment-types/{typeId}/count-values', {
          params: { path: { typeId: typeId ?? '' }, query: { q: term, limit: 10 } },
        }),
      ).items,
  })
}
