import { useQuery } from '@tanstack/react-query'
import { useEffect } from 'react'
import { api, unwrap, type User } from '../api/client'
import { useMySettings } from '../lib/mySettings'
import type { SettingsTab } from '../lib/settingsTabs'
import { Logo } from './Logo'
import { Menu, type MenuEntry } from './Menu'

const DOCS_URL = 'https://duskglow.github.io/ailabox/'
const ISSUES_URL = 'https://github.com/duskglow/ailabox/issues'

/** The bar across the top: the logo, and Help, Administration and your account. */
export function TopBar({
  user,
  onSettings,
  onSearch,
  onShortcuts,
  onSignOut,
}: {
  user: User
  onSettings: (tab: SettingsTab) => void
  onSearch: () => void
  onShortcuts: () => void
  onSignOut: () => void
}) {
  const help: MenuEntry[] = [
    { kind: 'link', label: 'Documentation', href: DOCS_URL },
    { kind: 'item', label: 'Keyboard shortcuts', hint: '?', onSelect: onShortcuts },
    { kind: 'link', label: 'Report a problem', href: ISSUES_URL },
    { kind: 'separator' },
    { kind: 'heading', label: `Ailabox ${__APP_VERSION__}` },
  ]
  const can = useMySettings().data?.can
  const account: MenuEntry[] = [
    {
      kind: 'heading',
      label: (
        <>
          <strong>{user.username}</strong>
          {user.is_admin && <span className="muted small"> · administrator</span>}
        </>
      ),
    },
    { kind: 'item', label: 'Mail settings', onSelect: () => onSettings('mail') },
    { kind: 'item', label: 'Addresses', onSelect: () => onSettings('addresses') },
    { kind: 'item', label: 'Encryption keys', onSelect: () => onSettings('encryption') },
    { kind: 'item', label: 'AI and translation', onSelect: () => onSettings('my-ai') },
    ...(can?.import_mail
      ? [{ kind: 'item' as const, label: 'Import mail', onSelect: () => onSettings('import') }]
      : []),
    { kind: 'item', label: 'Sign-in and security', onSelect: () => onSettings('security') },
    { kind: 'separator' },
    { kind: 'item', label: 'Sign out', onSelect: onSignOut },
  ]

  return (
    <header className="topbar">
      <Logo />
      <div className="topbar-actions">
        <button className="bar-button phone-only" aria-label="Search or run a command" title="Search or run a command" onClick={onSearch}>
          <SearchIcon />
        </button>
        <Menu label="Help" icon={<HelpIcon />} entries={help} />
        {user.is_admin && <AdminMenu onSettings={onSettings} />}
        <Menu label={`Account: ${user.username}`} icon={<Avatar name={user.username} />} entries={account} />
      </div>
    </header>
  )
}

function AdminMenu({ onSettings }: { onSettings: (tab: SettingsTab) => void }) {
  // The same query as the problem banner, so it's asked once.
  const status = useQuery({
    queryKey: ['mailserver-status'],
    queryFn: async () => unwrap(await api.GET('/api/v1/admin/mailserver/status')),
    refetchInterval: 5 * 60_000,
    retry: false,
  })
  const problems = status.data?.problems.length ?? 0
  const entries: MenuEntry[] = [
    { kind: 'heading', label: 'Administration' },
    { kind: 'item', label: 'People', onSelect: () => onSettings('people') },
    { kind: 'item', label: 'Domains and DNS', onSelect: () => onSettings('domains') },
    {
      kind: 'item',
      label: problems ? `Mail server (${problems} problem${problems > 1 ? 's' : ''})` : 'Mail server',
      onSelect: () => onSettings('server'),
    },
    { kind: 'item', label: 'AI', onSelect: () => onSettings('ai') },
    { kind: 'item', label: 'Translation', onSelect: () => onSettings('translation') },
    { kind: 'item', label: 'Policies: what people may change', onSelect: () => onSettings('policies') },
  ]
  return (
    <Menu
      label={problems ? 'Administration: the mail server has problems' : 'Administration'}
      icon={<AdminIcon />}
      entries={entries}
      dot={problems > 0}
    />
  )
}

function Avatar({ name }: { name: string }) {
  return (
    <span className="avatar" aria-hidden="true">
      {(name.trim()[0] ?? '?').toUpperCase()}
    </span>
  )
}

const ICON = {
  width: 20,
  height: 20,
  viewBox: '0 0 24 24',
  fill: 'none',
  stroke: 'currentColor',
  strokeWidth: 1.8,
  strokeLinecap: 'round' as const,
  strokeLinejoin: 'round' as const,
  'aria-hidden': true,
}

function HelpIcon() {
  return (
    <svg {...ICON}>
      <circle cx="12" cy="12" r="9" />
      <path d="M9.5 9.2a2.6 2.6 0 0 1 5 .9c0 1.7-2.5 2.2-2.5 3.9" />
      <circle cx="12" cy="17" r="0.6" fill="currentColor" />
    </svg>
  )
}

/** A gear: settings that apply to the whole server. */
function AdminIcon() {
  return (
    <svg {...ICON}>
      <circle cx="12" cy="12" r="3" />
      <path d="M12 2.8v2.4M12 18.8v2.4M2.8 12h2.4M18.8 12h2.4M5.5 5.5l1.7 1.7M16.8 16.8l1.7 1.7M5.5 18.5l1.7-1.7M16.8 7.2l1.7-1.7" />
      <circle cx="12" cy="12" r="6.2" />
    </svg>
  )
}

function SearchIcon() {
  return (
    <svg {...ICON}>
      <circle cx="11" cy="11" r="6.5" />
      <path d="M16 16l4.5 4.5" />
    </svg>
  )
}

// Keys, with "or" and "then" between them as plain words; what they do.
const SHORTCUTS: [string[], string][] = [
  [['c'], 'New message'],
  [['/'], 'Search'],
  [['Ctrl', 'K'], 'Search or run a command'],
  [['j', 'or', '↓'], 'Next conversation'],
  [['k', 'or', '↑'], 'Previous conversation'],
  [['Enter', 'or', 'o'], 'Open the conversation'],
  [['u', 'or', 'Esc'], 'Back to the list'],
  [['x'], 'Select'],
  [['e'], 'Archive'],
  [['#', 'or', 'Delete'], 'Move to trash'],
  [['!'], 'Report spam'],
  [['s'], 'Flag or unflag'],
  [['U'], 'Mark unread'],
  [['I'], 'Mark read'],
  [['b'], 'Snooze'],
  [['r'], 'Reply'],
  [['a'], 'Reply to all'],
  [['f'], 'Forward'],
  [['?'], 'These shortcuts'],
]

export function ShortcutsDialog({ onClose }: { onClose: () => void }) {
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => e.key === 'Escape' && onClose()
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [onClose])
  return (
    <div className="overlay" onMouseDown={onClose}>
      <div
        className="dialog"
        role="dialog"
        aria-modal="true"
        aria-labelledby="shortcuts-title"
        onMouseDown={(e) => e.stopPropagation()}
      >
        <header className="dialog-head">
          <h2 id="shortcuts-title">Keyboard shortcuts</h2>
          <button className="link" onClick={onClose} autoFocus>
            Close
          </button>
        </header>
        <table className="shortcuts">
          <tbody>
            {SHORTCUTS.map(([keys, what]) => (
              <tr key={what}>
                <td>
                  {keys.map((k, i) =>
                    k === 'or' ? (
                      <span key={i} className="muted small">
                        {' or '}
                      </span>
                    ) : (
                      <kbd key={i}>{k}</kbd>
                    ),
                  )}
                </td>
                <td>{what}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  )
}
