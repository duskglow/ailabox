import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import { api, unwrap, type AddressInfo } from '../api/client'
import { shortDate } from '../lib/format'

/** Your addresses and aliases: make new ones, turn leaked ones off, see where mail goes. */
export function AddressSettings() {
  const qc = useQueryClient()
  const book = useQuery({
    queryKey: ['addresses'],
    queryFn: async () => unwrap(await api.GET('/api/v1/addresses')),
  })
  const refresh = () => {
    void qc.invalidateQueries({ queryKey: ['addresses'] })
    void qc.invalidateQueries({ queryKey: ['identities'] })
  }

  if (book.isPending) return <p className="muted">Loading…</p>
  if (book.isError) return <p className="error">{book.error.message}</p>
  return (
    <>
      {book.data.domains.length > 0 && <NewAddress domains={book.data.domains} onMade={refresh} />}
      <section className="settings-section">
        <h3>Your addresses</h3>
        <p className="muted small">
          Give each site or person its own address. If one starts getting spam, turn it off: the
          server refuses new mail to it and your other addresses are unaffected.
        </p>
        <table className="addresses">
          <thead>
            <tr>
              <th>Address</th>
              <th>Note</th>
              <th>Mail</th>
              <th>
                <span className="sr-only">Actions</span>
              </th>
            </tr>
          </thead>
          <tbody>
            {book.data.addresses.map((a) => (
              <AddressRow key={a.address} a={a} canEdit={book.data.domains.includes(a.domain)} onChanged={refresh} />
            ))}
          </tbody>
        </table>
      </section>
    </>
  )
}

function NewAddress({ domains, onMade }: { domains: string[]; onMade: () => void }) {
  const [domain, setDomain] = useState(domains[0] ?? '')
  const [mode, setMode] = useState<'random' | 'named'>('random')
  const [site, setSite] = useState('')
  const [local, setLocal] = useState('')
  const [note, setNote] = useState('')
  const [made, setMade] = useState<string | null>(null)
  const create = useMutation({
    mutationFn: async () =>
      unwrap(
        await api.POST('/api/v1/addresses', {
          body:
            mode === 'random'
              ? { domain, site: site || null, note: note || null }
              : { domain, local_part: local, note: note || null },
        }),
      ),
    onSuccess: (a) => {
      setMade(a.address)
      setSite('')
      setLocal('')
      setNote('')
      onMade()
    },
  })
  if (!domains.length) return null
  return (
    <section className="settings-section">
      <h3>New address</h3>
      <form
        className="new-address"
        onSubmit={(e) => {
          e.preventDefault()
          setMade(null)
          create.mutate()
        }}
      >
        <div className="inline-fields" role="radiogroup" aria-label="Kind of address">
          <label>
            <input type="radio" checked={mode === 'random'} onChange={() => setMode('random')} /> Random
          </label>
          <label>
            <input type="radio" checked={mode === 'named'} onChange={() => setMode('named')} /> Choose a
            name
          </label>
        </div>
        <div className="inline-fields">
          {mode === 'random' ? (
            <input
              placeholder="Who it's for, e.g. shop.example (optional)"
              value={site}
              maxLength={60}
              onChange={(e) => setSite(e.target.value)}
              aria-label="Who the address is for"
            />
          ) : (
            <input
              placeholder="name"
              value={local}
              maxLength={64}
              required
              onChange={(e) => setLocal(e.target.value.toLowerCase())}
              aria-label="Name before the @"
            />
          )}
          <span aria-hidden="true">@</span>
          <select value={domain} onChange={(e) => setDomain(e.target.value)} aria-label="Domain">
            {domains.map((d) => (
              <option key={d}>{d}</option>
            ))}
          </select>
        </div>
        {mode === 'named' && (
          <input
            placeholder="Note (optional)"
            value={note}
            maxLength={200}
            onChange={(e) => setNote(e.target.value)}
            aria-label="Note"
          />
        )}
        <div className="inline-fields">
          <button type="submit" className="primary" disabled={create.isPending}>
            Create
          </button>
          {made && (
            <span className="small">
              Created <strong>{made}</strong>{' '}
              <button type="button" className="link" onClick={() => void navigator.clipboard?.writeText(made)}>
                Copy
              </button>
            </span>
          )}
          {create.error && <span className="error small">{create.error.message}</span>}
        </div>
      </form>
    </section>
  )
}

function AddressRow({ a, canEdit, onChanged }: { a: AddressInfo; canEdit: boolean; onChanged: () => void }) {
  const [note, setNote] = useState(a.note)
  const patch = useMutation({
    mutationFn: async (body: { enabled?: boolean; note?: string }) =>
      unwrap(
        await api.PATCH('/api/v1/addresses/{address}', { params: { path: { address: a.address } }, body }),
      ),
    onSuccess: onChanged,
  })
  const remove = useMutation({
    mutationFn: async () =>
      unwrap(await api.DELETE('/api/v1/addresses/{address}', { params: { path: { address: a.address } } })),
    onSuccess: onChanged,
  })
  const editable = canEdit && !a.primary
  return (
    <tr className={a.enabled ? undefined : 'disabled'}>
      <td>
        <span className="address">{a.address}</span>
        {a.primary && <span className="muted small"> · main address</span>}
        {!a.enabled && <span className="small warn"> · off</span>}
      </td>
      <td>
        {editable ? (
          <input
            value={note}
            maxLength={200}
            placeholder="Add a note"
            aria-label={`Note for ${a.address}`}
            onChange={(e) => setNote(e.target.value)}
            onBlur={() => note !== a.note && patch.mutate({ note })}
          />
        ) : (
          a.note
        )}
      </td>
      <td className="small">
        {a.received.toLocaleString()}
        {a.last_received && <div className="muted">last {shortDate(a.last_received)}</div>}
      </td>
      <td className="row-actions">
        {editable && (
          <>
            <button
              className="link small"
              disabled={patch.isPending}
              onClick={() => patch.mutate({ enabled: !a.enabled })}
              title={a.enabled ? 'Refuse new mail to this address' : 'Accept mail to this address again'}
            >
              {a.enabled ? 'Turn off' : 'Turn on'}
            </button>
            <button
              className="link small danger"
              disabled={remove.isPending}
              onClick={() =>
                window.confirm(
                  `Remove ${a.address}? Mail you already have stays; new mail to it will be refused, and you can't send from it.`,
                ) && remove.mutate()
              }
            >
              Remove
            </button>
          </>
        )}
        {(patch.error || remove.error) && (
          <div className="error small">{(patch.error ?? remove.error)!.message}</div>
        )}
      </td>
    </tr>
  )
}
