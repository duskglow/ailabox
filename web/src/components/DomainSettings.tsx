import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import { api, unwrap, type DnsRecord, type DomainInfo, type DomainsInfo } from '../api/client'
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
    </section>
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
                <code>{r.name}</code>
                <div className="muted small">{r.purpose}</div>
              </td>
              <td>{r.type}</td>
              <td>
                <code className="dns-value">{r.value}</code>{' '}
                <button className="link small" onClick={() => void navigator.clipboard?.writeText(r.value)}>
                  Copy
                </button>
                {r.status !== 'ok' && r.found.length > 0 && (
                  <div className="muted small">Found: {r.found.join(' | ')}</div>
                )}
              </td>
              <td className={`dns-status ${r.status}`}>{STATUS_TEXT[r.status]}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}
