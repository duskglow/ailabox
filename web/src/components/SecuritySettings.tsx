import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import QRCode from 'qrcode'
import { lazy, Suspense, useEffect, useState } from 'react'
import { api, unwrap, type User } from '../api/client'
import { AddressSettings } from './AddressSettings'
import { AISettings } from './AISettings'
import { DomainSettings } from './DomainSettings'
import { EncryptionSettings } from './EncryptionSettings'
import { IdentitySettings } from './IdentitySettings'
import { ImportSettings } from './ImportSettings'
import { LabelSuggestionSettings } from './LabelSuggestionSettings'
import { NotificationSettings } from './NotificationSettings'
import { SendingSettings } from './SendingSettings'
import { TranslationSettings } from './TranslationSettings'
import type { SettingsTab } from '../lib/settingsTabs'

// Administrators only, and rarely opened: loaded when the tab is.
const MailServerSettings = lazy(() =>
  import('./MailServerSettings').then((m) => ({ default: m.MailServerSettings })),
)

const TABS: { id: SettingsTab; label: string; admin?: boolean }[] = [
  { id: 'mail', label: 'Mail' },
  { id: 'addresses', label: 'Addresses' },
  { id: 'encryption', label: 'Encryption' },
  { id: 'domains', label: 'Domains', admin: true },
  { id: 'import', label: 'Import', admin: true },
  { id: 'ai', label: 'AI', admin: true },
  { id: 'translation', label: 'Translation', admin: true },
  { id: 'server', label: 'Mail server', admin: true },
  { id: 'security', label: 'Security' },
]

export function SecuritySettings({
  user,
  tab,
  onTab,
  onClose,
}: {
  user: User
  tab: SettingsTab
  onTab: (tab: SettingsTab) => void
  onClose: () => void
}) {
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => e.key === 'Escape' && onClose()
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [onClose])
  const tabs = TABS.filter((t) => !t.admin || user.is_admin)

  return (
    <div className="overlay" onMouseDown={onClose}>
      <div
        className="dialog settings-dialog"
        role="dialog"
        aria-modal="true"
        aria-labelledby="security-title"
        onMouseDown={(e) => e.stopPropagation()}
      >
        <header className="dialog-head">
          <h2 id="security-title">Settings</h2>
          <button className="link" onClick={onClose} aria-label="Close">
            Close
          </button>
        </header>
        <div className="tabs" role="tablist" aria-label="Settings sections">
          {tabs.map((t) => (
            <button
              key={t.id}
              role="tab"
              aria-selected={tab === t.id}
              className={tab === t.id ? 'tab active' : 'tab'}
              onClick={() => onTab(t.id)}
            >
              {t.label}
            </button>
          ))}
        </div>
        <div role="tabpanel">
          {tab === 'mail' && (
            <>
              <IdentitySettings />
              <SendingSettings />
              <NotificationSettings />
              <LabelSuggestionSettings />
            </>
          )}
          {tab === 'addresses' && <AddressSettings isAdmin={user.is_admin} />}
          {tab === 'encryption' && <EncryptionSettings />}
          {tab === 'ai' && <AISettings />}
          {tab === 'translation' && <TranslationSettings />}
          {tab === 'domains' && user.is_admin && <DomainSettings />}
          {tab === 'import' && user.is_admin && <ImportSettings />}
          {tab === 'server' && user.is_admin && (
            <Suspense fallback={<p className="muted">Loading…</p>}>
              <MailServerSettings />
            </Suspense>
          )}
          {tab === 'security' && (
            <>
              <TwoFactor user={user} />
              <ApiTokens />
            </>
          )}
        </div>
      </div>
    </div>
  )
}

