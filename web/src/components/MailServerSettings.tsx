import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import { api, unwrap } from '../api/client'
import type { components } from '../api/schema'

type Problem = components['schemas']['ProblemOut']
type TestResult = components['schemas']['TestResultOut']
type IpEntry = components['schemas']['IpEntryOut']
type BanRules = components['schemas']['BanRules']
type Listener = components['schemas']['ListenerOut']
type LogEntry = components['schemas']['LogEntryOut']

const HOUR = 3_600_000
const DAY = 24 * HOUR

const REASONS: Record<string, string> = {
  authFailure: 'failed sign-ins',
  rcptToFailure: 'rejected recipients',
  loitering: 'idle sessions',
  portScanning: 'port scanning',
  manual: 'blocked by hand',
}

function when(iso: string | null | undefined): string {
  if (!iso) return ''
  const d = new Date(iso)
  return Number.isNaN(d.getTime()) ? iso : d.toLocaleString()
}

/** Administration → Mail server: problems, port tests, relay trust, bans and Stalwart's log. */
export function MailServerSettings() {
  const [logIp, setLogIp] = useState('')
  return (
    <>
      <Problems />
      <MailFlow />
      <ConnectionTest />
      <RelayTrust />
      <Blocked onShowLog={setLogIp} />
      <Allowed />
      <OwnSystems />
      <BanRulesForm />
      <ServerLog ip={logIp} onIp={setLogIp} />
    </>
  )
}

function useInvalidate() {
  const qc = useQueryClient()
  return () => {
    for (const key of ['mailserver-status', 'mailserver-blocked', 'mailserver-allowed', 'mailserver-listeners'])
      void qc.invalidateQueries({ queryKey: [key] })
  }
}

function Problems() {
  const invalidate = useInvalidate()
  const status = useQuery({
    queryKey: ['mailserver-status', 'fresh'],
    queryFn: async () => unwrap(await api.GET('/api/v1/admin/mailserver/status', { params: { query: { fresh: true } } })),
  })
  const unblock = useMutation({
    mutationFn: async (ids: string[]) =>
      unwrap(await api.POST('/api/v1/admin/mailserver/blocked/remove', { body: { ids } })),
    onSuccess: invalidate,
  })
  const submission = useMutation({
    mutationFn: async () => unwrap(await api.POST('/api/v1/admin/mailserver/listeners/submission')),
    onSuccess: invalidate,
  })
  if (status.isPending) return <p className="muted">Checking the mail server…</p>
  if (status.error) return <p className="error small">{String(status.error)}</p>
  const problems = status.data.problems
  return (
    <section className="settings-section">
      <h3>Mail server</h3>
      {problems.length === 0 ? (
        <p className="small">
          <span className="badge ok">OK</span> No problems found. Stalwart answers, isn't blocking any internal address, and
          its log is readable.
        </p>
      ) : (
        <ul className="server-problems">
          {problems.map((p, i) => (
            <li key={i} className="notice small" role="alert">
              <p>{p.message}</p>
              <ProblemFix
                problem={p}
                busy={unblock.isPending || submission.isPending}
                onUnblock={() => unblock.mutate(p.ids)}
                onSubmission={() => submission.mutate()}
              />
            </li>
          ))}
        </ul>
      )}
      {submission.isSuccess && (
        <p className="notice small">Added. Stalwart opens port 587 when it next starts: docker compose restart stalwart.</p>
      )}
      {(unblock.error || submission.error) && <p className="error small">{String(unblock.error ?? submission.error)}</p>}
    </section>
  )
}

function ProblemFix({
  problem,
  busy,
  onUnblock,
  onSubmission,
}: {
  problem: Problem
  busy: boolean
  onUnblock: () => void
  onSubmission: () => void
}) {
  if (problem.code === 'blocked_internal')
    return (
      <button className="primary" disabled={busy} onClick={onUnblock}>
        Unblock {problem.address}
      </button>
    )
  if (problem.code === 'no_submission')
    return (
      <button disabled={busy} onClick={onSubmission}>
        Add port 587
      </button>
    )
  if (problem.code === 'relayed_without_proxy')
    return <p className="muted small">Set it up under “Relay in front” below, after turning on the relay's PROXY header.</p>
  return null
}

