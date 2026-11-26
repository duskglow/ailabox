import { useMutation, useQueryClient } from '@tanstack/react-query'
import { useEffect, useState } from 'react'
import { api, unwrap, type User } from '../api/client'
import { CommandBar, type Command } from './CommandBar'
import { Logo } from './Logo'
import { SecuritySettings } from './SecuritySettings'

/** Built-in views. Saved and AI views arrive with the views feature. */
const VIEWS = [
  { id: 'inbox', name: 'Inbox', icon: '●' },
  { id: 'needs-reply', name: 'Needs reply', icon: '★' },
  { id: 'receipts', name: 'Receipts', icon: '▤' },
  { id: 'newsletters', name: 'Newsletters', icon: '▤' },
  { id: 'sent', name: 'Sent', icon: '↗' },
  { id: 'archive', name: 'Archive', icon: '▣' },
]

export function Shell({ user }: { user: User }) {
  const qc = useQueryClient()
  const [view, setView] = useState('inbox')
  const [paletteOpen, setPaletteOpen] = useState(false)
  const [settingsOpen, setSettingsOpen] = useState(false)

  const logout = useMutation({
    mutationFn: async () => unwrap(await api.POST('/api/v1/auth/logout')),
    onSettled: () => qc.setQueryData(['me'], null),
  })

  useEffect(() => {
    function onKey(e: KeyboardEvent) {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k') {
        e.preventDefault()
        setPaletteOpen((open) => !open)
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [])

  const commands: Command[] = [
    ...VIEWS.map((v) => ({
      id: `view:${v.id}`,
      label: `Go to ${v.name}`,
      group: 'Views',
      run: () => setView(v.id),
    })),
    { id: 'settings', label: 'Security settings', group: 'Account', run: () => setSettingsOpen(true) },
    { id: 'logout', label: 'Sign out', group: 'Account', run: () => logout.mutate() },
  ]

  const current = VIEWS.find((v) => v.id === view)!

  return (
    <div className="shell">
      <nav className="rail" aria-label="Views">
        <div className="rail-head">
          <Logo />
        </div>
        <button className="search-trigger" onClick={() => setPaletteOpen(true)}>
          <span>Search or run a command</span>
          <kbd>Ctrl K</kbd>
        </button>
        <ul className="views">
          {VIEWS.map((v) => (
            <li key={v.id}>
              <button
                className={v.id === view ? 'view active' : 'view'}
                aria-current={v.id === view ? 'page' : undefined}
                onClick={() => setView(v.id)}
              >
                <span className="view-icon" aria-hidden="true">
                  {v.icon}
                </span>
                {v.name}
              </button>
            </li>
          ))}
        </ul>
        <div className="rail-foot">
          <button className="link" onClick={() => setSettingsOpen(true)}>
            {user.username}
          </button>
        </div>
      </nav>

      <section className="list" aria-label={current.name}>
        <header className="pane-head">
          <h2>{current.name}</h2>
        </header>
        <div className="empty">
          <p>No mail yet.</p>
          <p className="muted">
            Mail appears here once Neutron is connected to your mail server.
          </p>
        </div>
      </section>

      <section className="reader" aria-label="Message">
        <div className="empty">
          <p className="muted">Select a message to read it.</p>
          <p className="muted small">
            Press <kbd>Ctrl K</kbd> for commands.
          </p>
        </div>
      </section>

      {paletteOpen && <CommandBar commands={commands} onClose={() => setPaletteOpen(false)} />}
      {settingsOpen && <SecuritySettings user={user} onClose={() => setSettingsOpen(false)} />}
    </div>
  )
}