function TwoFactor({ user }: { user: User }) {
  const qc = useQueryClient()
  const [secret, setSecret] = useState<{ secret: string; qr: string } | null>(null)
  const [code, setCode] = useState('')
  const [password, setPassword] = useState('')

  const start = useMutation({
    mutationFn: async () => unwrap(await api.POST('/api/v1/auth/totp/setup')),
    onSuccess: async (data) =>
      setSecret({ secret: data.secret, qr: await QRCode.toDataURL(data.otpauth_uri, { margin: 1 }) }),
  })
  const enable = useMutation({
    mutationFn: async () => unwrap(await api.POST('/api/v1/auth/totp/enable', { body: { code } })),
    onSuccess: (u) => {
      qc.setQueryData(['me'], u)
      setSecret(null)
      setCode('')
    },
  })
  const disable = useMutation({
    mutationFn: async () =>
      unwrap(await api.POST('/api/v1/auth/totp/disable', { body: { code, password } })),
    onSuccess: (u) => {
      qc.setQueryData(['me'], u)
      setCode('')
      setPassword('')
    },
  })

  const error = start.error ?? enable.error ?? disable.error

  return (
    <section className="settings-section">
      <h3>Two-factor authentication</h3>
      {user.totp_enabled ? (
        <form
          onSubmit={(e) => {
            e.preventDefault()
            disable.mutate()
          }}
        >
          <p>
            <span className="badge ok">On</span> Sign-in asks for a code from your authenticator
            app.
          </p>
          <div className="inline-fields">
            <input
              type="password"
              placeholder="Password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              autoComplete="current-password"
              required
            />
            <input
              placeholder="Code"
              value={code}
              onChange={(e) => setCode(e.target.value)}
              inputMode="numeric"
              autoComplete="one-time-code"
              required
            />
            <button type="submit" disabled={disable.isPending}>
              Turn off
            </button>
          </div>
        </form>
      ) : secret ? (
        <form
          onSubmit={(e) => {
            e.preventDefault()
            enable.mutate()
          }}
        >
          <p>Scan this with your authenticator app, then enter the code it shows.</p>
          <img className="qr" src={secret.qr} alt="Two-factor QR code" width={176} height={176} />
          <p className="muted small">
            Or enter this key: <code>{secret.secret}</code>
          </p>
          <div className="inline-fields">
            <input
              placeholder="6-digit code"
              value={code}
              onChange={(e) => setCode(e.target.value)}
              inputMode="numeric"
              autoComplete="one-time-code"
              autoFocus
              required
            />
            <button type="submit" className="primary" disabled={enable.isPending}>
              Turn on
            </button>
          </div>
        </form>
      ) : (
        <>
          <p className="muted">Off. Add a code from an authenticator app to every sign-in.</p>
          <button onClick={() => start.mutate()} disabled={start.isPending}>
            Set up two-factor
          </button>
        </>
      )}
      {error && (
        <p className="error" role="alert">
          {error.message}
        </p>
      )}
    </section>
  )
}

function ApiTokens() {
  const qc = useQueryClient()
  const [name, setName] = useState('')
  const [created, setCreated] = useState<string | null>(null)

  const tokens = useQuery({
    queryKey: ['tokens'],
    queryFn: async () => unwrap(await api.GET('/api/v1/tokens')),
  })
  const create = useMutation({
    mutationFn: async () =>
      unwrap(await api.POST('/api/v1/tokens', { body: { name, scopes: ['*'] } })),
    onSuccess: (t) => {
      setCreated(t.token)
      setName('')
      qc.invalidateQueries({ queryKey: ['tokens'] })
    },
  })
  const revoke = useMutation({
    mutationFn: async (id: string) =>
      unwrap(await api.DELETE('/api/v1/tokens/{token_id}', { params: { path: { token_id: id } } })),
    onSuccess: () => qc.invalidateQueries({ queryKey: ['tokens'] }),
  })

  return (
    <section className="settings-section">
      <h3>API tokens</h3>
      <p className="muted">For scripts and other apps. A token can do anything you can.</p>
      {created && (
        <div className="notice" role="status">
          <p>Copy this token now. It won't be shown again.</p>
          <code className="token">{created}</code>
          <button className="link" onClick={() => setCreated(null)}>
            Done
          </button>
        </div>
      )}
      <form
        className="inline-fields"
        onSubmit={(e) => {
          e.preventDefault()
          create.mutate()
        }}
      >
        <input
          placeholder="Token name, e.g. backup script"
          value={name}
          onChange={(e) => setName(e.target.value)}
          required
        />
        <button type="submit" disabled={create.isPending}>
          Create token
        </button>
      </form>
      {create.error && <p className="error">{create.error.message}</p>}
      <ul className="token-list">
        {tokens.data?.map((t) => (
          <li key={t.id}>
            <div>
              <strong>{t.name}</strong> <code className="muted">{t.prefix}…</code>
              <div className="muted small">
                Created {new Date(t.created_at).toLocaleDateString()}
                {t.last_used_at
                  ? ` · last used ${new Date(t.last_used_at).toLocaleDateString()}`
                  : ' · never used'}
              </div>
            </div>
            <button className="danger" onClick={() => revoke.mutate(t.id)}>
              Revoke
            </button>
          </li>
        ))}
        {tokens.data?.length === 0 && <li className="muted">No tokens yet.</li>}
      </ul>
    </section>
  )
}