/** "5 minutes ago", "3 hours ago", "2 days ago". */
function ago(iso: string | null | undefined, now: number): string {
  if (!iso) return 'never'
  const ms = now - new Date(iso).getTime()
  if (Number.isNaN(ms)) return iso
  if (ms < 2 * 60_000) return 'just now'
  if (ms < 2 * HOUR) return `${Math.round(ms / 60_000)} minutes ago`
  if (ms < 2 * DAY) return `${Math.round(ms / HOUR)} hours ago`
  if (ms < 60 * DAY) return `${Math.round(ms / DAY)} days ago`
  return new Date(iso).toLocaleDateString()
}

const ROLES: Record<string, string> = { embedding: 'Embedding model', language: 'Language model' }

/** Is mail arriving, is Ailabox keeping up, and do the AI models answer? */
function MailFlow() {
  const q = useQuery({
    queryKey: ['mailserver-health'],
    queryFn: async () =>
      unwrap(await api.GET('/api/v1/admin/mailserver/health', { params: { query: { fresh: true } } })),
    refetchInterval: 60_000,
  })
  if (q.isPending) return <p className="muted">Checking mail flow…</p>
  if (q.error) return <p className="error small">{String(q.error)}</p>
  const h = q.data
  const now = new Date(h.checked_at).getTime()
  const quietMs = h.quiet_hours * HOUR
  return (
    <section className="settings-section mail-flow">
      <h3>Mail flow</h3>
      <p className="muted small">
        Checked {when(h.checked_at)}.{' '}
        <button className="link" disabled={q.isFetching} onClick={() => void q.refetch()}>
          {q.isFetching ? 'Checking…' : 'Check again'}
        </button>
      </p>
      <table className="dns-records">
        <thead>
          <tr>
            <th>Mailbox</th>
            <th>Newest mail in Stalwart</th>
            <th>Ailabox</th>
          </tr>
        </thead>
        <tbody>
          {h.accounts.map((a) => {
            const received = a.newest_received ? new Date(a.newest_received).getTime() : null
            const quiet = quietMs > 0 && received !== null && now - received > quietMs
            const behind =
              received !== null &&
              (a.newest_synced === null || received - new Date(a.newest_synced).getTime() > 10 * 60_000)
            return (
              <tr key={a.name}>
                <td>{a.name}</td>
                <td title={when(a.newest_received)}>
                  {a.error ? (
                    <span className="error">{a.error}</span>
                  ) : (
                    <>
                      {quiet && <span className="badge warn">Quiet</span>} {ago(a.newest_received, now)}
                    </>
                  )}
                </td>
                <td title={when(a.newest_synced)}>
                  {behind ? (
                    <>
                      <span className="badge warn">Behind</span> has mail up to {ago(a.newest_synced, now)}
                    </>
                  ) : (
                    <span className="badge ok">In step</span>
                  )}
                </td>
              </tr>
            )
          })}
        </tbody>
      </table>

      <QuietHours key={h.quiet_hours} hours={h.quiet_hours} saved={h.quiet_hours_saved} />

      <h4>AI models</h4>
      {h.services.length === 0 ? (
        <p className="muted small">No AI models are set up (Administration → AI).</p>
      ) : (
        <ul className="flow-services">
          {h.services.map((s) => (
            <li key={s.role} className="small">
              {s.reachable === true && <span className="badge ok">Answers</span>}
              {s.reachable === false && <span className="badge warn">Unreachable</span>}
              {s.reachable === null && <span className="badge">Not checked</span>}{' '}
              <strong>{ROLES[s.role] ?? s.role}</strong> {s.model && <code>{s.model}</code>}{' '}
              <span className="muted">{s.message}</span>
            </li>
          ))}
        </ul>
      )}

      <h4>Waiting to be processed</h4>
      <table className="dns-records">
        <thead>
          <tr>
            <th>Step</th>
            <th>Messages waiting</th>
            <th>Oldest arrived</th>
          </tr>
        </thead>
        <tbody>
          {h.queues.map((w) => (
            <tr key={w.key}>
              <td>{w.label}</td>
              <td>{w.waiting.toLocaleString()}</td>
              <td title={when(w.oldest)}>{w.waiting ? ago(w.oldest, now) : ''}</td>
            </tr>
          ))}
        </tbody>
      </table>
      <p className="muted small">
        Work waits while an AI model can't be reached and catches up when it answers. A short queue that comes and goes
        is normal; one that only grows means a step is stuck.
      </p>
    </section>
  )
}

