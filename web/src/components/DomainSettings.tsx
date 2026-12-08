import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import { api, unwrap, type DnsRecord, type DomainInfo, type DomainsInfo } from '../api/client'
import { CopyButton } from './CopyButton'
import { RelaySettings } from './RelaySettings'

const STATUS_TEXT: Record<DnsRecord['status'], string> = {
  unchecked: '',
  ok: '✓ Published',
  different: '≠ Different',
  missing: '✕ Missing',
  error: '? Lookup failed',
}

/** Domains on the mail server, their DNS records, and the server's own name. */
export function DomainSettings() {
  const qc = useQueryClient()
  const domains = useQuery({
    queryKey: ['domains'],
    queryFn: async () => unwrap(await api.GET('/api/v1/admin/domains')),
  })
  const [name, setName] = useState('')
  const add = useMutation({
    mutationFn: async () => unwrap(await api.POST('/api/v1/admin/domains', { body: { name } })),
    onSuccess: (d) => {
      setName('')
      qc.setQueryData<DomainsInfo>(['domains'], (old) => old && { ...old, domains: [...old.domains, d] })
      void qc.invalidateQueries({ queryKey: ['addresses'] })
    },
  })

  if (domains.isPending) return <p className="muted">Loading…</p>
  if (domains.isError) return <p className="error">{domains.error.message}</p>
  return (
    <>
      <ServerName info={domains.data} />
      <RelaySettings />
      <section className="settings-section">
        <h3>Add a domain</h3>
        <form
          className="inline-fields"
          onSubmit={(e) => {
            e.preventDefault()
            add.mutate()
          }}
        >
          <input
            placeholder="example.com"
            value={name}
            onChange={(e) => setName(e.target.value)}
            aria-label="Domain name"
            required
          />
          <button type="submit" className="primary" disabled={add.isPending}>
            Add
          </button>
          {add.error && <span className="error small">{add.error.message}</span>}
        </form>
        <p className="muted small">
          Ailabox creates its signing (DKIM) keys and lists the DNS records to publish at your DNS
          provider. There's no limit on domains.
        </p>
      </section>
      {domains.data.domains.map((d) => (
        // Keyed by its SPF record too, so the card refreshes when a relay changes it.
        <DomainCard key={d.id + (d.records.find((r) => r.value.startsWith('v=spf1'))?.value ?? '')} domain={d} />
      ))}
    </>
  )
}

function ServerName({ info }: { info: DomainsInfo }) {
  const qc = useQueryClient()
  const [host, setHost] = useState(info.server.hostname || info.server.suggested_hostname)
  const save = useMutation({
    mutationFn: async () => unwrap(await api.PUT('/api/v1/admin/server', { body: { hostname: host } })),
    onSuccess: () => qc.invalidateQueries({ queryKey: ['domains'] }),
  })
  const unset = !info.server.hostname || info.server.placeholder_in_records
  return (
    <section className="settings-section">
      <h3>Mail server name</h3>
      {unset && (
        <p className="notice small">
          The mail server has no name yet, so its DNS records point at an internal one. Set it to the
          name your server is reachable by (its MX host).
        </p>
      )}
      <form
        className="inline-fields"
        onSubmit={(e) => {
          e.preventDefault()
          save.mutate()
        }}
      >
        <input value={host} onChange={(e) => setHost(e.target.value)} aria-label="Mail server name" required />
        <button type="submit" disabled={save.isPending || host === info.server.hostname}>
          Save
        </button>
        {save.error && <span className="error small">{save.error.message}</span>}
      </form>
    </section>
  )
}

