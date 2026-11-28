import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import { api, unwrap } from '../api/client'
import { shortDate } from '../lib/format'
import { ROLE_NAMES } from '../lib/mail'
import type { components } from '../api/schema'

type ImapIn = components['schemas']['ImapIn']
type FolderPreview = components['schemas']['FolderPreview']
type ImportInfo = components['schemas']['ImportOut']

const PRESETS: Record<'bridge' | 'imap', Pick<ImapIn, 'port' | 'security' | 'verify_tls'>> = {
  bridge: { port: 1143, security: 'starttls', verify_tls: false },
  imap: { port: 993, security: 'tls', verify_tls: true },
}

const STATUS: Record<ImportInfo['status'], string> = {
  queued: 'Waiting to start',
  running: 'Importing…',
  done: 'Done',
  failed: 'Stopped with an error',
  cancelled: 'Cancelled',
}

function goesTo(f: FolderPreview): string {
  if (f.kind === 'skip') return `Not imported: ${f.note.toLowerCase()}`
  if (f.count === 0) return 'Nothing to import'
  if (f.kind === 'all') return 'Archive, only mail not in another folder'
  if (f.kind === 'role') return ROLE_NAMES[f.target] ?? f.target
  return `Label: ${f.target}`
}

/** Import mail from another provider over IMAP, Proton Mail Bridge included. */
export function ImportSettings() {
  const imports = useQuery({
    queryKey: ['imports'],
    queryFn: async () => unwrap(await api.GET('/api/v1/imports')),
    refetchInterval: (q) =>
      q.state.data?.some((i) => i.status === 'queued' || i.status === 'running') ? 3000 : false,
  })
  return (
    <>
      <NewImport />
      {imports.data && imports.data.length > 0 && (
        <section className="settings-section">
          <h3>Imports</h3>
          {imports.data.map((i) => (
            <ImportCard key={i.id} job={i} />
          ))}
        </section>
      )}
    </>
  )
}

