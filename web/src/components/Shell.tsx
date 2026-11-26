import { useMutation, useQueryClient, type InfiniteData } from '@tanstack/react-query'
import { Suspense, lazy, useCallback, useEffect, useMemo, useState } from 'react'
import {
  api,
  unwrap,
  type Conversation,
  type Mailbox,
  type MessageDetail,
  type MessageSummary,
  type User,
} from '../api/client'
import { UNDO_SECONDS, type ComposeInit } from '../lib/compose'
import {
  ROLE_ICONS,
  ROLE_NAMES,
  ROLE_ORDER,
  refreshMail,
  useConversations,
  useMailAction,
  useMailEvents,
  useMailboxes,
  type ActionRequest,
} from '../lib/mail'
import { CommandBar, type Command } from './CommandBar'
import type { SentInfo } from './Composer'
import { ConversationList } from './ConversationList'
import { Logo } from './Logo'
import { SecuritySettings } from './SecuritySettings'
import { ThreadView } from './ThreadView'

// The editor is large; load it the first time someone writes.
const Composer = lazy(() => import('./Composer').then((m) => ({ default: m.Composer })))

/** Actions that take a conversation out of the current view. */
const REMOVES = new Set(['archive', 'trash', 'spam', 'move', 'inbox', 'not_spam'])

type Page = { items: Conversation[]; next_cursor: string | null }
type Toast = { text: string; undo?: string }

function isTyping(e: KeyboardEvent): boolean {
  const t = e.target as HTMLElement | null
  return !!t && (t.isContentEditable || ['INPUT', 'TEXTAREA', 'SELECT'].includes(t.tagName))
}

