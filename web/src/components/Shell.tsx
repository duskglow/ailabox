import { useMutation, useQueryClient, type InfiniteData } from '@tanstack/react-query'
import { Suspense, lazy, useCallback, useEffect, useMemo, useRef, useState, type CSSProperties } from 'react'
import {
  api,
  unwrap,
  type Conversation,
  type Mailbox,
  type MessageDetail,
  type RuleAction,
  type RuleHint,
  type SavedView,
  type MessageSummary,
  type User,
} from '../api/client'
import { type ComposeInit } from '../lib/compose'
import {
  ROLE_ICONS,
  ROLE_NAMES,
  ROLE_ORDER,
  refreshMail,
  useConversations,
  useMailAction,
  useMailEvents,
  useMailboxes,
  usePreferences,
  useSnooze,
  type ActionRequest,
} from '../lib/mail'
import { snoozePresets, whenText } from '../lib/when'
import { useSearch, useSearchStatus, type SearchSort } from '../lib/search'
import {
  mailboxQuery,
  useDeleteView,
  useMatchCount,
  useSaveView,
  useUpdateView,
  useViews,
} from '../lib/views'
import { AskPanel } from './AskPanel'
import { CommandBar, type Command } from './CommandBar'
import { ContactsDialog, type ContactSeed } from './ContactsDialog'
import type { SentInfo } from './Composer'
import { ConversationList } from './ConversationList'
import { ShortcutsDialog, TopBar } from './TopBar'
import { SettingsDialog } from './SettingsDialog'
import { useMySettings } from '../lib/mySettings'
import { isAdminTab, SETTINGS_TABS, type SettingsTab } from '../lib/settingsTabs'
import { MailServerBanner } from './MailServerBanner'
import { RulesDialog } from './RulesDialog'
import { SendersDialog } from './SendersDialog'
import { SortDialog } from './SortDialog'
import { SearchBar } from './SearchBar'
import { ThreadView } from './ThreadView'
import { TodayView } from './TodayView'
import { DayView } from './DayView'
import { LabelTree } from './LabelTree'
import { labelOptions, labelPath } from '../lib/labels'
import { WhenDialog } from './WhenDialog'
import { syncPush, useOnline } from '../lib/pwa'

// The editor is large; load it the first time someone writes.
const Composer = lazy(() => import('./Composer').then((m) => ({ default: m.Composer })))
const CalendarView = lazy(() => import('./CalendarView').then((m) => ({ default: m.CalendarView })))

/** Actions that take a conversation out of the current view. */
const REMOVES = new Set(['archive', 'trash', 'spam', 'move', 'inbox', 'not_spam'])

type Page = { items: Conversation[]; next_cursor: string | null }
type Toast = {
  text: string
  /** A held send that can still be cancelled. */
  undo?: string
  hint?: RuleHint
  action?: { label: string; run: () => void }
  /** How long it stays up, in seconds. */
  seconds?: number
}

const SUGGESTED_VIEWS: { name: string; query: string; icon: string; needsLlm: boolean }[] = [
  { name: 'Needs reply', query: 'tag:needs-reply in:inbox', icon: '↩', needsLlm: true },
  { name: 'Waiting on others', query: 'is:awaiting', icon: '⏳', needsLlm: false },
  { name: 'Suggestions', query: 'has:suggestion', icon: '✦', needsLlm: false },
]

function isTyping(e: KeyboardEvent): boolean {
  const t = e.target as HTMLElement | null
  return !!t && (t.isContentEditable || ['INPUT', 'TEXTAREA', 'SELECT'].includes(t.tagName))
}