function NewImport() {
  const qc = useQueryClient()
  const [preset, setPreset] = useState<'bridge' | 'imap'>('bridge')
  const [form, setForm] = useState<ImapIn>({
    host: '',
    username: '',
    password: '',
    ...PRESETS.bridge,
  })
  const [preview, setPreview] = useState<FolderPreview[] | null>(null)
  const set = (patch: Partial<ImapIn>) => {
    setForm((f) => ({ ...f, ...patch }))
    setPreview(null)
  }
  const check = useMutation({
    mutationFn: async () => unwrap(await api.POST('/api/v1/imports/check', { body: form })),
    onSuccess: (r) => setPreview(r.folders),
  })
  const start = useMutation({
    mutationFn: async () => unwrap(await api.POST('/api/v1/imports', { body: { ...form, name: '' } })),
    onSuccess: () => {
      setPreview(null)
      setForm((f) => ({ ...f, password: '' }))
      void qc.invalidateQueries({ queryKey: ['imports'] })
    },
  })
  const total = preview?.filter((f) => f.kind !== 'skip' && f.kind !== 'all').reduce((n, f) => n + (f.count ?? 0), 0)

  return (
    <section className="settings-section">
      <h3>Import mail</h3>
      <p className="muted small">
        Copies your mail from another provider, with its folders, labels, read and starred
        state, and dates. The other provider is only read, never changed. You can run an import
        again later to pick up mail that arrived since; nothing is copied twice.
      </p>
      <p className="muted small">
        Imported mail doesn't go through your rules or label suggestions. To sort it, use{' '}
        <a className="link" href="/?sort=1">
          Sort the mail you already have
        </a>{' '}
        (<strong>Sort</strong> in the sidebar).
      </p>
      <form
        className="import-form"
        onSubmit={(e) => {
          e.preventDefault()
          check.mutate()
        }}
      >
        <div className="inline-fields" role="radiogroup" aria-label="Source">
          {(['bridge', 'imap'] as const).map((p) => (
            <label key={p}>
              <input
                type="radio"
                checked={preset === p}
                onChange={() => {
                  setPreset(p)
                  set(PRESETS[p])
                }}
              />{' '}
              {p === 'bridge' ? 'Proton Mail Bridge' : 'Another IMAP server'}
            </label>
          ))}
        </div>
        {preset === 'bridge' && (
          <p className="muted small">
            Run Bridge on a computer Ailabox can reach and let it finish syncing. Use the IMAP
            user name and password Bridge shows for your account (not your Proton password).
          </p>
        )}
        <div className="import-grid">
          <label>
            <span>Server</span>
            <input value={form.host} required onChange={(e) => set({ host: e.target.value })} placeholder="imap.example.com" />
          </label>
          <label>
            <span>Port</span>
            <input
              type="number"
              min={1}
              max={65535}
              value={form.port}
              onChange={(e) => set({ port: Number(e.target.value) })}
            />
          </label>
          <label>
            <span>Security</span>
            <select
              value={form.security}
              onChange={(e) => set({ security: e.target.value as ImapIn['security'] })}
            >
              <option value="tls">TLS (usually port 993)</option>
              <option value="starttls">STARTTLS (143; Bridge uses 1143)</option>
              <option value="none">None (unencrypted)</option>
            </select>
          </label>
          <label>
            <span>User name</span>
            <input value={form.username} required autoComplete="off" onChange={(e) => set({ username: e.target.value })} />
          </label>
          <label>
            <span>Password</span>
            <input
              type="password"
              value={form.password}
              required
              autoComplete="new-password"
              onChange={(e) => set({ password: e.target.value })}
            />
          </label>
        </div>
        <label className="small check-row">
          <input
            type="checkbox"
            checked={!form.verify_tls}
            onChange={(e) => set({ verify_tls: !e.target.checked })}
          />{' '}
          Don't check the server's certificate (Bridge uses its own)
        </label>
        {form.security === 'none' && (
          <p className="error small">Without encryption, your password and mail cross the network readable.</p>
        )}
        <div className="inline-fields">
          <button type="submit" disabled={check.isPending}>
            {check.isPending ? 'Connecting…' : 'Check'}
          </button>
          {check.error && <span className="error small">{check.error.message}</span>}
        </div>
      </form>
      {preview && (
        <>
          <table className="import-folders">
            <thead>
              <tr>
                <th>Folder there</th>
                <th>Messages</th>
                <th>Goes to</th>
              </tr>
            </thead>
            <tbody>
              {preview.map((f) => (
                <tr key={f.name} className={f.kind === 'skip' ? 'muted' : undefined}>
                  <td>{f.name}</td>
                  <td>{f.count?.toLocaleString() ?? ''}</td>
                  <td>{goesTo(f)}</td>
                </tr>
              ))}
            </tbody>
          </table>
          <p className="muted small">
            A message with several labels is stored once and gets all its labels. About{' '}
            {total?.toLocaleString()} messages to read; large mailboxes take a while, and you can keep
            using Ailabox meanwhile.
          </p>
          <div className="inline-fields">
            <button className="primary" disabled={start.isPending} onClick={() => start.mutate()}>
              Start import
            </button>
            {start.error && <span className="error small">{start.error.message}</span>}
          </div>
        </>
      )}
    </section>
  )
}

