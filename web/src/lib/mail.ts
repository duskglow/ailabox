import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useEffect } from 'react'
import { api, unwrap, type MailAction } from '../api/client'

export function useMailboxes() {
  return useQuery({
    queryKey: ['mailboxes'],
    queryFn: async () => unwrap(await api.GET('/api/v1/mailboxes')),
    // Until the first sync finishes there are no mailboxes; check back until there are.
    refetchInterval: (q) => (q.state.data && q.state.data.length === 0 ? 3000 : false),
  })
}

export function useConversations(mailboxId: string | null) {
  return useInfiniteQuery({
    queryKey: ['conversations', mailboxId],
    enabled: mailboxId !== null,
    initialPageParam: null as string | null,
    queryFn: async ({ pageParam }) =>
      unwrap(
        await api.GET('/api/v1/conversations', {
          params: { query: { mailbox_id: mailboxId, cursor: pageParam, limit: 50 } },
        }),
      ),
    getNextPageParam: (last) => last.next_cursor,
  })
}

export function useThread(threadId: string | null) {
  return useQuery({
    queryKey: ['thread', threadId],
    enabled: threadId !== null,
    queryFn: async () =>
      unwrap(await api.GET('/api/v1/threads/{thread_id}', { params: { path: { thread_id: threadId! } } })),
  })
}

export function useMessage(id: string, images: boolean) {
  return useQuery({
    queryKey: ['message', id, images],
    staleTime: 5 * 60_000,
    queryFn: async () =>
      unwrap(
        await api.GET('/api/v1/messages/{message_id}', {
          params: { path: { message_id: id }, query: { images } },
        }),
      ),
  })
}

export interface ActionRequest {
  action: MailAction
  threadIds?: string[]
  messageIds?: string[]
  mailboxId?: string
  /** Act on every message matching this search ("select all"). */
  query?: string
}

export function useMailAction() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (req: ActionRequest) =>
      unwrap(
        await api.POST('/api/v1/messages/actions', {
          body: {
            action: req.action,
            thread_ids: req.threadIds ?? [],
            message_ids: req.messageIds ?? [],
            mailbox_id: req.mailboxId ?? null,
            query: req.query ?? null,
          },
        }),
      ),
    onSettled: () => refreshMail(qc),
  })
}

export function refreshMail(qc: ReturnType<typeof useQueryClient>) {
  void qc.invalidateQueries({ queryKey: ['conversations'] })
  void qc.invalidateQueries({ queryKey: ['mailboxes'] })
  void qc.invalidateQueries({ queryKey: ['thread'] })
  void qc.invalidateQueries({ queryKey: ['views'] })
  void qc.invalidateQueries({ queryKey: ['search'] })
  void qc.invalidateQueries({ queryKey: ['today'] })
  void qc.invalidateQueries({ queryKey: ['days'] })
}

/** Refreshes mail queries when the server says mail changed. */
export function useMailEvents() {
  const qc = useQueryClient()
  useEffect(() => {
    const source = new EventSource('/api/v1/events')
    source.addEventListener('mail', () => refreshMail(qc))
    return () => source.close()
  }, [qc])
}

export function useSnooze() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (req: { threadIds: string[]; until: Date | null }) =>
      req.until
        ? unwrap(
            await api.POST('/api/v1/snooze', {
              body: { thread_ids: req.threadIds, until: req.until.toISOString() },
            }),
          )
        : unwrap(await api.POST('/api/v1/snooze/cancel', { body: { thread_ids: req.threadIds } })),
    onSettled: () => {
      refreshMail(qc)
      void qc.invalidateQueries({ queryKey: ['message'] })
    },
  })
}

export function usePreferences() {
  return useQuery({
    queryKey: ['preferences'],
    queryFn: async () => unwrap(await api.GET('/api/v1/preferences')),
    staleTime: 5 * 60_000,
  })
}

/** System mailboxes in display order; anything else is a label. */
export const ROLE_ORDER = ['inbox', 'snoozed', 'drafts', 'scheduled', 'sent', 'archive', 'junk', 'trash']
export const ROLE_NAMES: Record<string, string> = {
  inbox: 'Inbox',
  snoozed: 'Snoozed',
  drafts: 'Drafts',
  scheduled: 'Scheduled',
  sent: 'Sent',
  archive: 'Archive',
  junk: 'Spam',
  trash: 'Trash',
}
export const ROLE_ICONS: Record<string, string> = {
  inbox: '●',
  snoozed: '◷',
  drafts: '✎',
  scheduled: '⏲',
  sent: '↗',
  archive: '▣',
  junk: '⚠',
  trash: '✕',
}