function DomainCard({ domain }: { domain: DomainInfo }) {
  const qc = useQueryClient()
  const [d, setD] = useState(domain)
  const [open, setOpen] = useState(false)
  const [showOptional, setShowOptional] = useState(false)
  const check = useMutation({
    mutationFn: async () =>
      unwrap(
        await api.POST('/api/v1/admin/domains/{domain_id}/check', { params: { path: { domain_id: d.id } } }),
      ),
    onSuccess: (r) => {
      setD(r)
      setOpen(true)
    },
  })
  const catchAll = useMutation({
    mutationFn: async (on: boolean) =>
      unwrap(
        await api.PATCH('/api/v1/admin/domains/{domain_id}', {
          params: { path: { domain_id: d.id } },
          body: { catch_all: on },
        }),
      ),
    onSuccess: (r) => setD((old) => ({ ...r, records: old.records })),
  })
  const remove = useMutation({
    mutationFn: async () =>
      unwrap(await api.DELETE('/api/v1/admin/domains/{domain_id}', { params: { path: { domain_id: d.id } } })),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ['domains'] })
      void qc.invalidateQueries({ queryKey: ['addresses'] })
    },
  })
  const required = d.records.filter((r) => r.need !== 'optional')
  const optional = d.records.filter((r) => r.need === 'optional')
  const checked = d.records.some((r) => r.status !== 'unchecked')
  const problems = required.filter((r) => r.status !== 'ok').length

  return (
    <section className="settings-section domain">
      <header className="domain-head">
        <h3>{d.name}</h3>
        <span className="muted small">
          {d.addresses} address{d.addresses === 1 ? '' : 'es'}
          {checked && (problems ? ` · ${problems} record${problems === 1 ? '' : 's'} to fix` : ' · DNS looks right')}
        </span>
      </header>
      <div className="inline-fields">
        <button onClick={() => check.mutate()} disabled={check.isPending}>
          {check.isPending ? 'Checking…' : 'Check DNS'}
        </button>
        <button className="link small" onClick={() => setOpen((v) => !v)} aria-expanded={open}>
          {open ? 'Hide records' : 'Show DNS records'}
        </button>
        <label className="small">
          <input
            type="checkbox"
            checked={!!d.catch_all}
            disabled={catchAll.isPending}
            onChange={(e) => catchAll.mutate(e.target.checked)}
          />{' '}
          Catch-all: accept mail to any address here
        </label>
        <button
          className="link small danger"
          disabled={remove.isPending}
          onClick={() =>
            window.confirm(`Remove ${d.name} and its signing keys? Mail you already have stays.`) &&
            remove.mutate()
          }
        >
          Remove
        </button>
      </div>
      {d.catch_all && (
        <p className="muted small">
          Mail to unknown addresses at {d.name} is delivered to {d.catch_all}. Turn this off if it
          attracts spam.
        </p>
      )}
      {(check.error || catchAll.error || remove.error) && (
        <p className="error small">{(check.error ?? catchAll.error ?? remove.error)!.message}</p>
      )}
      {open && (
        <>
          <RecordTable records={required} />
          {optional.length > 0 && (
            <>
              <button className="link small" onClick={() => setShowOptional((v) => !v)}>
                {showOptional ? 'Hide' : 'Show'} {optional.length} optional records for mail app setup
              </button>
              {showOptional && <RecordTable records={optional} />}
            </>
          )}
        </>
      )}
      <details className="domain-advanced">
        <summary className="small">Advanced settings for {d.name}</summary>
        <CertificateSettings domainId={d.id} domainName={d.name} />
      </details>
    </section>
  )
}

