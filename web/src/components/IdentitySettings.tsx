import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import { api, unwrap, type Identity } from '../api/client'

/** Display name and signature for each address the account can send from. */
export function IdentitySettings() {
  const identities = useQuery({
    queryKey: ['identities'],
    queryFn: async () => unwrap(await api.GET('/api/v1/identities')),
  })
  if (!identities.data?.length) return null
  return (
    <section className="settings-section">
      <h3>Sending addresses</h3>
      <p className="muted">The name people see, and an optional signature, for each address.</p>
      {identities.data.map((i) => (
        <IdentityEditor key={i.id} identity={i} />
      ))}
    </section>
  )
}

function IdentityEditor({ identity }: { identity: Identity }) {
  const qc = useQueryClient()
  const [name, setName] = useState(identity.name)
  const [signature, setSignature] = useState(htmlToPlain(identity.html_signature))
  const save = useMutation({
    mutationFn: async () =>
      unwrap(
        await api.PATCH('/api/v1/identities/{identity_id}', {
          params: { path: { identity_id: identity.id } },
          body: { name, html_signature: plainToHtml(signature) },
        }),
      ),
    onSuccess: () => qc.invalidateQueries({ queryKey: ['identities'] }),
  })
  const changed = name !== identity.name || signature !== htmlToPlain(identity.html_signature)
  return (
    <form
      className="identity"
      onSubmit={(e) => {
        e.preventDefault()
        save.mutate()
      }}
    >
      <strong>{identity.email}</strong>
      <input
        placeholder="Your name"
        value={name}
        onChange={(e) => setName(e.target.value)}
        aria-label={`Display name for ${identity.email}`}
      />
      <textarea
        placeholder="Signature (optional)"
        value={signature}
        onChange={(e) => setSignature(e.target.value)}
        rows={3}
        aria-label={`Signature for ${identity.email}`}
      />
      <div className="inline-fields">
        <button type="submit" disabled={!changed || save.isPending}>
          {save.isSuccess && !changed ? 'Saved' : 'Save'}
        </button>
        {save.error && <span className="error">{save.error.message}</span>}
      </div>
    </form>
  )
}

const SIGNATURE_PREFIX = '-- '

/** Signatures are edited as plain text and stored as simple HTML. */
function htmlToPlain(html: string): string {
  if (!html) return ''
  const doc = new DOMParser().parseFromString(html.replace(/<br\s*\/?>/gi, '\n'), 'text/html')
  const text = doc.body.textContent ?? ''
  return text.startsWith(SIGNATURE_PREFIX + '\n') ? text.slice(SIGNATURE_PREFIX.length + 1) : text
}

function plainToHtml(text: string): string {
  if (!text.trim()) return ''
  const escaped = text.replace(/[&<>]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;' })[c]!)
  return '<p class="signature">' + SIGNATURE_PREFIX + '<br>' + escaped.split('\n').join('<br>') + '</p>'
}
