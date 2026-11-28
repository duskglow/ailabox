import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import { api, unwrap } from '../api/client'
import type { components } from '../api/schema'

type Relay = components['schemas']['RelayOut']

/** Common relay services. Values from each provider's documentation; check them there. */
const PROVIDERS = [
  {
    id: 'cloudflare',
    name: 'Cloudflare Email Service',
    host: 'smtp.mx.cloudflare.net',
    port: 465,
    tls: true,
    username: 'api_token',
    // Cloudflare's sending records live on cf-bounce.<your domain>; your own SPF record needs nothing.
    spf: '',
    help: 'Onboard your domain under Email Sending first. The user name is the word api_token; the password is a Cloudflare API token with the "Email Sending: Edit" permission.',
  },
  {
    id: 'ses',
    name: 'Amazon SES',
    host: 'email-smtp.us-east-1.amazonaws.com',
    port: 587,
    tls: false,
    spf: 'include:amazonses.com',
    help: 'Replace us-east-1 with your SES region. Use SMTP credentials made in the SES console (SMTP settings), not your AWS access keys, and verify your domain in SES first.',
  },
  {
    id: 'smtp2go',
    name: 'SMTP2GO',
    host: 'mail.smtp2go.com',
    port: 587,
    tls: false,
    spf: 'include:spf.smtp2go.com',
    help: 'Use an SMTP user from your SMTP2GO account, not your login, and verify your domain there first.',
  },
  {
    id: 'forwardemail',
    name: 'Forward Email',
    host: 'smtp.forwardemail.net',
    port: 465,
    tls: true,
    spf: 'include:spf.forwardemail.net',
    help: 'Use an alias address and the password Forward Email generates for it.',
  },
  { id: 'other', name: 'Another provider', host: '', port: 587, tls: false, spf: '', help: '' },
] as const satisfies readonly {
  id: string
  name: string
  host: string
  port: number
  tls: boolean
  username?: string
  spf: string
  help: string
}[]

type Form = { host: string; port: number; tls: boolean; username: string; password: string; spf: string }

function providerFor(host: string): string {
  if (!host) return 'cloudflare'
  if (host.endsWith('.amazonaws.com')) return 'ses'
  return PROVIDERS.find((p) => p.host && p.host === host)?.id ?? 'other'
}

/** Sending outgoing mail through a relay service, set up in Stalwart for you. */
export function RelaySettings() {
  const qc = useQueryClient()
  const relay = useQuery({
    queryKey: ['relay'],
    queryFn: async () => unwrap(await api.GET('/api/v1/admin/relay')),
  })
  if (!relay.data) return null
  return <RelayForm key={relay.data.host + relay.data.port} relay={relay.data} onChange={() => {
    void qc.invalidateQueries({ queryKey: ['relay'] })
    void qc.invalidateQueries({ queryKey: ['domains'] })
  }} />
}