/** How long without mail before administrators are warned. */
function QuietHours({ hours, saved }: { hours: number; saved: boolean }) {
  const qc = useQueryClient()
  const [value, setValue] = useState(String(hours))
  const save = useMutation({
    mutationFn: async (h: number | null) =>
      unwrap(await api.PUT('/api/v1/admin/mailserver/quiet-hours', { body: { hours: h } })),
    onSuccess: (out) => {
      setValue(String(out.quiet_hours))
      qc.setQueryData(['mailserver-health'], out)
      void qc.invalidateQueries({ queryKey: ['mailserver-status'] })
    },
  })
  const n = Number(value)
  const valid = value.trim() !== '' && Number.isInteger(n) && n >= 0 && n <= 720
  return (
    <form
      className="quiet-hours small"
      onSubmit={(e) => {
        e.preventDefault()
        if (valid) save.mutate(n)
      }}
    >
      <label htmlFor="quiet-hours">Warn when no mail has arrived for</label>{' '}
      <input
        id="quiet-hours"
        type="number"
        min={0}
        max={720}
        step={1}
        value={value}
        onChange={(e) => setValue(e.target.value)}
      />{' '}
      hours{' '}
      <button type="submit" disabled={!valid || n === hours || save.isPending}>
        Save
      </button>{' '}
      {saved && (
        <button type="button" className="link" disabled={save.isPending} onClick={() => save.mutate(null)}>
          Use the configuration file's value
        </button>
      )}
      <span className="muted">
        {' '}
        0 never warns.{' '}
        {saved ? 'Set here.' : 'From the configuration file (stalwart.quiet_hours).'}
      </span>
      {save.error && <span className="error"> {String(save.error)}</span>}
    </form>
  )
}

