import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { api, unwrap, type Mailbox } from '../api/client'
import { labelParts } from './labels'

export function useViews() {
  return useQuery({
    queryKey: ['views'],
    queryFn: async () => unwrap(await api.GET('/api/v1/views')),
  })
}

export function useRules() {
  return useQuery({
    queryKey: ['rules'],
    queryFn: async () => unwrap(await api.GET('/api/v1/rules')),
  })
}

export function useMatchCount(q: string) {
  return useQuery({
    queryKey: ['count', q],
    enabled: q.trim().length > 0,
    staleTime: 10_000,
    queryFn: async () =>
      unwrap(await api.GET('/api/v1/search/count', { params: { query: { q } } })),
  })
}

export function useSaveView() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (v: { name: string; query: string; sort: 'relevance' | 'date' }) =>
      unwrap(await api.POST('/api/v1/views', { body: v })),
    onSuccess: () => qc.invalidateQueries({ queryKey: ['views'] }),
  })
}

export function useUpdateView() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (v: { id: string; name?: string; query?: string; sort?: 'relevance' | 'date' }) =>
      unwrap(
        await api.PATCH('/api/v1/views/{view_id}', {
          params: { path: { view_id: v.id } },
          body: { name: v.name, query: v.query, sort: v.sort },
        }),
      ),
    onSuccess: () => qc.invalidateQueries({ queryKey: ['views'] }),
  })
}

export function useDeleteView() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (id: string) =>
      unwrap(await api.DELETE('/api/v1/views/{view_id}', { params: { path: { view_id: id } } })),
    onSuccess: () => qc.invalidateQueries({ queryKey: ['views'] }),
  })
}

/** A search that selects everything in a folder or label, for "select all". */
export function mailboxQuery(box: Mailbox, all: Mailbox[]): string {
  if (box.role) {
    const roles: Record<string, string> = { junk: 'spam' }
    return `in:${roles[box.role] ?? box.role}`
  }
  return `label:"${labelParts(box, all).join('/')}"`
}

export const ACTION_LABELS: Record<string, string> = {
  add_label: 'Add label',
  read: 'Mark read',
  star: 'Star',
  archive: 'Skip the inbox',
  spam: 'Move to Spam',
  trash: 'Move to Trash',
}