function RelayForm({ relay, onChange }: { relay: Relay; onChange: () => void }) {
  const [provider, setProvider] = useState(providerFor(relay.host))
  const preset = PROVIDERS.find((p) => p.id === provider) ?? PROVIDERS[PROVIDERS.length - 1]
  const [form, setForm] = useState<Form>(() =>
    relay.configured
      ? { host: relay.host, port: relay.port, tls: relay.implicit_tls, username: relay.username, password: '', spf: relay.spf }
      : {
          host: preset.host,
          port: preset.port,
          tls: preset.tls,
          username: 'username' in preset ? preset.username : '',
          password: '',
          spf: preset.spf,
        },
  )
  const [result, setResult] = useState<{ ok: boolean; message: string } | null>(null)
  const [editing, setEditing] = useState(!relay.configured)

  const set = <K extends keyof Form>(k: K, v: Form[K]) => {
    setResult(null)
    setForm((f) => ({ ...f, [k]: v }))
  }
  const choose = (id: string) => {
    setProvider(id)
    setResult(null)
    const p = PROVIDERS.find((x) => x.id === id)
    if (p && p.id !== 'other')
      setForm((f) => ({
        ...f,
        host: p.host,
        port: p.port,
        tls: p.tls,
        spf: p.spf,
        username: 'username' in p ? p.username : f.username === 'api_token' ? '' : f.username,
      }))
  }
  const keepPassword = relay.has_password && form.password === ''

  const save = useMutation({
    mutationFn: async () =>
      unwrap(
        await api.PUT('/api/v1/admin/relay', {
          body: {
            host: form.host,
            port: form.port,
            implicit_tls: form.tls,
            username: form.username,
            password: keepPassword ? null : form.password,
            spf: form.spf,
          },
        }),
      ),
    onSuccess: () => {
      setEditing(false)
      onChange()
    },
  })
  const check = useMutation({
    mutationFn: async () =>
      unwrap(
        await api.POST('/api/v1/admin/relay/check', {
          body: { host: form.host, port: form.port, implicit_tls: form.tls, username: form.username, password: form.password },
        }),
      ),
    onSuccess: (r) => {
      setResult(r)
      if (r.ok) save.mutate()
    },
  })
  const stop = useMutation({
    mutationFn: async () => unwrap(await api.DELETE('/api/v1/admin/relay')),
    onSuccess: onChange,
  })
  const busy = save.isPending || check.isPending || stop.isPending
  const error = save.error ?? stop.error ?? check.error

  return (
    <section className="settings-section">
      <h3>Sending through a relay</h3>
      {relay.active && !editing ? (
        <>
          <p className="small">
            Outgoing mail goes through <strong>{relay.host}</strong>
            {relay.username && (
              <>
                {' '}
                as <strong>{relay.username}</strong>
              </>
            )}
            . Mail between your own addresses stays on your server.
          </p>
          {relay.spf && (
            <p className="muted small">
              Your domains' SPF records below include <code>{relay.spf}</code>, so receivers accept mail
              the relay sends for you. Publish the updated record at your DNS provider and check it.
            </p>
          )}
          <div className="inline-fields">
            <button onClick={() => setEditing(true)}>Change</button>
            <button
              className="link small danger"
              disabled={busy}
              onClick={() =>
                window.confirm('Stop using the relay? Your server will deliver outgoing mail itself again.') &&
                stop.mutate()
              }
            >
              Stop using the relay
            </button>
          </div>
        </>
      ) : (
        <>
          <p className="muted small">
            Many home and cloud connections can't send mail directly: the port is blocked, or other servers
            distrust the address. A relay service sends it for you. Your mail is still signed with your own
            domain's key, so it's still recognisably yours.
          </p>
          <form
            className="relay-form"
            onSubmit={(e) => {
              e.preventDefault()
              setResult(null)
              if (keepPassword) save.mutate()
              else check.mutate()
            }}
          >
            <label className="field">
              <span>Provider</span>
              <select value={provider} onChange={(e) => choose(e.target.value)}>
                {PROVIDERS.map((p) => (
                  <option key={p.id} value={p.id}>
                    {p.name}
                  </option>
                ))}
              </select>
              {preset.help && <small className="muted">{preset.help}</small>}
            </label>
            <div className="relay-grid">
              <label className="field">
                <span>Server</span>
                <input value={form.host} onChange={(e) => set('host', e.target.value)} placeholder="smtp.relay.example" required />
              </label>
              <label className="field">
                <span>Port</span>
                <input
                  type="number"
                  min={1}
                  max={65535}
                  value={form.port}
                  onChange={(e) => set('port', Number(e.target.value))}
                  required
                />
              </label>
            </div>
            <label className="check-row small">
              <input type="checkbox" checked={form.tls} onChange={(e) => set('tls', e.target.checked)} /> Encrypted
              from the start (usually port 465). Off: the connection is encrypted with STARTTLS (usually port 587).
            </label>
            <div className="relay-grid">
              <label className="field">
                <span>User name</span>
                <input value={form.username} onChange={(e) => set('username', e.target.value)} autoComplete="off" />
              </label>
              <label className="field">
                <span>Password</span>
                <input
                  type="password"
                  value={form.password}
                  onChange={(e) => set('password', e.target.value)}
                  placeholder={relay.has_password ? 'Unchanged' : ''}
                  autoComplete="new-password"
                />
              </label>
            </div>
            <label className="field">
              <span>SPF entry for the relay</span>
              <input value={form.spf} onChange={(e) => set('spf', e.target.value)} placeholder="include:spf.relay.example" />
              <small className="muted">
                From the provider's setup guide. Ailabox adds it to your domains' SPF records.
              </small>
            </label>
            {result && <p className={result.ok ? 'notice small' : 'error small'}>{result.message}</p>}
            {error && <p className="error small">{error.message}</p>}
            <div className="inline-fields">
              <button type="submit" className="primary" disabled={busy}>
                {check.isPending ? 'Checking…' : keepPassword ? 'Save' : 'Check and save'}
              </button>
              {result && !result.ok && (
                <button type="button" disabled={busy} onClick={() => save.mutate()}>
                  Save anyway
                </button>
              )}
              {relay.configured && (
                <button type="button" className="link small" onClick={() => setEditing(false)}>
                  Cancel
                </button>
              )}
            </div>
            <p className="muted small">
              The check signs in to the relay without sending anything. The password is kept by your mail
              server, not by Ailabox.
            </p>
          </form>
        </>
      )}
    </section>
  )
}