function ConnectionTest() {
  const test = useMutation({
    mutationFn: async () => unwrap(await api.POST('/api/v1/admin/mailserver/test', { body: {} })),
  })
  const rows = new Map<number, { name: string; inside?: TestResult; outside?: TestResult }>()
  for (const r of test.data?.results ?? []) {
    const row = rows.get(r.port) ?? { name: r.name }
    row[r.where] = r
    rows.set(r.port, row)
  }
  return (
    <section className="settings-section">
      <h3>Test connections</h3>
      <p className="muted small">
        Connects to each mail port twice: straight to the mail server, and through your server's public name, the way
        the internet reaches it. Each test greets, switches to encryption and hangs up; it never signs in or sends
        mail. The outside test starts from this server, which some home routers can't loop back, so a failure there
        isn't always a failure for the rest of the internet.
      </p>
      <button className="primary" disabled={test.isPending} onClick={() => test.mutate()}>
        {test.isPending ? 'Testing…' : 'Test all ports'}
      </button>
      {test.error && <p className="error small">{String(test.error)}</p>}
      {test.data && (
        <div className="dns-scroll">
          <table className="dns-records port-tests">
            <thead>
              <tr>
                <th>Port</th>
                <th>Mail server</th>
                <th>Through {test.data.public_host}</th>
              </tr>
            </thead>
            <tbody>
              {[...rows.entries()].map(([port, row]) => (
                <tr key={port}>
                  <td>
                    <strong>{port}</strong>
                    <br />
                    <span className="muted small">{row.name}</span>
                  </td>
                  <td>
                    <TestCell r={row.inside} />
                  </td>
                  <td>
                    <TestCell r={row.outside} />
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  )
}

function TestCell({ r }: { r?: TestResult }) {
  if (!r) return null
  const warn = r.ok && r.message.includes('But Stalwart saw')
  return (
    <div className="small">
      <span className={`dns-status ${r.ok && !warn ? 'ok' : 'missing'}`}>{r.ok ? (warn ? '⚠ ' : '✓ ') : '✗ '}</span>
      {r.message}
      {r.seen_as && <div className="muted">Seen as {r.seen_as}</div>}
      {r.cert_expires && (
        <div className="muted">
          Certificate {r.cert_names.slice(0, 2).join(', ')}, until {new Date(r.cert_expires).toLocaleDateString()}
        </div>
      )}
    </div>
  )
}

function RelayTrust() {
  const invalidate = useInvalidate()
  const q = useQuery({
    queryKey: ['mailserver-listeners'],
    queryFn: async () => unwrap(await api.GET('/api/v1/admin/mailserver/listeners')),
  })
  const [changed, setChanged] = useState(false)
  const save = useMutation({
    mutationFn: async ({ id, networks }: { id: string; networks: string[] }) =>
      unwrap(
        await api.PUT('/api/v1/admin/mailserver/listeners/{listener_id}/proxies', {
          params: { path: { listener_id: id } },
          body: { networks },
        }),
      ),
    onSuccess: () => {
      setChanged(true)
      invalidate()
    },
  })
  const submission = useMutation({
    mutationFn: async () => unwrap(await api.POST('/api/v1/admin/mailserver/listeners/submission')),
    onSuccess: () => {
      setChanged(true)
      invalidate()
    },
  })
  if (!q.data) return null
  const mail = q.data.listeners.filter((l) => l.protocol !== 'http')
  return (
    <section className="settings-section">
      <h3>Relay in front</h3>
      <p className="muted small">
        If mail reaches this server through a relay or proxy (nginx stream, HAProxy, a VPS), the relay opens its own
        connections, so the mail server sees the relay's address instead of the sender's. Make the relay send a PROXY
        header (nginx: <code>proxy_protocol on;</code> in each mail server block) and list the address its connections
        arrive from on each port it forwards. Connections from a listed address must start with that header; others
        mustn't.
      </p>
      <div className="dns-scroll">
        <table className="dns-records">
          <thead>
            <tr>
              <th>Port</th>
              <th>Trusts PROXY headers from</th>
              <th />
            </tr>
          </thead>
          <tbody>
            {mail.map((l) => (
              <ListenerRow
                key={l.id}
                listener={l}
                fallback={q.data.global_trusted_proxies}
                busy={save.isPending}
                onSave={(networks) => save.mutate({ id: l.id, networks })}
              />
            ))}
          </tbody>
        </table>
      </div>
      {!mail.some((l) => l.port === 587) && (
        <p className="small">
          Nothing listens on 587 (sending with STARTTLS).{' '}
          <button className="link small" disabled={submission.isPending} onClick={() => submission.mutate()}>
            Add port 587
          </button>
        </p>
      )}
      {changed && <p className="notice small">{q.data.restart_hint}</p>}
      {(save.error || submission.error) && <p className="error small">{String(save.error ?? submission.error)}</p>}
    </section>
  )
}

function ListenerRow({
  listener,
  fallback,
  busy,
  onSave,
}: {
  listener: Listener
  fallback: string[]
  busy: boolean
  onSave: (networks: string[]) => void
}) {
  const [editing, setEditing] = useState(false)
  const [text, setText] = useState(listener.trusted_proxies.join(', '))
  const shown = listener.trusted_proxies.length ? listener.trusted_proxies : fallback
  return (
    <tr>
      <td>
        <strong>{listener.port}</strong> <span className="muted small">{listener.name}</span>
      </td>
      <td>
        {editing ? (
          <input
            value={text}
            onChange={(e) => setText(e.target.value)}
            placeholder="e.g. 100.64.0.5, 172.18.0.1"
            aria-label={`Trusted relays on port ${listener.port}`}
          />
        ) : shown.length ? (
          <code>{shown.join(', ')}</code>
        ) : (
          <span className="muted small">Nobody</span>
        )}
      </td>
      <td className="row-actions">
        {editing ? (
          <>
            <button
              className="link small"
              disabled={busy}
              onClick={() => {
                onSave(text.split(/[\s,]+/).filter(Boolean))
                setEditing(false)
              }}
            >
              Save
            </button>
            <button className="link small" onClick={() => setEditing(false)}>
              Cancel
            </button>
          </>
        ) : (
          <button className="link small" onClick={() => setEditing(true)}>
            Change
          </button>
        )}
      </td>
    </tr>
  )
}

function AddressForm({
  label,
  busy,
  onAdd,
}: {
  label: string
  busy: boolean
  onAdd: (address: string, hours: number | null) => void
}) {
  const [address, setAddress] = useState('')
  const [hours, setHours] = useState('')
  return (
    <form
      className="inline-fields wrap"
      onSubmit={(e) => {
        e.preventDefault()
        onAdd(address, hours ? Number(hours) : null)
        setAddress('')
      }}
    >
      <input
        value={address}
        onChange={(e) => setAddress(e.target.value)}
        placeholder="203.0.113.9 or 203.0.113.0/24"
        aria-label="Address or network"
        required
      />
      <select value={hours} onChange={(e) => setHours(e.target.value)} aria-label="For how long">
        <option value="">For good</option>
        <option value="1">For an hour</option>
        <option value="24">For a day</option>
        <option value="168">For a week</option>
      </select>
      <button disabled={busy}>{label}</button>
    </form>
  )
}

function IpTable({
  entries,
  empty,
  action,
  busy,
  onRemove,
  onShowLog,
}: {
  entries: IpEntry[]
  empty: string
  action: string
  busy: boolean
  onRemove: (id: string) => void
  onShowLog?: (ip: string) => void
}) {
  if (!entries.length) return <p className="muted small">{empty}</p>
  return (
    <div className="dns-scroll">
      <table className="dns-records">
        <thead>
          <tr>
            <th>Address</th>
            <th>Why</th>
            <th>Since</th>
            <th>Until</th>
            <th />
          </tr>
        </thead>
        <tbody>
          {entries.map((e) => (
            <tr key={e.id}>
              <td>
                <code>{e.address}</code>
                {e.internal && <span className="badge warn">internal</span>}
              </td>
              <td className="small">{REASONS[e.reason ?? ''] ?? e.reason ?? ''}</td>
              <td className="small">{when(e.created_at)}</td>
              <td className="small">{e.expires_at ? when(e.expires_at) : 'For good'}</td>
              <td className="row-actions">
                {onShowLog && !e.address.includes('/') && (
                  <button className="link small" onClick={() => onShowLog(e.address)}>
                    Log
                  </button>
                )}
                <button className="link small" disabled={busy} onClick={() => onRemove(e.id)}>
                  {action}
                </button>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

function Blocked({ onShowLog }: { onShowLog: (ip: string) => void }) {
  const invalidate = useInvalidate()
  const q = useQuery({
    queryKey: ['mailserver-blocked'],
    queryFn: async () => unwrap(await api.GET('/api/v1/admin/mailserver/blocked')),
  })
  const add = useMutation({
    mutationFn: async ({ address, hours }: { address: string; hours: number | null }) =>
      unwrap(await api.POST('/api/v1/admin/mailserver/blocked', { body: { address, hours } })),
    onSuccess: invalidate,
  })
  const remove = useMutation({
    mutationFn: async (id: string) =>
      unwrap(await api.POST('/api/v1/admin/mailserver/blocked/remove', { body: { ids: [id] } })),
    onSuccess: invalidate,
  })
  return (
    <section className="settings-section">
      <h3>Blocked addresses</h3>
      <p className="muted small">
        The mail server refuses every connection from these, on every port, before saying anything. It bans addresses
        by itself under the rules below; you can also block one by hand.
      </p>
      {q.data && (
        <IpTable
          entries={q.data}
          empty="Nothing is blocked."
          action="Unblock"
          busy={remove.isPending}
          onRemove={(id) => remove.mutate(id)}
          onShowLog={onShowLog}
        />
      )}
      <AddressForm label="Block" busy={add.isPending} onAdd={(address, hours) => add.mutate({ address, hours })} />
      {(add.error || remove.error) && <p className="error small">{String(add.error ?? remove.error)}</p>}
    </section>
  )
}

function Allowed() {
  const invalidate = useInvalidate()
  const q = useQuery({
    queryKey: ['mailserver-allowed'],
    queryFn: async () => unwrap(await api.GET('/api/v1/admin/mailserver/allowed')),
  })
  const add = useMutation({
    mutationFn: async ({ address, hours }: { address: string; hours: number | null }) =>
      unwrap(await api.POST('/api/v1/admin/mailserver/allowed', { body: { address, hours } })),
    onSuccess: invalidate,
  })
  const remove = useMutation({
    mutationFn: async (id: string) =>
      unwrap(await api.POST('/api/v1/admin/mailserver/allowed/remove', { body: { ids: [id] } })),
    onSuccess: invalidate,
  })
  return (
    <section className="settings-section">
      <h3>Never banned</h3>
      <p className="muted small">
        Addresses the mail server never bans, such as your own home network. Failed sign-ins from them are never
        stopped, so don't list a relay here: trust it above instead.
      </p>
      {q.data && (
        <IpTable
          entries={q.data}
          empty="None."
          action="Remove"
          busy={remove.isPending}
          onRemove={(id) => remove.mutate(id)}
        />
      )}
      <AddressForm label="Add" busy={add.isPending} onAdd={(address, hours) => add.mutate({ address, hours })} />
      {(add.error || remove.error) && <p className="error small">{String(add.error ?? remove.error)}</p>}
    </section>
  )
}

type OwnSystemsIn = components['schemas']['TrustedSourcesIO']

function OwnSystems() {
  const q = useQuery({
    queryKey: ['mailserver-trusted-sources'],
    queryFn: async () => unwrap(await api.GET('/api/v1/admin/mailserver/trusted-sources')),
  })
  if (!q.data) return null
  return <OwnSystemsEditor key={JSON.stringify([q.data.networks, q.data.domains])} saved={q.data} />
}

const lines = (text: string) =>
  text
    .split(/[\s,]+/)
    .map((s) => s.trim())
    .filter(Boolean)

function OwnSystemsEditor({ saved }: { saved: OwnSystemsIn }) {
  const qc = useQueryClient()
  const [networks, setNetworks] = useState((saved.networks ?? []).join('\n'))
  const [domains, setDomains] = useState((saved.domains ?? []).join('\n'))
  const [notice, setNotice] = useState('')
  const save = useMutation({
    mutationFn: async () =>
      unwrap(
        await api.PUT('/api/v1/admin/mailserver/trusted-sources', {
          body: { networks: lines(networks), domains: lines(domains) },
        }),
      ),
    onSuccess: (out) => {
      setNotice(
        out.rescoring
          ? `Saved. ${out.rescoring.toLocaleString()} messages from the last 30 days are being checked again.`
          : 'Saved.',
      )
      qc.setQueryData(['mailserver-trusted-sources'], out)
    },
  })
  return (
    <section className="settings-section">
      <h3>Your own systems</h3>
      <p className="muted small">
        Alerts from your own servers, such as a RAID controller, a backup job or a router, often can't pass the
        checks that prove who sent a message. Without them, Ailabox treats those alerts like any unknown sender.
      </p>
      <form
        onSubmit={(e) => {
          e.preventDefault()
          setNotice('')
          save.mutate()
        }}
      >
        <div className="ai-grid">
          <label className="field">
            <span>Networks: mail arriving from these addresses is trusted, whatever it says it's from</span>
            <textarea
              rows={3}
              value={networks}
              onChange={(e) => setNetworks(e.target.value)}
              placeholder={'192.168.1.0/24\n203.0.113.7'}
            />
          </label>
          <label className="field">
            <span>Domains you run: their mail is trusted when it passes DMARC</span>
            <textarea
              rows={3}
              value={domains}
              onChange={(e) => setDomains(e.target.value)}
              placeholder="home.example"
            />
          </label>
        </div>
        <p className="muted small">
          One per line. The address is the one this mail server saw, so it can't be faked by the sender; anything on
          those networks can send trusted mail, so keep them narrow. A home internet address that changes needs
          updating when it does.
        </p>
        {notice && (
          <p className="notice small" role="status">
            {notice}
          </p>
        )}
        {save.error && <p className="error small">{save.error.message}</p>}
        <button type="submit" disabled={save.isPending}>
          Save
        </button>
      </form>
    </section>
  )
}

const RULES: { key: keyof BanRules; label: string }[] = [
  { key: 'auth', label: 'Failed sign-ins' },
  { key: 'abuse', label: 'Rejected recipients' },
  { key: 'loiter', label: 'SMTP sessions that time out' },
  { key: 'scan', label: 'Garbled input or probing' },
]
const BAN_LENGTHS: { ms: number | null; label: string }[] = [
  { ms: HOUR, label: 'an hour' },
  { ms: DAY, label: 'a day' },
  { ms: 7 * DAY, label: 'a week' },
  { ms: null, label: 'for good' },
]

function BanRulesForm() {
  const qc = useQueryClient()
  const q = useQuery({
    queryKey: ['mailserver-ban-rules'],
    queryFn: async () => unwrap(await api.GET('/api/v1/admin/mailserver/ban-rules')),
  })
  if (!q.data) return null
  return <BanRulesEditor key={JSON.stringify(q.data)} rules={q.data} onSaved={() => qc.invalidateQueries({ queryKey: ['mailserver-ban-rules'] })} />
}

function BanRulesEditor({ rules, onSaved }: { rules: BanRules; onSaved: () => void }) {
  const [form, setForm] = useState<BanRules>(rules)
  const save = useMutation({
    mutationFn: async () => unwrap(await api.PUT('/api/v1/admin/mailserver/ban-rules', { body: form })),
    onSuccess: onSaved,
  })
  const set = (key: keyof BanRules, patch: Partial<BanRules[keyof BanRules]>) =>
    setForm((f) => ({ ...f, [key]: { ...f[key], ...patch } }))
  const dirty = JSON.stringify(form) !== JSON.stringify(rules)
  return (
    <section className="settings-section">
      <h3>When to ban</h3>
      <p className="muted small">
        The mail server bans an address after this many events in a day. A ban lasts for good unless you choose a
        length. Everyone behind one address (a relay, a shared network) is banned together.
      </p>
      <div className="dns-scroll">
        <table className="dns-records ban-rules">
          <thead>
            <tr>
              <th>After</th>
              <th>A day</th>
              <th>Ban for</th>
            </tr>
          </thead>
          <tbody>
            {RULES.map(({ key, label }) => {
              const r = form[key]
              return (
                <tr key={key}>
                  <td className="small">{label}</td>
                  <td>
                    <input
                      type="number"
                      min={1}
                      value={r.count ?? ''}
                      placeholder="Never"
                      aria-label={`${label}: events a day before a ban`}
                      onChange={(e) =>
                        set(key, { count: e.target.value ? Number(e.target.value) : null, per_ms: r.per_ms ?? DAY })
                      }
                    />
                  </td>
                  <td>
                    <select
                      value={String(r.ban_ms ?? '')}
                      aria-label={`${label}: how long a ban lasts`}
                      onChange={(e) => set(key, { ban_ms: e.target.value ? Number(e.target.value) : null })}
                    >
                      {BAN_LENGTHS.map((b) => (
                        <option key={b.label} value={String(b.ms ?? '')}>
                          {b.label}
                        </option>
                      ))}
                      {r.ban_ms && !BAN_LENGTHS.some((b) => b.ms === r.ban_ms) && (
                        <option value={String(r.ban_ms)}>{Math.round(r.ban_ms / 60000)} minutes</option>
                      )}
                    </select>
                  </td>
                </tr>
              )
            })}
          </tbody>
        </table>
      </div>
      <div className="inline-fields">
        <button className="primary" disabled={!dirty || save.isPending} onClick={() => save.mutate()}>
          Save
        </button>
        {dirty && (
          <button className="link small" onClick={() => setForm(rules)}>
            Undo changes
          </button>
        )}
      </div>
      {save.error && <p className="error small">{String(save.error)}</p>}
    </section>
  )
}

const KINDS = [
  { id: '', label: 'Everything' },
  { id: 'security', label: 'Security and bans' },
  { id: 'connections', label: 'Connections' },
  { id: 'delivery', label: 'Delivery' },
] as const

function ServerLog({ ip, onIp }: { ip: string; onIp: (ip: string) => void }) {
  const [level, setLevel] = useState<'info' | 'warn' | 'error'>('info')
  const [kind, setKind] = useState<(typeof KINDS)[number]['id']>('')
  const [text, setText] = useState('')
  const [query, setQuery] = useState('')
  const [older, setOlder] = useState<LogEntry[]>([])
  const [cursor, setCursor] = useState<string | null | undefined>(undefined)
  const [live, setLive] = useState(false)
  const params = { level, kind: kind || undefined, ip: ip || undefined, q: query || undefined }
  const q = useQuery({
    queryKey: ['mailserver-logs', params],
    queryFn: async () => unwrap(await api.GET('/api/v1/admin/mailserver/logs', { params: { query: params } })),
    refetchInterval: live ? 10_000 : false,
  })
  const more = useMutation({
    mutationFn: async (before: string) =>
      unwrap(await api.GET('/api/v1/admin/mailserver/logs', { params: { query: { ...params, before } } })),
    onSuccess: (page) => {
      setOlder((o) => [...o, ...page.entries])
      setCursor(page.cursor)
    },
  })
  const reset = () => {
    setOlder([])
    setCursor(undefined)
  }
  const entries = [...(q.data?.entries ?? []), ...older]
  const next = cursor === undefined ? q.data?.cursor : cursor
  return (
    <section className="settings-section">
      <h3>Log</h3>
      <form
        className="inline-fields wrap log-filters"
        onSubmit={(e) => {
          e.preventDefault()
          reset()
          setQuery(text)
        }}
      >
        <select
          value={kind}
          onChange={(e) => {
            reset()
            setKind(e.target.value as typeof kind)
          }}
          aria-label="Kind of entry"
        >
          {KINDS.map((k) => (
            <option key={k.id} value={k.id}>
              {k.label}
            </option>
          ))}
        </select>
        <select
          value={level}
          onChange={(e) => {
            reset()
            setLevel(e.target.value as typeof level)
          }}
          aria-label="Level"
        >
          <option value="info">Info and up</option>
          <option value="warn">Warnings and errors</option>
          <option value="error">Errors only</option>
        </select>
        <input value={text} onChange={(e) => setText(e.target.value)} placeholder="Search the log" aria-label="Search the log" />
        <button>Search</button>
      </form>
      <div className="inline-fields wrap">
        {ip && (
          <span className="badge">
            {ip}{' '}
            <button
              className="link small"
              aria-label="Clear the address filter"
              onClick={() => {
                reset()
                onIp('')
              }}
            >
              ×
            </button>
          </span>
        )}
        <label className="check-row small">
          <input type="checkbox" checked={live} onChange={(e) => setLive(e.target.checked)} /> Refresh every 10 seconds
        </label>
      </div>
      {q.isPending && <p className="muted small">Reading the log…</p>}
      {q.error && <p className="error small">{String(q.error)}</p>}
      {q.data && !q.data.available && (
        <p className="notice small">
          No log files found. The mail server's log folder must be shared with Ailabox (see Ailabox's Compose file).
        </p>
      )}
      {q.data?.available && entries.length === 0 && <p className="muted small">Nothing matches.</p>}
      {entries.length > 0 && (
        <ol className="server-log">
          {entries.map((e, i) => (
            <LogLine
              key={`${e.ts}-${i}`}
              e={e}
              onIp={(v) => {
                reset()
                onIp(v)
              }}
            />
          ))}
        </ol>
      )}
      {q.data && !q.data.scanned_all && older.length === 0 && (
        <p className="muted small">Searched the most recent part of the log; load older entries to search further.</p>
      )}
      {next && (
        <button className="link small" disabled={more.isPending} onClick={() => more.mutate(next)}>
          {more.isPending ? 'Loading…' : 'Load older'}
        </button>
      )}
    </section>
  )
}

const SHOWN_FIELDS = ['listenerId', 'localPort', 'remoteIp', 'domain', 'from', 'to', 'accountName', 'reason', 'result']

function LogLine({ e, onIp }: { e: LogEntry; onIp: (ip: string) => void }) {
  const [open, setOpen] = useState(false)
  if (!e.event) return <li className="log-line raw small">{e.raw}</li>
  const ip = e.fields.remoteIp?.replace(/^::ffff:/, '')
  const brief = SHOWN_FIELDS.filter((k) => k !== 'remoteIp' && e.fields[k]).map((k) => `${k}: ${e.fields[k]}`)
  return (
    <li className={`log-line ${e.level}`}>
      <button className="log-summary" onClick={() => setOpen(!open)} aria-expanded={open}>
        <time className="muted">{new Date(e.ts).toLocaleTimeString()}</time>
        <span className={`log-level ${e.level}`}>{e.level}</span>
        <span className="log-text">{e.text}</span>
      </button>
      <div className="log-meta small muted">
        {ip && (
          <button className="link small" onClick={() => onIp(ip)} title="Show only this address">
            {ip}
          </button>
        )}{' '}
        {brief.slice(0, 3).join(' · ')}
      </div>
      {open && <pre className="log-raw">{e.raw}</pre>}
    </li>
  )
}