/** Let's Encrypt certificates for the domain, proven through Cloudflare DNS. */
function CertificateSettings({ domainId, domainName }: { domainId: string; domainName: string }) {
  const qc = useQueryClient()
  const [token, setToken] = useState('')
  const key = ['domain-certificate', domainId]
  const status = useQuery({
    queryKey: key,
    queryFn: async () =>
      unwrap(
        await api.GET('/api/v1/admin/domains/{domain_id}/certificate', { params: { path: { domain_id: domainId } } }),
      ),
    // While the first certificate is on its way, look again now and then.
    refetchInterval: (q) => (q.state.data?.automatic && !q.state.data.certificates.length ? 15_000 : false),
    // Keep looking while you're away (e.g. making the token in Cloudflare), and when you
    // come back.
    refetchIntervalInBackground: true,
    refetchOnWindowFocus: true,
  })
  const enable = useMutation({
    mutationFn: async () =>
      unwrap(
        await api.PUT('/api/v1/admin/domains/{domain_id}/certificate', {
          params: { path: { domain_id: domainId } },
          body: { cloudflare_token: token.trim() || null },
        }),
      ),
    onSuccess: (r) => {
      qc.setQueryData(key, r)
      setToken('')
    },
  })
  const disable = useMutation({
    mutationFn: async () =>
      unwrap(
        await api.DELETE('/api/v1/admin/domains/{domain_id}/certificate', { params: { path: { domain_id: domainId } } }),
      ),
    onSuccess: (r) => qc.setQueryData(key, r),
  })
  const s = status.data
  const error = status.error ?? enable.error ?? disable.error

  return (
    <div className="domain-cert">
      <h4>Certificate</h4>
      <p className="muted small">
        Other mail servers and your mail apps expect a trusted certificate for this domain&apos;s mail server. Ailabox can
        get one from Let&apos;s Encrypt for {domainName} and every name under it, and renew it automatically. It proves
        the domain is yours through Cloudflare DNS, so nothing needs to be reachable from the internet. Only the
        temporary records Let&apos;s Encrypt checks, and one TLS-reporting record, are ever written: your other DNS
        records are left alone.
      </p>
      {s && (
        <p className="small">
          {s.certificates.length > 0
            ? s.certificates.map((c) => (
                <span key={c.names.join(',')} className="cert-line">
                  ✓ {c.names.join(', ')}
                  {c.issuer && ` · ${c.issuer}`}
                  {c.expires && ` · valid until ${new Date(c.expires).toLocaleDateString()}`}
                </span>
              ))
            : s.automatic && !s.problem
              ? 'Getting a certificate… this usually takes a minute or two.'
              : 'No certificate yet: mail servers see a self-signed one.'}
        </p>
      )}
      {s?.problem && !s.certificates.length && (
        <p className="error small" role="alert">
          The last attempt failed: {s.problem}
          {s.next_try && ` It will try again at ${new Date(s.next_try).toLocaleTimeString()}.`}
        </p>
      )}
      <form
        className="inline-fields"
        onSubmit={(e) => {
          e.preventDefault()
          enable.mutate()
        }}
      >
        <label className="field">
          <span>Cloudflare API token {s?.has_token ? '(saved; enter a new one to replace it)' : ''}</span>
          <input
            type="password"
            autoComplete="off"
            value={token}
            onChange={(e) => setToken(e.target.value)}
            placeholder={s?.has_token ? '••••••••' : 'Zone: DNS Edit for this domain'}
          />
        </label>
        <button type="submit" className="primary" disabled={enable.isPending || (!token.trim() && !s?.has_token)}>
          {s?.automatic ? 'Save' : 'Get a certificate'}
        </button>
        {s?.automatic && (
          <button type="button" className="link small" onClick={() => disable.mutate()} disabled={disable.isPending}>
            Stop renewing
          </button>
        )}
      </form>
      <p className="muted small">
        Create the token in Cloudflare under My Profile → API Tokens, with the permissions Zone → Zone → Read and Zone →
        DNS → Edit, limited to {domainName}. Your DNS must be on Cloudflare.
      </p>
      {error && <p className="error small">{error.message}</p>}
    </div>
  )
}

function RecordTable({ records }: { records: DnsRecord[] }) {
  return (
    <div className="dns-scroll">
      <table className="dns-records">
        <thead>
          <tr>
            <th>Name</th>
            <th>Type</th>
            <th>Value</th>
            <th>Status</th>
          </tr>
        </thead>
        <tbody>
          {records.map((r) => (
            <tr key={`${r.name} ${r.type} ${r.value}`}>
              <td>
                <span className="dns-copyable">
                  <code>{r.name}</code>
                  <CopyButton text={r.name} label={`Copy name ${r.name}`} />
                </span>
                <div className="muted small">{r.purpose}</div>
              </td>
              <td>{r.type}</td>
              <td>
                <span className="dns-copyable">
                  <code className="dns-value">{r.value}</code>
                  <CopyButton text={r.value} label={`Copy ${r.type} value for ${r.name}`} />
                </span>
                {r.status !== 'ok' && r.found.length > 0 && (
                  <div className="muted small">
                    Found{r.found_at ? ` at ${r.found_at}` : ''}: {r.found.join(' | ')}
                  </div>
                )}
              </td>
              <td className={`dns-status ${r.status}`}>
                {STATUS_TEXT[r.status]}
                {r.hint && <div className="dns-hint small">{r.hint}</div>}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}
