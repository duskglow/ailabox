import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useRef, useState } from 'react'
import { api, readCookie, unwrap } from '../api/client'
import type { components } from '../api/schema'
import { shortDate } from '../lib/format'
import { groupFingerprint, refreshPgp, usePgpKeys, usePgpSettings } from '../lib/pgp'
import { SmimeSettings } from './SmimeSettings'

type Key = components['schemas']['KeyOut']

const SOURCE: Record<string, string> = {
  generated: 'Made in Ailabox',
  imported: 'Imported',
  autocrypt: 'From their mail (Autocrypt)',
  wkd: 'From their domain (WKD)',
}

/** OpenPGP keys, S/MIME certificates, and sending preferences. */
export function EncryptionSettings() {
  return (
    <>
      <MyKeys />
      <ImportKey />
      <OtherKeys />
      <SmimeSettings />
      <Preferences />
    </>
  )
}

function MyKeys() {
  const qc = useQueryClient()
  const keys = usePgpKeys()
  const identities = useQuery({
    queryKey: ['identities'],
    queryFn: async () => unwrap(await api.GET('/api/v1/identities')),
  })
  const own = keys.data?.own ?? []
  const covered = new Set(own.filter((k) => !k.expired).flatMap((k) => k.emails))
  const uncovered = [...new Set((identities.data ?? []).map((i) => i.email.toLowerCase()))].filter(
    (e) => !covered.has(e),
  )
  const [email, setEmail] = useState('')
  const chosen = email || uncovered[0] || ''
  const generate = useMutation({
    mutationFn: async () => unwrap(await api.POST('/api/v1/pgp/keys/generate', { body: { email: chosen } })),
    onSuccess: () => refreshPgp(qc),
  })
  return (
    <section className="settings-section">
      <h3>Your OpenPGP keys</h3>
      <p className="muted small">
        Your key signs your mail and lets people send you encrypted mail. Ailabox keeps it on
        your server, encrypted, so it can read and sign for you on any device.
      </p>
      {own.length === 0 && <p className="small">You have no key yet.</p>}
      {own.map((k) => (
        <OwnKey key={k.fingerprint} k={k} />
      ))}
      {uncovered.length > 0 && (
        <div className="inline-fields key-generate">
          <span className="small">Make a key for</span>
          <select value={chosen} onChange={(e) => setEmail(e.target.value)} aria-label="Address for the new key">
            {uncovered.map((e) => (
              <option key={e} value={e}>
                {e}
              </option>
            ))}
          </select>
          <button className="primary" disabled={generate.isPending || !chosen} onClick={() => generate.mutate()}>
            {generate.isPending ? 'Making…' : 'Make key'}
          </button>
          {generate.error && <span className="error small">{generate.error.message}</span>}
        </div>
      )}
    </section>
  )
}

async function downloadSecret(fingerprint: string, password: string): Promise<void> {
  const response = await fetch(`/api/v1/pgp/keys/${fingerprint}/secret`, {
    method: 'POST',
    credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': readCookie('ailabox_csrf') },
    body: JSON.stringify({ password }),
  })
  if (!response.ok) {
    throw new Error(response.status === 403 ? 'Wrong password.' : `Export failed (${response.status}).`)
  }
  const blob = await response.blob()
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = `${fingerprint.slice(-16)}-secret.asc`
  a.click()
  URL.revokeObjectURL(url)
}

