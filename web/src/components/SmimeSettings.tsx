import { useMutation, useQueryClient } from '@tanstack/react-query'
import { useRef, useState } from 'react'
import { api, postForm, unwrap } from '../api/client'
import type { components } from '../api/schema'
import { shortDate } from '../lib/format'
import { groupFingerprint, refreshPgp, useSmimeCerts } from '../lib/pgp'

type Cert = components['schemas']['CertOut']

/** S/MIME: my certificates (imported with their key) and other people's. */
export function SmimeSettings() {
  const qc = useQueryClient()
  const certs = useSmimeCerts()
  const file = useRef<HTMLInputElement>(null)
  const [chosen, setChosen] = useState<File | null>(null)
  const [password, setPassword] = useState('')
  const [notice, setNotice] = useState('')
  const importFile = useMutation({
    mutationFn: async () => {
      if (!chosen) throw new Error('Choose a file.')
      return postForm<Cert[]>('/api/v1/smime/certs/import', { file: chosen, password })
    },
    onSuccess: (rows) => {
      setChosen(null)
      setPassword('')
      setNotice(
        rows.length === 1
          ? `Added ${rows[0].own ? 'your certificate' : 'a certificate'} for ${rows[0].emails.join(', ') || rows[0].subject}.`
          : `Added ${rows.length} certificates.`,
      )
      refreshPgp(qc)
    },
  })
  const p12 = !!chosen && /\.(p12|pfx)$/i.test(chosen.name)
  const own = certs.data?.own ?? []
  const others = certs.data?.others ?? []

  return (
    <>
      <section className="settings-section">
        <h3>S/MIME certificates</h3>
        <p className="muted small">
          S/MIME is the encryption built into Outlook, Apple Mail and many company mail
          systems. Certificates come from a certificate authority: import yours as a
          <code> .p12</code> or <code>.pfx</code> file. Other people's certificates arrive with
          their signed mail, or you can import them.
        </p>
        {own.map((c) => (
          <CertCard key={c.fingerprint} c={c} />
        ))}
        <form
          className="inline-fields key-generate"
          onSubmit={(e) => {
            e.preventDefault()
            setNotice('')
            importFile.mutate()
          }}
        >
          <button type="button" onClick={() => file.current?.click()}>
            {chosen ? chosen.name : 'Choose a certificate file…'}
          </button>
          <input
            ref={file}
            type="file"
            hidden
            accept=".p12,.pfx,.pem,.crt,.cer,.der,.p7b,.p7c,application/x-pkcs12,application/pkix-cert"
            onChange={(e) => {
              setChosen(e.target.files?.[0] ?? null)
              e.target.value = ''
            }}
          />
          {p12 && (
            <input
              type="password"
              placeholder="The file's password"
              aria-label="Certificate file password"
              autoComplete="off"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
            />
          )}
          <button type="submit" className="primary" disabled={!chosen || importFile.isPending}>
            Import
          </button>
          {importFile.error && <span className="error small">{importFile.error.message}</span>}
          {notice && <span className="small">{notice}</span>}
        </form>
        <p className="muted small">
          A <code>.p12</code> file holds your certificate and private key; Ailabox keeps the key
          encrypted on your server. A certificate file on its own (<code>.pem</code>,
          <code> .cer</code>) is someone else's, or a certificate authority you choose to trust.
        </p>
      </section>
      {others.length > 0 && (
        <section className="settings-section">
          <h3>Other people's certificates</h3>
          <table className="key-table">
            <thead>
              <tr>
                <th>Address</th>
                <th>Issued by</th>
                <th>Expires</th>
                <th />
              </tr>
            </thead>
            <tbody>
              {others.map((c) => (
                <OtherRow key={c.fingerprint} c={c} />
              ))}
            </tbody>
          </table>
        </section>
      )}
    </>
  )
}

function CertCard({ c }: { c: Cert }) {
  const qc = useQueryClient()
  const remove = useMutation({
    mutationFn: async () =>
      unwrap(await api.DELETE('/api/v1/smime/certs/{fingerprint}', { params: { path: { fingerprint: c.fingerprint } } })),
    onSuccess: () => refreshPgp(qc),
  })
  return (
    <div className="key-card">
      <div className="key-main">
        <strong>{c.emails.join(', ') || c.subject}</strong>
        <span className="small">
          {c.subject} · issued by {c.issuer}
        </span>
        <code className="fingerprint" title="SHA-256 fingerprint">
          {groupFingerprint(c.fingerprint.slice(0, 32))}…
        </code>
        <span className="muted small">
          {c.expired ? `Expired ${shortDate(c.not_after)}` : `Expires ${shortDate(c.not_after)}`}
          {!c.can_encrypt && ' · signing only'}
        </span>
      </div>
      <div className="inline-fields key-actions">
        <a className="link small" href={`/api/v1/smime/certs/${c.fingerprint}`} download>
          Certificate
        </a>
        <button
          className="link small danger"
          disabled={remove.isPending}
          onClick={() =>
            window.confirm(
              'Delete this certificate and its key? Mail encrypted to it can no longer be read here, unless you import it again.',
            ) && remove.mutate()
          }
        >
          Delete
        </button>
        {remove.error && <span className="error small">{remove.error.message}</span>}
      </div>
    </div>
  )
}

function OtherRow({ c }: { c: Cert }) {
  const qc = useQueryClient()
  const remove = useMutation({
    mutationFn: async () =>
      unwrap(await api.DELETE('/api/v1/smime/certs/{fingerprint}', { params: { path: { fingerprint: c.fingerprint } } })),
    onSuccess: () => refreshPgp(qc),
  })
  return (
    <tr className={c.expired ? 'muted' : undefined}>
      <td>
        {c.emails.join(', ') || c.subject}
        {c.trusted && <span className="badge rsvp accepted" title="You imported it, so it's trusted">Trusted</span>}
      </td>
      <td className="small">{c.issuer}</td>
      <td className="small">{shortDate(c.not_after)}</td>
      <td>
        <button className="link small danger" disabled={remove.isPending} onClick={() => remove.mutate()}>
          Remove
        </button>
      </td>
    </tr>
  )
}