function ImportCard({ job }: { job: ImportInfo }) {
  const qc = useQueryClient()
  const [open, setOpen] = useState(false)
  const [password, setPassword] = useState('')
  const active = job.status === 'queued' || job.status === 'running'
  const detail = useQuery({
    queryKey: ['import', job.id, job.totals, job.status],
    enabled: open,
    queryFn: async () =>
      unwrap(await api.GET('/api/v1/imports/{job_id}', { params: { path: { job_id: job.id } } })),
  })
  const refresh = () => void qc.invalidateQueries({ queryKey: ['imports'] })
  const run = useMutation({
    mutationFn: async () =>
      unwrap(
        await api.POST('/api/v1/imports/{job_id}/run', {
          params: { path: { job_id: job.id } },
          body: { password: password || null },
        }),
      ),
    onSuccess: () => {
      setPassword('')
      refresh()
    },
  })
  const cancel = useMutation({
    mutationFn: async () =>
      unwrap(await api.POST('/api/v1/imports/{job_id}/cancel', { params: { path: { job_id: job.id } } })),
    onSuccess: refresh,
  })
  const forget = useMutation({
    mutationFn: async () =>
      unwrap(await api.DELETE('/api/v1/imports/{job_id}', { params: { path: { job_id: job.id } } })),
    onSuccess: refresh,
  })
  const t = job.totals
  const error = run.error ?? cancel.error ?? forget.error

  return (
    <div className="import-card">
      <div className="import-head">
        <div>
          <strong>{job.name}</strong>
          <div className="muted small">
            {job.source} · started {shortDate(job.created_at)}
          </div>
        </div>
        <span className={`import-status ${job.status}`}>{STATUS[job.status]}</span>
      </div>
      <p className="small">
        {t.imported.toLocaleString()} stored · {t.linked.toLocaleString()} labelled (already there) ·{' '}
        {t.skipped.toLocaleString()} skipped
        {t.failed > 0 && <span className="error"> · {t.failed.toLocaleString()} failed</span>}
      </p>
      {job.error && <p className="error small">{job.error}</p>}
      <div className="inline-fields">
        {active ? (
          <button disabled={cancel.isPending} onClick={() => cancel.mutate()}>
            Cancel
          </button>
        ) : (
          <>
            {(!job.password_stored || job.error?.includes('password')) && job.kind === 'imap' && (
              <input
                type="password"
                placeholder="Password"
                aria-label="Password for this import"
                autoComplete="new-password"
                value={password}
                onChange={(e) => setPassword(e.target.value)}
              />
            )}
            <button disabled={run.isPending} onClick={() => run.mutate()} title="Picks up mail that arrived since, or continues after a problem">
              Run again
            </button>
            <button
              className="link small danger"
              disabled={forget.isPending}
              onClick={() =>
                window.confirm('Forget this import and its stored password? The imported mail stays.') &&
                forget.mutate()
              }
            >
              Forget
            </button>
          </>
        )}
        <button className="link small" onClick={() => setOpen((v) => !v)} aria-expanded={open}>
          {open ? 'Hide details' : 'Details'}
        </button>
        {error && <span className="error small">{error.message}</span>}
      </div>
      {open && detail.data && (
        <>
          <table className="import-folders">
            <thead>
              <tr>
                <th>Folder</th>
                <th>There</th>
                <th>Read</th>
                <th>Stored</th>
                <th>Labelled</th>
                <th>Failed</th>
              </tr>
            </thead>
            <tbody>
              {detail.data.folders
                .filter((f) => f.kind !== 'skip')
                .map((f) => (
                  <tr key={f.name}>
                    <td>
                      {f.name}
                      <div className="muted small">{goesTo(f)}</div>
                    </td>
                    <td>{f.count?.toLocaleString() ?? ''}</td>
                    <td>{f.done.toLocaleString()}</td>
                    <td>{f.imported.toLocaleString()}</td>
                    <td>{f.linked.toLocaleString()}</td>
                    <td className={f.failed ? 'error' : undefined}>{f.failed.toLocaleString()}</td>
                  </tr>
                ))}
            </tbody>
          </table>
          {detail.data.problems.length > 0 && (
            <details className="small">
              <summary>{detail.data.problems.length} problems</summary>
              <ul>
                {detail.data.problems.map((p, i) => (
                  <li key={i}>
                    {p.folder} #{p.uid}: {p.error}
                  </li>
                ))}
              </ul>
            </details>
          )}
        </>
      )}
    </div>
  )
}