function OwnKey({ k }: { k: Key }) {
  const qc = useQueryClient()
  const [exporting, setExporting] = useState(false)
  const [password, setPassword] = useState('')
  const exportSecret = useMutation({
    mutationFn: () => downloadSecret(k.fingerprint, password),
    onSuccess: () => {
      setExporting(false)
      setPassword('')
    },
  })
  const remove = useMutation({
    mutationFn: async () =>
      unwrap(await api.DELETE('/api/v1/pgp/keys/{fingerprint}', { params: { path: { fingerprint: k.fingerprint } } })),
    onSuccess: () => refreshPgp(qc),
  })
  return (
    <div className="key-card">
      <div className="key-main">
        <strong>{k.emails.join(', ') || k.user_ids[0]}</strong>
        <code className="fingerprint">{groupFingerprint(k.fingerprint)}</code>
        <span className="muted small">
          {SOURCE[k.source] ?? k.source} · added {shortDate(k.created_at)}
          {k.expires_at && (k.expired ? ' · expired' : ` · expires ${shortDate(k.expires_at)}`)}
        </span>
      </div>
      <div className="inline-fields key-actions">
        <a className="link small" href={`/api/v1/pgp/keys/${k.fingerprint}/public`} download>
          Public key
        </a>
        {exporting ? (
          <form
            className="inline-fields"
            onSubmit={(e) => {
              e.preventDefault()
              exportSecret.mutate()
            }}
          >
            <input
              type="password"
              placeholder="Your Ailabox password"
              aria-label="Your Ailabox password"
              autoComplete="current-password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              autoFocus
            />
            <button type="submit" disabled={!password || exportSecret.isPending}>
              Download secret key
            </button>
            <button type="button" className="link small" onClick={() => setExporting(false)}>
              Cancel
            </button>
          </form>
        ) : (
          <button className="link small" onClick={() => setExporting(true)} title="To use this key in another app">
            Export secret key…
          </button>
        )}
        <button
          className="link small danger"
          disabled={remove.isPending}
          onClick={() =>
            window.confirm(
              'Delete this key? Mail encrypted to it can no longer be read here, unless you import it again.',
            ) && remove.mutate()
          }
        >
          Delete
        </button>
        {(exportSecret.error ?? remove.error) && (
          <span className="error small">{(exportSecret.error ?? remove.error)?.message}</span>
        )}
      </div>
    </div>
  )
}

function ImportKey() {
  const qc = useQueryClient()
  const [text, setText] = useState('')
  const [passphrase, setPassphrase] = useState('')
  const [notice, setNotice] = useState('')
  const file = useRef<HTMLInputElement>(null)
  const secret = text.includes('PRIVATE KEY BLOCK')
  const save = useMutation({
    mutationFn: async () =>
      unwrap(await api.POST('/api/v1/pgp/keys/import', { body: { key: text, passphrase: passphrase || null } })),
    onSuccess: (keys) => {
      setText('')
      setPassphrase('')
      setNotice(
        keys.length === 1
          ? `Added ${keys[0].own ? 'your key' : 'a key'} for ${keys[0].emails.join(', ') || keys[0].user_ids[0]}.`
          : `Added ${keys.length} keys.`,
      )
      refreshPgp(qc)
    },
  })
  return (
    <section className="settings-section">
      <h3>Import a key</h3>
      <p className="muted small">
        Paste someone's public key, or your own secret key from another app (an armored
        <code> .asc</code> file).
      </p>
      <form
        className="key-import"
        onSubmit={(e) => {
          e.preventDefault()
          setNotice('')
          save.mutate()
        }}
      >
        <textarea
          rows={4}
          value={text}
          onChange={(e) => setText(e.target.value)}
          placeholder="-----BEGIN PGP PUBLIC KEY BLOCK-----"
          aria-label="Key to import"
          spellCheck={false}
        />
        <div className="inline-fields">
          <button type="button" className="link small" onClick={() => file.current?.click()}>
            Choose a file…
          </button>
          <input
            ref={file}
            type="file"
            accept=".asc,.gpg,.pgp,.key,application/pgp-keys,text/plain"
            hidden
            onChange={async (e) => {
              const f = e.target.files?.[0]
              if (f) setText(await f.text())
              e.target.value = ''
            }}
          />
          {secret && (
            <input
              type="password"
              placeholder="Key passphrase, if it has one"
              aria-label="Key passphrase"
              autoComplete="off"
              value={passphrase}
              onChange={(e) => setPassphrase(e.target.value)}
            />
          )}
          <button type="submit" disabled={!text.trim() || save.isPending}>
            Import
          </button>
          {save.error && <span className="error small">{save.error.message}</span>}
          {notice && <span className="small">{notice}</span>}
        </div>
        {secret && (
          <p className="muted small">
            Ailabox keeps the key and its passphrase encrypted on your server, so it can use the
            key without asking.
          </p>
        )}
      </form>
    </section>
  )
}