export function Shell({ user }: { user: User }) {
  const qc = useQueryClient()
  const mailboxes = useMailboxes()
  const [chosenMailbox, setMailboxId] = useState<string | null>(null)
  const [selected, setSelected] = useState(0)
  const [openThread, setOpenThread] = useState<string | null>(null)
  const [paletteOpen, setPaletteOpen] = useState(false)
  const [settingsOpen, setSettingsOpen] = useState(false)
  const [composer, setComposer] = useState<{ init: ComposeInit; key: number } | null>(null)
  const [toast, setToast] = useState<Toast | null>(null)
  const action = useMailAction()

  const compose = useCallback((init: ComposeInit) => setComposer({ init, key: Date.now() }), [])

  // Toasts disappear on their own; an undo toast lasts as long as the undo window.
  useEffect(() => {
    if (!toast) return
    const t = setTimeout(() => setToast(null), toast.undo ? UNDO_SECONDS * 1000 : 4000)
    return () => clearTimeout(t)
  }, [toast])

  const undoSend = async (submissionId: string) => {
    setToast({ text: 'Cancelling…' })
    const r = await api.POST('/api/v1/send/{submission_id}/cancel', {
      params: { path: { submission_id: submissionId } },
    })
    if (r.data) {
      setToast({ text: 'Sending cancelled. Your message is back in drafts.' })
      compose({ kind: 'draft', draftId: r.data.draft_id })
    } else {
      setToast({ text: 'Too late: the message was already sent.' })
    }
    refreshMail(qc)
  }
  useMailEvents()

  const boxes = useMemo(() => mailboxes.data ?? [], [mailboxes.data])
  const system = useMemo(
    () =>
      ROLE_ORDER.map((r) => boxes.find((b) => b.role === r)).filter((b): b is Mailbox => !!b),
    [boxes],
  )
  const labels = useMemo(() => boxes.filter((b) => !b.role || !ROLE_ORDER.includes(b.role)), [boxes])

  // Start in the inbox once mailboxes are known.
  const mailboxId = chosenMailbox ?? system[0]?.id ?? null

  const conversations = useConversations(mailboxId)
  const items = useMemo(
    () => conversations.data?.pages.flatMap((p) => p.items) ?? [],
    [conversations.data],
  )
  const current = boxes.find((b) => b.id === mailboxId)
  const currentName = current ? (current.role ? ROLE_NAMES[current.role] ?? current.name : current.name) : ''

  const logout = useMutation({
    mutationFn: async () => unwrap(await api.POST('/api/v1/auth/logout')),
    onSettled: () => qc.setQueryData(['me'], null),
  })

  const run = useCallback(
    (req: ActionRequest) => {
      if (REMOVES.has(req.action) && req.threadIds) {
        // Take it off the list now; the server confirms in the background.
        const remove = new Set(req.threadIds)
        qc.setQueryData<InfiniteData<Page>>(['conversations', mailboxId], (data) =>
          data && {
            ...data,
            pages: data.pages.map((p) => ({ ...p, items: p.items.filter((c) => !remove.has(c.thread_id)) })),
          },
        )
        if (openThread && remove.has(openThread)) setOpenThread(null)
      }
      action.mutate(req)
    },
    [action, qc, mailboxId, openThread],
  )

  const open = useCallback(
    (index: number) => {
      const c = items[index]
      if (!c) return
      setSelected(index)
      if (current?.role === 'drafts') {
        compose({ kind: 'draft', draftId: c.message_id })
        return
      }
      setOpenThread(c.thread_id)
      if (c.unread) action.mutate({ action: 'read', threadIds: [c.thread_id] })
    },
    [items, action, current?.role, compose],
  )

  /** Reply to or forward the newest message of the open conversation. */
  const composeFromThread = useCallback(
    async (kind: 'reply' | 'replyAll' | 'forward') => {
      if (!openThread) return
      const thread = qc.getQueryData<MessageSummary[]>(['thread', openThread])
      const latest = thread?.[thread.length - 1]
      if (!latest) return
      const detail =
        qc.getQueryData<MessageDetail>(['message', latest.id, false]) ??
        qc.getQueryData<MessageDetail>(['message', latest.id, true]) ??
        unwrap(
          await api.GET('/api/v1/messages/{message_id}', { params: { path: { message_id: latest.id } } }),
        )
      compose({ kind, original: latest, detail })
    },
    [openThread, qc, compose],
  )

  const selectMailbox = (id: string) => {
    setMailboxId(id)
    setSelected(0)
    setOpenThread(null)
  }

  const target = openThread ?? items[selected]?.thread_id ?? null
  const targetConv = items.find((c) => c.thread_id === target)

  useEffect(() => {
    function onKey(e: KeyboardEvent) {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k') {
        e.preventDefault()
        setPaletteOpen((v) => !v)
        return
      }
      if (paletteOpen || settingsOpen || isTyping(e) || e.ctrlKey || e.metaKey || e.altKey) return
      if (composer && (e.target as HTMLElement | null)?.closest('.composer')) return
      const t = target ? [target] : []
      switch (e.key) {
        case 'j':
        case 'ArrowDown':
          setSelected((i) => Math.min(i + 1, Math.max(items.length - 1, 0)))
          break
        case 'k':
        case 'ArrowUp':
          setSelected((i) => Math.max(i - 1, 0))
          break
        case 'Enter':
        case 'o':
          open(selected)
          break
        case 'Escape':
        case 'u':
          setOpenThread(null)
          break
        case 'e':
          if (t.length) run({ action: 'archive', threadIds: t })
          break
        case '#':
        case 'Delete':
          if (t.length) run({ action: 'trash', threadIds: t })
          break
        case '!':
          if (t.length) run({ action: 'spam', threadIds: t })
          break
        case 's':
          if (t.length) run({ action: targetConv?.flagged ? 'unflag' : 'flag', threadIds: t })
          break
        case 'U':
          if (t.length) run({ action: 'unread', threadIds: t })
          break
        case 'I':
          if (t.length) run({ action: 'read', threadIds: t })
          break
        case '/':
          setPaletteOpen(true)
          break
        case 'c':
          compose({ kind: 'new' })
          break
        case 'r':
          void composeFromThread('reply')
          break
        case 'a':
          void composeFromThread('replyAll')
          break
        case 'f':
          void composeFromThread('forward')
          break
        default:
          return
      }
      e.preventDefault()
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [items.length, open, paletteOpen, run, selected, settingsOpen, target, targetConv, compose, composeFromThread, composer])

  const commands: Command[] = [
    { id: 'compose', label: 'New message', group: 'Mail', run: () => compose({ kind: 'new' }) },
    ...[...system, ...labels].map((b) => ({
      id: `view:${b.id}`,
      label: `Go to ${b.role ? ROLE_NAMES[b.role] ?? b.name : b.name}`,
      group: 'Mailboxes',
      run: () => selectMailbox(b.id),
    })),
    ...(target
      ? [
          { id: 'archive', label: 'Archive conversation', group: 'Actions', run: () => run({ action: 'archive', threadIds: [target] }) },
          { id: 'trash', label: 'Move to trash', group: 'Actions', run: () => run({ action: 'trash', threadIds: [target] }) },
          { id: 'spam', label: 'Report spam', group: 'Actions', run: () => run({ action: 'spam', threadIds: [target] }) },
          { id: 'unread', label: 'Mark unread', group: 'Actions', run: () => run({ action: 'unread', threadIds: [target] }) },
          ...labels.map((l) => ({
            id: `label:${l.id}`,
            label: `Label as ${l.name}`,
            group: 'Actions',
            run: () => run({ action: 'add_label', threadIds: [target], mailboxId: l.id }),
          })),
        ]
      : []),
    { id: 'settings', label: 'Security settings', group: 'Account', run: () => setSettingsOpen(true) },
    { id: 'logout', label: 'Sign out', group: 'Account', run: () => logout.mutate() },
  ]

  const renderBox = (b: Mailbox) => (
    <li key={b.id}>
      <button
        className={b.id === mailboxId ? 'view active' : 'view'}
        aria-current={b.id === mailboxId ? 'page' : undefined}
        onClick={() => selectMailbox(b.id)}
      >
        <span className="view-icon" aria-hidden="true">
          {b.role ? ROLE_ICONS[b.role] ?? '▤' : '#'}
        </span>
        <span className="view-name">{b.role ? ROLE_NAMES[b.role] ?? b.name : b.name}</span>
        {b.unread > 0 && b.role !== 'sent' && b.role !== 'trash' && (
          <span className="view-count">{b.unread}</span>
        )}
      </button>
    </li>
  )

  return (
    <div className={openThread ? 'shell reading' : 'shell'}>
      <nav className="rail" aria-label="Mailboxes">
        <div className="rail-head">
          <Logo />
        </div>
        <button className="primary compose-button" onClick={() => compose({ kind: 'new' })} title="New message (c)">
          ✎ Compose
        </button>
        <button className="search-trigger" onClick={() => setPaletteOpen(true)}>
          <span>Search or run a command</span>
          <kbd>Ctrl K</kbd>
        </button>
        <div className="views-scroll">
          <ul className="views">{system.map(renderBox)}</ul>
          {labels.length > 0 && (
            <>
              <h3 className="rail-section">Labels</h3>
              <ul className="views">{labels.map(renderBox)}</ul>
            </>
          )}
        </div>
        <div className="rail-foot">
          <button className="link" onClick={() => setSettingsOpen(true)}>
            {user.username}
          </button>
        </div>
      </nav>

      <section className="list" aria-label={currentName}>
        <header className="pane-head">
          <h2>{currentName}</h2>
        </header>
        {mailboxes.data?.length === 0 ? (
          <div className="empty">
            <p>Syncing your mailbox…</p>
            <p className="muted small">This can take a while for a large mailbox.</p>
          </div>
        ) : conversations.isPending ? (
          <div className="empty muted">Loading…</div>
        ) : conversations.isError ? (
          <div className="empty error">{conversations.error.message}</div>
        ) : items.length === 0 ? (
          <div className="empty muted">Nothing here.</div>
        ) : (
          <ConversationList
            items={items}
            selectedIndex={selected}
            openThreadId={openThread}
            onSelect={setSelected}
            onOpen={open}
            hasMore={!!conversations.hasNextPage}
            loadingMore={conversations.isFetchingNextPage}
            onLoadMore={() => void conversations.fetchNextPage()}
            showRecipients={current?.role === 'sent' || current?.role === 'drafts'}
          />
        )}
      </section>

      <section className="reader" aria-label="Conversation">
        {openThread ? (
          <ThreadView
            key={openThread}
            threadId={openThread}
            mailboxes={boxes}
            onAction={run}
            onCompose={(kind, original, detail) => compose({ kind, original, detail })}
            onClose={() => setOpenThread(null)}
          />
        ) : (
          <div className="empty">
            <p className="muted">Select a conversation to read it.</p>
            <p className="muted small">
              <kbd>j</kbd> <kbd>k</kbd> move · <kbd>Enter</kbd> open · <kbd>e</kbd> archive ·{' '}
              <kbd>#</kbd> trash · <kbd>s</kbd> star · <kbd>Ctrl K</kbd> commands
            </p>
          </div>
        )}
      </section>

      {composer && (
        <Suspense fallback={null}>
        <Composer
          key={composer.key}
          init={composer.init}
          onClose={(message) => {
            setComposer(null)
            if (message) setToast({ text: message })
          }}
          onSent={(info: SentInfo) => {
            setComposer(null)
            setToast({ text: 'Sending…', undo: info.submissionId })
            refreshMail(qc)
          }}
        />
        </Suspense>
      )}
      {toast && (
        <div className="toast" role="status">
          <span>{toast.text}</span>
          {toast.undo && (
            <button className="link" onClick={() => void undoSend(toast.undo!)}>
              Undo
            </button>
          )}
        </div>
      )}
      {paletteOpen && <CommandBar commands={commands} onClose={() => setPaletteOpen(false)} />}
      {settingsOpen && <SecuritySettings user={user} onClose={() => setSettingsOpen(false)} />}
    </div>
  )
}