export function Shell({ user }: { user: User }) {
  const qc = useQueryClient()
  const mailboxes = useMailboxes()
  const [chosenMailbox, setMailboxId] = useState<string | null>(null)
  const [selected, setSelected] = useState(0)
  const [openThread, setOpenThread] = useState<string | null>(
    () => new URLSearchParams(window.location.search).get('thread'),
  )
  const [paletteOpen, setPaletteOpen] = useState(false)
  const [shortcutsOpen, setShortcutsOpen] = useState(false)
  const [settingsTab, setSettingsTab] = useState<SettingsTab | null>(() => {
    // ?settings=domains and the like, from the first-run screen.
    const tab = new URLSearchParams(window.location.search).get('settings')
    return SETTINGS_TABS.find((t) => t === tab) ?? null
  })
  const settingsOpen = settingsTab !== null
  const [snoozeFor, setSnoozeFor] = useState<string[] | null>(null)
  const snooze = useSnooze()
  const prefs = usePreferences()
  const mine = useMySettings()
  const [composer, setComposer] = useState<{ init: ComposeInit; key: number } | null>(() =>
    new URLSearchParams(window.location.search).get('compose') ? { init: { kind: 'new' }, key: 1 } : null,
  )
  const [toast, setToast] = useState<Toast | null>(null)
  const action = useMailAction()

  const compose = useCallback((init: ComposeInit) => setComposer({ init, key: Date.now() }), [])

  // Toasts disappear on their own; an undo toast lasts as long as the undo window.
  useEffect(() => {
    if (!toast) return
    const t = setTimeout(
      () => setToast(null),
      (toast.seconds ?? (toast.hint ? 12 : toast.action ? 8 : 4)) * 1000,
    )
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

  const [search, setSearch] = useState<{ q: string; sort: SearchSort } | null>(null)
  const [activeViewId, setActiveViewId] = useState<string | null>(null)
  const [searchKey, setSearchKey] = useState(0) // remounts the search box with new text
  const [checked, setChecked] = useState<Set<string>>(new Set())
  const [anchor, setAnchor] = useState<number | null>(null)
  const [allMatching, setAllMatching] = useState(false)
  const [contacts, setContacts] = useState<{ seed: ContactSeed | null } | null>(null)
  // Links from notifications and app shortcuts: ?thread=, ?compose=1,
  // ?view=calendar|today|days, ?sort=1, ?senders=1, ?settings=<tab>.
  const [launch] = useState(() => new URLSearchParams(window.location.search))
  // The view picked (by a launch link or a click). Until then, the one chosen in Settings
  // → Mail, once preferences have loaded.
  const [picked, setMode] = useState<'mail' | 'calendar' | 'today' | 'days' | null>(() => {
    const view = launch.get('view')
    if (view === 'calendar' || view === 'today' || view === 'days') return view
    return launch.has('thread') || launch.has('compose') ? 'mail' : null
  })
  const mode = picked ?? prefs.data?.first_view ?? 'mail'
  const online = useOnline()
  // Launch links are read once (above); tidy the address bar. Also keep this browser's
  // notification subscription current on the server.
  useEffect(() => {
    if (launch.toString()) window.history.replaceState(null, '', '/')
    syncPush().catch(() => undefined)
  }, [launch])
  // A notification tapped while the app is open.
  useEffect(() => {
    if (!('serviceWorker' in navigator)) return
    const onMessage = (e: MessageEvent<{ type?: string; thread?: string | null }>) => {
      if (e.data?.type !== 'open-thread') return
      setMode('mail')
      if (e.data.thread) setOpenThread(e.data.thread)
    }
    navigator.serviceWorker.addEventListener('message', onMessage)
    return () => navigator.serviceWorker.removeEventListener('message', onMessage)
  }, [])
  // The app icon's badge: unread conversations in the inbox (installed app only).
  const inboxUnread = system.find((b) => b.role === 'inbox')?.unread ?? 0
  useEffect(() => {
    const nav = navigator as Navigator & {
      setAppBadge?: (n?: number) => Promise<void>
      clearAppBadge?: () => Promise<void>
    }
    if (!nav.setAppBadge) return
    const done = inboxUnread > 0 ? nav.setAppBadge(inboxUnread) : nav.clearAppBadge?.()
    done?.catch(() => undefined)
  }, [inboxUnread])
  const [rulesOpen, setRulesOpen] = useState<{ query?: string; actions?: RuleAction[] } | null>(null)
  const [sortOpen, setSortOpen] = useState(
    () => new URLSearchParams(window.location.search).get('sort') === '1',
  )
  const [railWidth, setRailWidth] = useState<number | null>(savedRailWidth)
  const [sendersOpen, setSendersOpen] = useState(
    () => new URLSearchParams(window.location.search).get('senders') === '1',
  )
  const [savingView, setSavingView] = useState(false)
  const [viewName, setViewName] = useState('')
  const views = useViews()
  const saveView = useSaveView()
  const updateView = useUpdateView()
  const deleteView = useDeleteView()
  const [askQuestion, setAskQuestion] = useState<string | null>(null)
  const searchInput = useRef<HTMLInputElement>(null)
  const searchStatus = useSearchStatus()
  const mailboxList = useConversations(search ? null : mailboxId)
  const searchList = useSearch(search?.q ?? null, search?.sort ?? 'relevance')
  const conversations = search ? searchList : mailboxList
  const listKey = useMemo(
    () => (search ? ['search', search.q, search.sort] : ['conversations', mailboxId]),
    [search, mailboxId],
  )
  const items = useMemo(
    () =>
      (conversations.data?.pages.flatMap((p) => p.items) ?? []) as (Conversation & {
        snippet?: string | null
      })[],
    [conversations.data],
  )
  const searchMeta = search ? searchList.data?.pages[0] : undefined
  const current = boxes.find((b) => b.id === mailboxId)
  const currentName = current ? (current.role ? ROLE_NAMES[current.role] ?? current.name : current.name) : ''
  const activeView = views.data?.find((v) => v.id === activeViewId) ?? null
  const missingSuggested = SUGGESTED_VIEWS.filter(
    (s) =>
      (!s.needsLlm || !!searchStatus.data?.language_model) &&
      !views.data?.some((v) => v.query === s.query),
  )
  const addSuggestedViews = async () => {
    for (const v of missingSuggested) {
      await api.POST('/api/v1/views', { body: { name: v.name, query: v.query, icon: v.icon, sort: 'date' } })
    }
    void qc.invalidateQueries({ queryKey: ['views'] })
  }
  // The search that means "everything in this list", for select-all and bulk actions.
  const listQuery = search ? search.q : current ? mailboxQuery(current, boxes) : ''
  const listCount = useMatchCount(checked.size > 0 ? listQuery : '')

  const clearSelection = useCallback(() => {
    setChecked(new Set())
    setAllMatching(false)
    setAnchor(null)
  }, [])

  const check = (index: number, range: boolean) => {
    const next = new Set(checked)
    if (range && anchor !== null) {
      const [lo, hi] = anchor < index ? [anchor, index] : [index, anchor]
      for (let i = lo; i <= hi; i++) if (items[i]) next.add(items[i].thread_id)
    } else {
      const id = items[index]?.thread_id
      if (!id) return
      if (next.has(id)) next.delete(id)
      else next.add(id)
      setAnchor(index)
    }
    setAllMatching(false)
    setChecked(next)
  }

  const logout = useMutation({
    mutationFn: async () => unwrap(await api.POST('/api/v1/auth/logout')),
    onSettled: () => qc.setQueryData(['me'], null),
  })

  const run = useCallback(
    (req: ActionRequest) => {
      if (REMOVES.has(req.action) && req.threadIds) {
        // Take it off the list now; the server confirms in the background.
        const remove = new Set(req.threadIds)
        qc.setQueryData<InfiniteData<Page>>(listKey, (data) =>
          data && {
            ...data,
            pages: data.pages.map((p) => ({ ...p, items: p.items.filter((c) => !remove.has(c.thread_id)) })),
          },
        )
        if (openThread && remove.has(openThread)) setOpenThread(null)
      }
      action.mutate(req)
    },
    [action, qc, listKey, openThread],
  )

  /** Snooze conversations until a time; they leave this list now. */
  const snoozeThreads = (threadIds: string[], until: Date) => {
    const remove = new Set(threadIds)
    qc.setQueryData<InfiniteData<Page>>(listKey, (data) =>
      data && {
        ...data,
        pages: data.pages.map((p) => ({ ...p, items: p.items.filter((c) => !remove.has(c.thread_id)) })),
      },
    )
    if (openThread && remove.has(openThread)) setOpenThread(null)
    snooze.mutate(
      { threadIds, until },
      {
        onSuccess: () =>
          setToast({
            text: `Snoozed until ${whenText(until)}`,
            action: { label: 'Undo', run: () => snooze.mutate({ threadIds, until: null }) },
          }),
        onError: (e) => setToast({ text: e.message }),
      },
    )
  }
  const unsnoozeThreads = (threadIds: string[]) =>
    snooze.mutate(
      { threadIds, until: null },
      {
        onSuccess: () => setToast({ text: 'Back in the inbox' }),
        onError: (e) => setToast({ text: e.message }),
      },
    )

  /** Apply an action to the checked conversations, or to everything matching. */
  const runOnSelection = (req: Omit<ActionRequest, 'threadIds' | 'query'>) => {
    if (allMatching) action.mutate({ ...req, query: listQuery })
    else run({ ...req, threadIds: [...checked] })
    clearSelection()
  }

  const open = (index: number) => {
    const c = items[index]
    if (!c) return
    setSelected(index)
    if (current?.role === 'drafts' && !search) {
      compose({ kind: 'draft', draftId: c.message_id })
      return
    }
    setOpenThread(c.thread_id)
    if (c.unread) action.mutate({ action: 'read', threadIds: [c.thread_id] })
  }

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

  const startSearch = (q: string, viewId: string | null = null) => {
    clearSelection()
    if (viewId !== activeViewId) setActiveViewId(viewId)
    setSearch({ q, sort: search?.sort ?? 'relevance' })
    setAskQuestion(null)
    setSelected(0)
    setOpenThread(null)
  }

  const openView = (v: SavedView) => {
    clearSelection()
    setActiveViewId(v.id)
    setSearch({ q: v.query, sort: v.sort === 'relevance' ? 'relevance' : 'date' })
    setSearchKey((k) => k + 1)
    setAskQuestion(null)
    setSelected(0)
    setOpenThread(null)
  }

  const goToday = (to: 'today' | 'days' = 'today') => {
    setMode(to)
    clearSelection()
    setActiveViewId(null)
    setSearch(null)
    setAskQuestion(null)
    setOpenThread(null)
  }

  const selectMailbox = (id: string) => {
    setMode('mail')
    clearSelection()
    setActiveViewId(null)
    setSearchKey((k) => k + 1)
    setSearch(null)
    setAskQuestion(null)
    setMailboxId(id)
    setSelected(0)
    setOpenThread(null)
  }

  // In Today, actions apply only to the conversation that's open (the list isn't shown).
  const target = openThread ?? (mode === 'mail' ? items[selected]?.thread_id : null) ?? null
  const targetConv = items.find((c) => c.thread_id === target)

  useEffect(() => {
    function onKey(e: KeyboardEvent) {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k') {
        e.preventDefault()
        setPaletteOpen((v) => !v)
        return
      }
      if (paletteOpen || settingsOpen || shortcutsOpen || snoozeFor || contacts || isTyping(e) || e.ctrlKey || e.metaKey || e.altKey) return
      if (e.key === '?') {
        e.preventDefault()
        setShortcutsOpen(true)
        return
      }
      if (mode === 'calendar') return
      if ((mode === 'today' || mode === 'days') && ['j', 'k', 'ArrowDown', 'ArrowUp', 'Enter', 'o', 'x'].includes(e.key)) return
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
          if (checked.size) clearSelection()
          else setOpenThread(null)
          break
        case 'u':
          setOpenThread(null)
          break
        case 'x':
          check(selected, false)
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
        case 'b':
          if (t.length) setSnoozeFor(t)
          break
        case 'I':
          if (t.length) run({ action: 'read', threadIds: t })
          break
        case '/':
          searchInput.current?.focus()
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
  })

  const commands: Command[] = [
    { id: 'compose', label: 'New message', group: 'Mail', run: () => compose({ kind: 'new' }) },
    { id: 'today', label: 'Today: a briefing on the day’s mail', group: 'Mailboxes', run: () => goToday() },
    { id: 'days', label: 'Days: a card for each day’s mail', group: 'Mailboxes', run: () => goToday('days') },
    ...[...system, ...labels].map((b) => ({
      id: `view:${b.id}`,
      label: `Go to ${b.role ? ROLE_NAMES[b.role] ?? b.name : labelPath(b, boxes)}`,
      group: 'Mailboxes',
      run: () => selectMailbox(b.id),
    })),
    ...(target
      ? [
          { id: 'archive', label: 'Archive conversation', group: 'Actions', run: () => run({ action: 'archive', threadIds: [target] }) },
          { id: 'trash', label: 'Move to trash', group: 'Actions', run: () => run({ action: 'trash', threadIds: [target] }) },
          { id: 'spam', label: 'Report spam', group: 'Actions', run: () => run({ action: 'spam', threadIds: [target] }) },
          { id: 'unread', label: 'Mark unread', group: 'Actions', run: () => run({ action: 'unread', threadIds: [target] }) },
          { id: 'snooze', label: 'Snooze conversation…', group: 'Actions', run: () => setSnoozeFor([target]) },
          ...labelOptions(labels, boxes).map(({ box: l, path }) => ({
            id: `label:${l.id}`,
            label: `Label as ${path}`,
            group: 'Actions',
            run: () => run({ action: 'add_label', threadIds: [target], mailboxId: l.id }),
          })),
        ]
      : []),
    ...(views.data ?? []).map((v) => ({
      id: `saved:${v.id}`,
      label: `Go to ${v.name}`,
      group: 'Views',
      run: () => openView(v),
    })),
    { id: 'rules', label: 'Rules', group: 'Mail', run: () => setRulesOpen({}) },
    { id: 'sort', label: 'Sort the mail you already have…', group: 'Mail', run: () => setSortOpen(true) },
    { id: 'senders', label: 'Senders: clean up by who sends you mail…', group: 'Mail', run: () => setSendersOpen(true) },
    { id: 'contacts', label: 'Contacts', group: 'Mail', run: () => setContacts({ seed: null }) },
    {
      id: 'calendar',
      label: 'Calendar',
      group: 'Mail',
      run: () => {
        setMode('calendar')
        setOpenThread(null)
      },
    },
    { id: 'new-contact', label: 'New contact', group: 'Mail', run: () => setContacts({ seed: {} }) },
    ...(search
      ? [
          {
            id: 'rule-from-search',
            label: 'Make a rule from this search',
            group: 'Mail',
            run: () => setRulesOpen({ query: search.q }),
          },
        ]
      : []),
    { id: 'settings', label: 'Settings', group: 'Account', run: () => setSettingsTab('mail') },
    { id: 'addresses', label: 'New address or alias…', group: 'Account', run: () => setSettingsTab('addresses') },
    { id: 'encryption', label: 'Encryption keys (OpenPGP, S/MIME)', group: 'Account', run: () => setSettingsTab('encryption') },
    { id: 'security', label: 'Sign-in and security: two-step sign-in, API tokens', group: 'Account', run: () => setSettingsTab('security') },
    ...(user.is_admin
      ? [
          { id: 'people', label: 'People: add and manage people on this server', group: 'Administration', run: () => setSettingsTab('people') },
          { id: 'domains', label: 'Domains and DNS', group: 'Administration', run: () => setSettingsTab('domains') },
          { id: 'server', label: 'Mail server: ports, bans and log', group: 'Administration', run: () => setSettingsTab('server') },
          { id: 'ai', label: 'AI: language and embedding models', group: 'Administration', run: () => setSettingsTab('ai') },
          { id: 'translation', label: 'Translation', group: 'Administration', run: () => setSettingsTab('translation') },
          { id: 'policies', label: 'Policies: what people may change', group: 'Administration', run: () => setSettingsTab('policies') },
        ]
      : []),
    { id: 'my-ai', label: 'AI and translation: what AI may do with my mail', group: 'Account', run: () => setSettingsTab('my-ai') },
    ...(mine.data?.can.import_mail
      ? [{ id: 'import', label: 'Import mail from another provider', group: 'Account', run: () => setSettingsTab('import') }]
      : []),
    { id: 'shortcuts', label: 'Keyboard shortcuts', group: 'Help', run: () => setShortcutsOpen(true) },
    { id: 'logout', label: 'Sign out', group: 'Account', run: () => logout.mutate() },
  ]

  const renderBox = (b: Mailbox) => (
    <li key={b.id}>
      <button
        className={mode === 'mail' && b.id === mailboxId ? 'view active' : 'view'}
        aria-current={mode === 'mail' && b.id === mailboxId ? 'page' : undefined}
        onClick={() => selectMailbox(b.id)}
      >
        <span className="view-icon" aria-hidden="true">
          {b.role ? ROLE_ICONS[b.role] ?? '▤' : '#'}
        </span>
        <span className="view-name">{b.role ? ROLE_NAMES[b.role] ?? b.name : b.name}</span>
        {b.unread > 0 && b.role !== 'sent' && b.role !== 'trash' && b.role !== 'scheduled' && (
          <span className="view-count">{b.unread}</span>
        )}
      </button>
    </li>
  )

  return (
    <div className="app">
      {!online && (
        <div className="offline-banner" role="status">
          You're offline. Ailabox will catch up when you're connected again.
        </div>
      )}
      <TopBar
        user={user}
        onSettings={setSettingsTab}
        onSearch={() => setPaletteOpen(true)}
        onShortcuts={() => setShortcutsOpen(true)}
        onSignOut={() => logout.mutate()}
      />
      {online && user.is_admin && <MailServerBanner onOpen={() => setSettingsTab('server')} />}
    <div
      className={[
        'shell',
        openThread && 'reading',
        (mode === 'today' || mode === 'days') && 'today-mode',
        mode === 'days' && 'days-mode',
      ]
        .filter(Boolean)
        .join(' ')}
      style={railWidth ? ({ '--rail-width': `${railWidth}px` } as CSSProperties) : undefined}
    >
      <nav className="rail" aria-label="Mailboxes">
        <button className="primary compose-button" onClick={() => compose({ kind: 'new' })} title="New message (c)">
          ✎ Compose
        </button>
        <button className="search-trigger" onClick={() => setPaletteOpen(true)}>
          <span>Search or run a command</span>
          <kbd>Ctrl K</kbd>
        </button>
        <div className="views-scroll">
          <ul className="views">
            <li>
              <button
                className={mode === 'today' ? 'view active' : 'view'}
                aria-current={mode === 'today' ? 'page' : undefined}
                onClick={() => goToday()}
              >
                <span className="view-icon" aria-hidden="true">
                  ☀
                </span>
                <span className="view-name">Today</span>
              </button>
            </li>
            <li>
              <button
                className={mode === 'days' ? 'view active' : 'view'}
                aria-current={mode === 'days' ? 'page' : undefined}
                onClick={() => goToday('days')}
              >
                <span className="view-icon" aria-hidden="true">
                  🗓
                </span>
                <span className="view-name">Days</span>
              </button>
            </li>
            {system.map(renderBox)}
          </ul>
          <ul className="views">
            <li>
              <button
                className={mode === 'calendar' ? 'view active' : 'view'}
                aria-current={mode === 'calendar' ? 'page' : undefined}
                onClick={() => {
                  setMode('calendar')
                  setOpenThread(null)
                }}
              >
                <span className="view-icon" aria-hidden="true">
                  ▦
                </span>
                <span className="view-name">Calendar</span>
              </button>
            </li>
          </ul>
          {missingSuggested.length > 0 && views.data && (
            <button className="link small add-views" onClick={addSuggestedViews} title={missingSuggested.map((v) => v.name).join(', ')}>
              + Add suggested views
            </button>
          )}
          {(views.data?.length ?? 0) > 0 && (
            <>
              <h3 className="rail-section">Views</h3>
              <ul className="views">
                {views.data!.map((v) => (
                  <li key={v.id}>
                    <button
                      className={v.id === activeViewId ? 'view active' : 'view'}
                      aria-current={v.id === activeViewId ? 'page' : undefined}
                      onClick={() => openView(v)}
                      title={v.query}
                    >
                      <span className="view-icon" aria-hidden="true">
                        {v.icon || '◇'}
                      </span>
                      <span className="view-name">{v.name}</span>
                      {v.unread > 0 && <span className="view-count">{v.unread}</span>}
                    </button>
                  </li>
                ))}
              </ul>
            </>
          )}
          {labels.length > 0 && (
            <>
              <h3 className="rail-section">Labels</h3>
              <LabelTree
                labels={labels}
                all={boxes}
                activeId={mode === 'mail' ? mailboxId : null}
                onSelect={selectMailbox}
              />
            </>
          )}
        </div>
        <div className="rail-foot">
          <button className="link" onClick={() => setContacts({ seed: null })}>
            Contacts
          </button>
          <button className="link" onClick={() => setRulesOpen({})}>
            Rules
          </button>
          <button className="link" onClick={() => setSendersOpen(true)}>
            Senders
          </button>
          <button className="link" onClick={() => setSortOpen(true)}>
            Sort
          </button>
        </div>
        <RailResizer width={railWidth} onChange={setRailWidth} />
      </nav>

      {mode === 'calendar' ? (
        <Suspense fallback={<div className="calendar-pane empty muted">Loading…</div>}>
          <CalendarView />
        </Suspense>
      ) : (
      <>
      {mode === 'days' ? (
        <DayView openThreadId={openThread} onOpen={(thread) => setOpenThread(thread)} />
      ) : mode === 'today' ? (
        <TodayView
          openThreadId={openThread}
          onOpen={(thread) => setOpenThread(thread)}
          onSearch={(q) => {
            setMode('mail')
            startSearch(q, null)
          }}
          onSenders={() => setSendersOpen(true)}
        />
      ) : (
      <section className="list" aria-label={currentName}>
        <header className="pane-head">
          <SearchBar
            key={searchKey}
            ref={searchInput}
            initial={search?.q ?? ''}
            canInterpret={!!searchStatus.data?.language_model}
            onSearch={(q) => startSearch(q, activeViewId)}
            onAsk={(question) => {
              setAskQuestion(question)
              setOpenThread(null)
            }}
            onClear={() => {
              clearSelection()
              setActiveViewId(null)
              setSearch(null)
              setAskQuestion(null)
            }}
          />
          {search ? (
            <div className="search-meta">
              {activeView && <h2>{activeView.name}</h2>}
              <div className="chips">
                {searchMeta?.chips.map((c, i) => (
                  <span key={i} className={c.negated ? 'chip negated' : 'chip'}>
                    {c.negated ? 'not ' : ''}
                    {c.field ? <strong>{c.field}: </strong> : null}
                    {c.value}
                  </span>
                ))}
                {searchMeta?.semantic && (
                  <span className="badge ok" title="Also matched by meaning, not just words">
                    + meaning
                  </span>
                )}
              </div>
              <div className="search-sort">
                <button
                  className={search.sort === 'relevance' ? 'link active' : 'link'}
                  onClick={() => setSearch({ ...search, sort: 'relevance' })}
                >
                  Best match
                </button>
                <button
                  className={search.sort === 'date' ? 'link active' : 'link'}
                  onClick={() => setSearch({ ...search, sort: 'date' })}
                >
                  Newest
                </button>
              </div>
              <div className="search-tools">
                {activeView ? (
                  <>
                    {activeView.query !== search.q && (
                      <button
                        className="link small"
                        onClick={() =>
                          updateView.mutate({ id: activeView.id, query: search.q, sort: search.sort })
                        }
                      >
                        Update view
                      </button>
                    )}
                    <button
                      className="link small"
                      onClick={() => {
                        const name = window.prompt('Rename view', activeView.name)
                        if (name?.trim()) updateView.mutate({ id: activeView.id, name: name.trim() })
                      }}
                    >
                      Rename
                    </button>
                    <button
                      className="link small danger"
                      onClick={() => {
                        if (window.confirm(`Delete the view "${activeView.name}"? No mail is deleted.`)) {
                          deleteView.mutate(activeView.id)
                          setActiveViewId(null)
                        }
                      }}
                    >
                      Delete view
                    </button>
                  </>
                ) : savingView ? (
                  <form
                    className="inline-fields"
                    onSubmit={(e) => {
                      e.preventDefault()
                      saveView.mutate(
                        { name: viewName.trim() || search.q, query: search.q, sort: search.sort },
                        {
                          onSuccess: (v) => {
                            setActiveViewId(v.id)
                            setSavingView(false)
                            setViewName('')
                          },
                        },
                      )
                    }}
                  >
                    <input
                      autoFocus
                      placeholder="View name"
                      value={viewName}
                      onChange={(e) => setViewName(e.target.value)}
                      onKeyDown={(e) => e.key === 'Escape' && setSavingView(false)}
                    />
                    <button type="submit" disabled={saveView.isPending}>
                      Save
                    </button>
                  </form>
                ) : (
                  <button className="link small" onClick={() => setSavingView(true)}>
                    Save as view
                  </button>
                )}
                <button className="link small" onClick={() => setRulesOpen({ query: search.q })}>
                  Make a rule
                </button>
              </div>
              {searchMeta?.warnings.map((w) => (
                <p key={w} className="error small">
                  {w}
                </p>
              ))}
            </div>
          ) : (
            <h2>{currentName}</h2>
          )}
          {searchStatus.data && searchStatus.data.text_indexed < searchStatus.data.total && (
            <p className="muted small">
              Indexing message text: {searchStatus.data.text_indexed.toLocaleString()} of{' '}
              {searchStatus.data.total.toLocaleString()}. Search covers subjects until then.
            </p>
          )}
        </header>
        {checked.size > 0 && (
          <div className="selection-bar" role="toolbar" aria-label="Selected conversations">
            <span>
              {allMatching
                ? `All ${listCount.data?.conversations.toLocaleString() ?? ''} selected`
                : `${checked.size} selected`}
            </span>
            {!allMatching &&
              listCount.data &&
              listCount.data.conversations > checked.size &&
              checked.size === items.length && (
                <button className="link small" onClick={() => setAllMatching(true)}>
                  Select all {listCount.data.conversations.toLocaleString()}
                </button>
              )}
            <span className="selection-actions">
              <button onClick={() => runOnSelection({ action: 'archive' })}>Archive</button>
              <button onClick={() => runOnSelection({ action: 'read' })}>Read</button>
              <button onClick={() => runOnSelection({ action: 'unread' })}>Unread</button>
              <button onClick={() => runOnSelection({ action: 'flag' })}>Star</button>
              {!allMatching && <button onClick={() => setSnoozeFor([...checked])}>Snooze</button>}
              {labels.length > 0 && (
                <select
                  aria-label="Add a label"
                  value=""
                  onChange={(e) =>
                    e.target.value && runOnSelection({ action: 'add_label', mailboxId: e.target.value })
                  }
                >
                  <option value="">Label…</option>
                  {labelOptions(labels, boxes).map(({ box: l, path }) => (
                    <option key={l.id} value={l.id}>
                      {path}
                    </option>
                  ))}
                </select>
              )}
              <button onClick={() => runOnSelection({ action: 'trash' })}>Trash</button>
              <button className="link small" onClick={clearSelection}>
                Clear
              </button>
            </span>
          </div>
        )}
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
          <div className="empty muted">{search ? 'No matches.' : 'Nothing here.'}</div>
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
            showRecipients={
              !search && ['sent', 'drafts', 'scheduled'].includes(current?.role ?? '')
            }
            checked={checked}
            onCheck={check}
          />
        )}
      </section>
      )}

      <section className="reader" aria-label="Conversation">
        {askQuestion && !openThread ? (
          <AskPanel
            key={askQuestion}
            question={askQuestion}
            onOpen={(thread) => setOpenThread(thread)}
            onClose={() => setAskQuestion(null)}
          />
        ) : openThread ? (
          <ThreadView
            key={openThread}
            threadId={openThread}
            mailboxes={boxes}
            onAction={run}
            onCompose={(kind, original, detail) => compose({ kind, original, detail })}
            onNotice={(text, hint) => setToast({ text, hint })}
            onSnooze={() => setSnoozeFor([openThread])}
            onEditDraft={(draftId) => {
              setOpenThread(null)
              compose({ kind: 'draft', draftId })
            }}
            onAddContact={(seed) => setContacts({ seed })}
            onOpenThread={setOpenThread}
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
      </>
      )}

      {composer && (
        <Suspense fallback={null}>
        <Composer
          key={composer.key}
          init={composer.init}
          onClose={(message) => {
            setComposer(null)
            if (message) setToast({ text: message })
          }}
          undoSeconds={prefs.data?.undo_seconds ?? 10}
          onSent={(info: SentInfo) => {
            setComposer(null)
            if (info.sendAt) {
              setToast({ text: `Scheduled for ${whenText(info.sendAt)}`, undo: info.submissionId, seconds: 8 })
            } else if (info.undoSeconds > 0) {
              setToast({ text: 'Sending…', undo: info.submissionId, seconds: info.undoSeconds })
            } else {
              setToast({ text: 'Sent' })
            }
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
          {toast.action && (
            <button
              className="link"
              onClick={() => {
                const a = toast.action!
                setToast(null)
                a.run()
              }}
            >
              {toast.action.label}
            </button>
          )}
          {toast.hint && (
            <button
              className="link"
              onClick={() => {
                const hint = toast.hint!
                setToast(null)
                setRulesOpen({
                  query: hint.query,
                  actions: [{ type: 'add_label', mailbox_id: hint.mailbox_id }],
                })
              }}
            >
              Make a rule
            </button>
          )}
        </div>
      )}
      {sendersOpen && (
        <SendersDialog
          onShowMail={(q) => {
            setSendersOpen(false)
            startSearch(q)
            setSearchKey((k) => k + 1)
          }}
          onClose={() => setSendersOpen(false)}
        />
      )}
      {sortOpen && (
        <SortDialog
          onShowMessages={(q) => {
            setSortOpen(false)
            startSearch(q)
            setSearchKey((k) => k + 1)
          }}
          onMakeRule={(hint) => {
            setSortOpen(false)
            setRulesOpen({ query: hint.query, actions: [{ type: 'add_label', mailbox_id: hint.mailbox_id }] })
          }}
          onClose={() => setSortOpen(false)}
        />
      )}
      {rulesOpen && (
        <RulesDialog
          labels={labels}
          initialQuery={rulesOpen.query}
          initialActions={rulesOpen.actions}
          onShowMatches={(q) => {
            setRulesOpen(null)
            startSearch(q)
            setSearchKey((k) => k + 1)
          }}
          onClose={() => setRulesOpen(null)}
        />
      )}
      {contacts && (
        <ContactsDialog
          seed={contacts.seed}
          onClose={() => setContacts(null)}
          onWrite={(to) => {
            setContacts(null)
            compose({ kind: 'new', to: [to] })
          }}
        />
      )}
      {paletteOpen && <CommandBar commands={commands} onClose={() => setPaletteOpen(false)} />}
      {settingsTab && (
        <SettingsDialog
          user={user}
          tab={isAdminTab(settingsTab) && !user.is_admin ? 'mail' : settingsTab}
          onTab={setSettingsTab}
          onClose={() => setSettingsTab(null)}
        />
      )}
      {snoozeFor && (
        <WhenDialog
          title={snoozeFor.length > 1 ? `Snooze ${snoozeFor.length} conversations until` : 'Snooze until'}
          presets={snoozePresets()}
          onClose={() => setSnoozeFor(null)}
          onPick={(at) => {
            const ids = snoozeFor
            setSnoozeFor(null)
            if (checked.size) clearSelection()
            snoozeThreads(ids, at)
          }}
        >
          {current?.role === 'snoozed' && (
            <p>
              <button
                className="link"
                onClick={() => {
                  const ids = snoozeFor
                  setSnoozeFor(null)
                  if (checked.size) clearSelection()
                  unsnoozeThreads(ids)
                }}
              >
                Unsnooze now
              </button>
            </p>
          )}
        </WhenDialog>
      )}
      {shortcutsOpen && <ShortcutsDialog onClose={() => setShortcutsOpen(false)} />}
    </div>
    </div>
  )
}

const RAIL_KEY = 'ailabox.railWidth'
const RAIL_MIN = 180
const RAIL_MAX = 480

function savedRailWidth(): number | null {
  try {
    const n = Number(localStorage.getItem(RAIL_KEY))
    return n >= RAIL_MIN && n <= RAIL_MAX ? n : null
  } catch {
    return null
  }
}

/** The handle on the sidebar's edge: drag it, or focus it and use the arrow keys. */
function RailResizer({ width, onChange }: { width: number | null; onChange: (w: number) => void }) {
  const [dragging, setDragging] = useState(false)
  const set = (w: number) => {
    const clamped = Math.round(Math.min(RAIL_MAX, Math.max(RAIL_MIN, w)))
    onChange(clamped)
    try {
      localStorage.setItem(RAIL_KEY, String(clamped))
    } catch {
      // not saved; it still applies until the page is reloaded
    }
  }
  return (
    <button
      type="button"
      className={dragging ? 'rail-resize dragging' : 'rail-resize'}
      role="separator"
      aria-orientation="vertical"
      aria-label="Resize the sidebar"
      aria-valuemin={RAIL_MIN}
      aria-valuemax={RAIL_MAX}
      aria-valuenow={width ?? undefined}
      title="Drag to resize; double-click to reset"
      onPointerDown={(e) => {
        const rail = e.currentTarget.parentElement
        if (!rail) return
        const left = rail.getBoundingClientRect().left
        e.currentTarget.setPointerCapture(e.pointerId)
        setDragging(true)
        const move = (ev: PointerEvent) => set(ev.clientX - left)
        const up = () => {
          setDragging(false)
          window.removeEventListener('pointermove', move)
          window.removeEventListener('pointerup', up)
        }
        window.addEventListener('pointermove', move)
        window.addEventListener('pointerup', up)
      }}
      onDoubleClick={() => {
        try {
          localStorage.removeItem(RAIL_KEY)
        } catch {
          // nothing saved to remove
        }
        onChange(0)
      }}
      onKeyDown={(e) => {
        const current = width ?? e.currentTarget.parentElement?.getBoundingClientRect().width ?? 232
        if (e.key === 'ArrowLeft') set(current - 16)
        else if (e.key === 'ArrowRight') set(current + 16)
        else return
        e.preventDefault()
      }}
    />
  )
}