function OtherKeys() {
  const qc = useQueryClient()
  const keys = usePgpKeys()
  const [email, setEmail] = useState('')
  const [notice, setNotice] = useState('')
  const lookup = useMutation({
    mutationFn: async () => unwrap(await api.POST('/api/v1/pgp/keys/lookup', { body: { email: email.trim() } })),
    onSuccess: (k) => {
      setNotice(k ? `Found a key for ${email.trim()}.` : `${email.trim()}'s domain doesn't publish a key.`)
      if (k) setEmail('')
      refreshPgp(qc)
    },
  })
  const remove = useMutation({
    mutationFn: async (fingerprint: string) =>
      unwrap(await api.DELETE('/api/v1/pgp/keys/{fingerprint}', { params: { path: { fingerprint } } })),
    onSuccess: () => refreshPgp(qc),
  })
  const others = keys.data?.others ?? []
  return (
    <section className="settings-section">
      <h3>Other people's OpenPGP keys</h3>
      <p className="muted small">
        Ailabox learns keys from mail that carries them (Autocrypt), and can ask a person's
        domain for theirs (Web Key Directory). Check a fingerprint with its owner before
        trusting it for something sensitive.
      </p>
      <form
        className="inline-fields"
        onSubmit={(e) => {
          e.preventDefault()
          setNotice('')
          if (email.trim()) lookup.mutate()
        }}
      >
        <input
          type="email"
          placeholder="name@example.com"
          aria-label="Address to look up"
          value={email}
          onChange={(e) => setEmail(e.target.value)}
        />
        <button type="submit" disabled={!email.trim() || lookup.isPending}>
          {lookup.isPending ? 'Looking…' : 'Find key'}
        </button>
        {lookup.error && <span className="error small">{lookup.error.message}</span>}
        {notice && <span className="small">{notice}</span>}
      </form>
      {others.length > 0 && (
        <table className="key-table">
          <thead>
            <tr>
              <th>Address</th>
              <th>Fingerprint</th>
              <th>From</th>
              <th />
            </tr>
          </thead>
          <tbody>
            {others.map((k) => (
              <tr key={k.fingerprint} className={k.expired ? 'muted' : undefined}>
                <td>
                  {k.emails.join(', ') || k.user_ids[0]}
                  {k.expired && <span className="badge rsvp declined">Expired</span>}
                </td>
                <td>
                  <code className="fingerprint small" title={groupFingerprint(k.fingerprint)}>
                    {groupFingerprint(k.fingerprint.slice(-16))}
                  </code>
                </td>
                <td className="small muted">{SOURCE[k.source] ?? k.source}</td>
                <td>
                  <button
                    className="link small danger"
                    disabled={remove.isPending}
                    onClick={() => remove.mutate(k.fingerprint)}
                    aria-label={`Remove the key for ${k.emails.join(', ')}`}
                  >
                    Remove
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </section>
  )
}

function Preferences() {
  const qc = useQueryClient()
  const settings = usePgpSettings()
  const save = useMutation({
    mutationFn: async (body: components['schemas']['PgpSettings']) =>
      unwrap(await api.PUT('/api/v1/pgp/settings', { body })),
    onSuccess: () => refreshPgp(qc),
  })
  if (!settings.data) return null
  const s = settings.data
  return (
    <section className="settings-section">
      <h3>Sending</h3>
      <label className="check-row small">
        <input
          type="checkbox"
          checked={s.sign_by_default}
          onChange={(e) => save.mutate({ ...s, sign_by_default: e.target.checked })}
        />{' '}
        Sign messages by default (when you have a key for the address)
      </label>
      <label className="check-row small">
        <input
          type="checkbox"
          checked={s.autocrypt}
          onChange={(e) => save.mutate({ ...s, autocrypt: e.target.checked })}
        />{' '}
        Attach my public key to outgoing mail (Autocrypt), so people can write to me encrypted
      </label>
      {save.error && <p className="error small">{save.error.message}</p>}
    </section>
  )
}
