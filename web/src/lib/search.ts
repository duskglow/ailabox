import { useInfiniteQuery, useQuery } from '@tanstack/react-query'
import { api, unwrap } from '../api/client'

export type SearchSort = 'relevance' | 'date'

export function useSearch(q: string | null, sort: SearchSort) {
  return useInfiniteQuery({
    queryKey: ['search', q, sort],
    enabled: q !== null,
    initialPageParam: null as string | null,
    queryFn: async ({ pageParam }) =>
      unwrap(
        await api.GET('/api/v1/search', {
          params: { query: { q: q ?? '', sort, cursor: pageParam, limit: 30 } },
        }),
      ),
    getNextPageParam: (last) => last.next_cursor,
  })
}

export function useSearchStatus() {
  return useQuery({
    queryKey: ['search-status'],
    queryFn: async () => unwrap(await api.GET('/api/v1/search/status')),
    // While the first index is being built, show progress.
    refetchInterval: (query) => {
      const d = query.state.data
      if (!d) return false
      const done = d.text_indexed >= d.total && (!d.embedding_model || d.embedded >= d.total)
      return done ? false : 5000
    },
  })
}

/** Split a snippet into plain and highlighted parts (\u0002 … \u0003 mark matches). */
export function snippetParts(snippet: string): { text: string; hit: boolean }[] {
  const parts: { text: string; hit: boolean }[] = []
  for (const piece of snippet.split('\u0002')) {
    const [hit, rest] = piece.includes('\u0003') ? piece.split('\u0003', 2) : [null, piece]
    if (hit !== null && hit !== '') parts.push({ text: hit, hit: true })
    if (rest) parts.push({ text: rest, hit: false })
  }
  return parts
}

export const SEARCH_HELP: [string, string][] = [
  ['from:ann', 'from a person or address'],
  ['to:me@example.com', 'to, cc or bcc'],
  ['subject:invoice', 'words in the subject'],
  ['"exact phrase"', 'words in this order'],
  ['has:attachment', 'with files attached'],
  ['has:list', 'mailing lists and newsletters'],
  ['filename:pdf', 'attachment names'],
  ['is:unread · is:starred', 'flags'],
  ['is:awaiting', 'you wrote last, no reply in 2 days'],
  ['tag:needs-reply', 'tagged by the language model'],
  ['has:suggestion', 'label suggestions waiting for you'],
  ['label:receipts · in:sent', 'labels and folders'],
  ['after:2026-01-01 · newer_than:2w', 'dates'],
  ['larger:5M', 'size'],
  ['-word · a OR b · ( … )', 'not, or, grouping'],
]
