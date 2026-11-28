import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useEffect, useRef, useState } from 'react'
import { api, postFile, unwrap } from '../api/client'
import type { components } from '../api/schema'
import { refreshContacts } from '../lib/contacts'

type ContactIn = components['schemas']['ContactIn']
type ContactOut = components['schemas']['ContactOut']
type EmailLabel = NonNullable<components['schemas']['EmailItem']['label']>
type PhoneLabel = NonNullable<components['schemas']['PhoneItem']['label']>

const EMAIL_LABELS: EmailLabel[] = ['work', 'home', 'other']
const PHONE_LABELS: PhoneLabel[] = ['mobile', 'work', 'home', 'other']
const LABEL_TEXT: Record<string, string> = { work: 'Work', home: 'Home', mobile: 'Mobile', other: 'Other' }

const EMPTY: ContactIn = { name: '', emails: [], phones: [], organization: '', title: '', notes: '' }

/** What a new contact starts with (e.g. "Add to contacts" from a message). */
export interface ContactSeed {
  name?: string
  email?: string
}

/** The address book: list and search on the left, the open contact on the right. */
export function ContactsDialog({ seed, onClose, onWrite }: {
  seed?: ContactSeed | null
  onClose: () => void
  onWrite: (to: { name: string; email: string }) => void
}) {
  const [q, setQ] = useState('')
  const [selected, setSelected] = useState<string | 'new' | null>(seed ? 'new' : null)
  const [notice, setNotice] = useState<string | null>(null)
  const qc = useQueryClient()
  const fileInput = useRef<HTMLInputElement>(null)

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => e.key === 'Escape' && onClose()
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [onClose])

  const list = useQuery({
    queryKey: ['contacts', q],
    queryFn: async () =>
      unwrap(await api.GET('/api/v1/contacts', { params: { query: { q, limit: 500 } } })),
    placeholderData: (prev) => prev,
  })
  const importFile = useMutation({
    mutationFn: (file: File) =>
      postFile<components['schemas']['ImportResult']>('/api/v1/contacts/import', file, file.name),
    onSuccess: (r) => {
      refreshContacts(qc)
      setNotice(
        `Added ${r.added} contact${r.added === 1 ? '' : 's'}` +
          (r.skipped ? `; skipped ${r.skipped} already here or unreadable.` : '.'),
      )
    },
    onError: (e) => setNotice(e.message),
  })

  const contacts = list.data?.contacts ?? []

  return (
    <div className="overlay" onMouseDown={onClose}>
      <div
        className="dialog contacts-dialog"
        role="dialog"
        aria-modal="true"
        aria-labelledby="contacts-title"
        onMouseDown={(e) => e.stopPropagation()}
      >
        <header className="dialog-head">
          <h2 id="contacts-title">Contacts</h2>
          <button className="link" onClick={onClose} aria-label="Close">
            Close
          </button>
        </header>
        <div className="contacts-layout">
          <div className="contacts-side">
            <div className="inline-fields">
              <input
                type="search"
                placeholder="Search contacts"
                aria-label="Search contacts"
                value={q}
                onChange={(e) => setQ(e.target.value)}
                autoFocus={!seed}
              />
              <button className="primary" onClick={() => setSelected('new')}>
                New
              </button>
            </div>
            <ul className="contact-list" aria-label="Contacts">
              {contacts.map((c) => (
                <li key={c.id}>
                  <button
                    className={selected === c.id ? 'contact-row active' : 'contact-row'}
                    onClick={() => setSelected(c.id)}
                    aria-current={selected === c.id}
                  >
                    <span className="contact-name">{c.name}</span>
                    <span className="muted small">{c.emails[0] ?? c.organization}</span>
                  </button>
                </li>
              ))}
            </ul>
            {list.data && contacts.length === 0 && (
              <p className="muted small">{q ? 'No contacts match.' : 'No contacts yet.'}</p>
            )}
            <div className="contacts-foot small">
              <span className="muted">
                {list.data ? `${list.data.total.toLocaleString()} contact${list.data.total === 1 ? '' : 's'}` : ''}
              </span>
              <button className="link small" onClick={() => fileInput.current?.click()} disabled={importFile.isPending}>
                {importFile.isPending ? 'Importing…' : 'Import vCard'}
              </button>
              <a className="link small" href="/api/v1/contacts/export" download="contacts.vcf">
                Export
              </a>
              <input
                ref={fileInput}
                type="file"
                accept=".vcf,text/vcard,text/x-vcard"
                hidden
                onChange={(e) => {
                  const f = e.target.files?.[0]
                  if (f) importFile.mutate(f)
                  e.target.value = ''
                }}
              />
            </div>
            {notice && <p className="small" role="status">{notice}</p>}
          </div>
          <div className="contacts-main">
            {selected === 'new' ? (
              <ContactEditor
                key={`new-${seed?.email ?? ''}`}
                initial={{
                  ...EMPTY,
                  name: seed?.name ?? '',
                  emails: seed?.email ? [{ address: seed.email, label: 'other' }] : [],
                }}
                onSaved={(c) => setSelected(c.id)}
                onCancel={() => setSelected(null)}
              />
            ) : selected ? (
              <ContactPane key={selected} id={selected} onDeleted={() => setSelected(null)} onWrite={onWrite} />
            ) : (
              <p className="muted">
                Choose a contact, or add one. Contacts also sync to phone and desktop apps over CardDAV.
              </p>
            )}
          </div>
        </div>
      </div>
    </div>
  )
}

function ContactPane({ id, onDeleted, onWrite }: {
  id: string
  onDeleted: () => void
  onWrite: (to: { name: string; email: string }) => void
}) {
  const [editing, setEditing] = useState(false)
  const qc = useQueryClient()
  const contact = useQuery({
    queryKey: ['contact', id],
    queryFn: async () =>
      unwrap(await api.GET('/api/v1/contacts/{contact_id}', { params: { path: { contact_id: id } } })),
  })
  const remove = useMutation({
    mutationFn: async () =>
      unwrap(await api.DELETE('/api/v1/contacts/{contact_id}', { params: { path: { contact_id: id } } })),
    onSuccess: () => {
      refreshContacts(qc)
      onDeleted()
    },
  })
  if (contact.isPending) return <p className="muted">Loading…</p>
  if (contact.isError) return <p className="error">{contact.error.message}</p>
  const c = contact.data
  if (editing) {
    return <ContactEditor id={id} initial={toInput(c)} onSaved={() => setEditing(false)} onCancel={() => setEditing(false)} />
  }
  return (
    <div className="contact-card">
      <h3>{c.display_name}</h3>
      {(c.title || (c.name && c.organization)) && (
        <p className="muted">{[c.title, c.name ? c.organization : ''].filter(Boolean).join(', ')}</p>
      )}
      <dl className="contact-fields">
        {c.emails.map((e) => (
          <div key={e.address}>
            <dt>{LABEL_TEXT[e.label ?? 'other']} email</dt>
            <dd>
              <button className="link" onClick={() => onWrite({ name: c.name, email: e.address })} title="Write to this address">
                {e.address}
              </button>
            </dd>
          </div>
        ))}
        {c.phones.map((p, i) => (
          <div key={i}>
            <dt>{LABEL_TEXT[p.label ?? 'other']}</dt>
            <dd>
              <a href={`tel:${p.number.replace(/[^\d+]/g, '')}`}>{p.number}</a>
            </dd>
          </div>
        ))}
        {c.notes && (
          <div>
            <dt>Notes</dt>
            <dd className="contact-notes">{c.notes}</dd>
          </div>
        )}
      </dl>
      {c.other.length > 0 && (
        <p className="muted small">
          Also on this card: {c.other.join(', ')}. Ailabox keeps them; edit them in your phone or desktop app.
        </p>
      )}
      <div className="inline-fields">
        <button onClick={() => setEditing(true)}>Edit</button>
        <button
          className="link small danger"
          disabled={remove.isPending}
          onClick={() => window.confirm(`Delete ${c.display_name} from your contacts?`) && remove.mutate()}
        >
          Delete
        </button>
        {remove.error && <span className="error small">{remove.error.message}</span>}
      </div>
    </div>
  )
}

function toInput(c: ContactOut): ContactIn {
  return {
    name: c.name,
    emails: c.emails.map((e) => ({ ...e })),
    phones: c.phones.map((p) => ({ ...p })),
    organization: c.organization,
    title: c.title,
    notes: c.notes,
  }
}

function ContactEditor({ id, initial, onSaved, onCancel }: {
  id?: string
  initial: ContactIn
  onSaved: (c: ContactOut) => void
  onCancel: () => void
}) {
  const qc = useQueryClient()
  const [form, setForm] = useState<ContactIn>(() => ({
    ...initial,
    emails: initial.emails?.length ? initial.emails : [{ address: '', label: 'other' }],
  }))
  const set = (patch: Partial<ContactIn>) => setForm((f) => ({ ...f, ...patch }))
  // The row just added takes the cursor (autoFocus only acts when an input mounts).
  const [added, setAdded] = useState<'email' | 'phone' | null>(null)
  const emails = form.emails ?? []
  const phones = form.phones ?? []

  const save = useMutation({
    mutationFn: async () => {
      const body: ContactIn = {
        ...form,
        emails: emails.filter((e) => e.address.trim()),
        phones: phones.filter((p) => p.number.trim()),
      }
      return id
        ? unwrap(await api.PUT('/api/v1/contacts/{contact_id}', { params: { path: { contact_id: id } }, body }))
        : unwrap(await api.POST('/api/v1/contacts', { body }))
    },
    onSuccess: (c) => {
      refreshContacts(qc)
      qc.setQueryData(['contact', c.id], c)
      onSaved(c)
    },
  })

  return (
    <form
      className="contact-editor"
      onSubmit={(e) => {
        e.preventDefault()
        save.mutate()
      }}
    >
      <label>
        <span>Name</span>
        <input value={form.name} onChange={(e) => set({ name: e.target.value })} autoFocus maxLength={200} />
      </label>
      <fieldset>
        <legend>Email</legend>
        {emails.map((e, i) => (
          <div className="inline-fields" key={i}>
            <input
              type="email"
              aria-label={`Email ${i + 1}`}
              autoFocus={added === 'email' && i === emails.length - 1}
              value={e.address}
              onChange={(ev) => set({ emails: emails.map((x, j) => (j === i ? { ...x, address: ev.target.value } : x)) })}
            />
            <select
              aria-label={`Email ${i + 1} type`}
              value={e.label}
              onChange={(ev) => set({ emails: emails.map((x, j) => (j === i ? { ...x, label: ev.target.value as EmailLabel } : x)) })}
            >
              {EMAIL_LABELS.map((l) => (
                <option key={l} value={l}>
                  {LABEL_TEXT[l]}
                </option>
              ))}
            </select>
            <button type="button" className="link small" aria-label={`Remove email ${i + 1}`} onClick={() => set({ emails: emails.filter((_, j) => j !== i) })}>
              Remove
            </button>
          </div>
        ))}
        <button type="button" className="link small" onClick={() => {
            setAdded('email')
            set({ emails: [...emails, { address: '', label: 'other' }] })
          }}>
          Add email
        </button>
      </fieldset>
      <fieldset>
        <legend>Phone</legend>
        {phones.map((p, i) => (
          <div className="inline-fields" key={i}>
            <input
              type="tel"
              aria-label={`Phone ${i + 1}`}
              autoFocus={added === 'phone' && i === phones.length - 1}
              value={p.number}
              onChange={(ev) => set({ phones: phones.map((x, j) => (j === i ? { ...x, number: ev.target.value } : x)) })}
            />
            <select
              aria-label={`Phone ${i + 1} type`}
              value={p.label}
              onChange={(ev) => set({ phones: phones.map((x, j) => (j === i ? { ...x, label: ev.target.value as PhoneLabel } : x)) })}
            >
              {PHONE_LABELS.map((l) => (
                <option key={l} value={l}>
                  {LABEL_TEXT[l]}
                </option>
              ))}
            </select>
            <button type="button" className="link small" aria-label={`Remove phone ${i + 1}`} onClick={() => set({ phones: phones.filter((_, j) => j !== i) })}>
              Remove
            </button>
          </div>
        ))}
        <button type="button" className="link small" onClick={() => {
            setAdded('phone')
            set({ phones: [...phones, { number: '', label: 'mobile' }] })
          }}>
          Add phone
        </button>
      </fieldset>
      <div className="contact-two">
        <label>
          <span>Organization</span>
          <input value={form.organization} onChange={(e) => set({ organization: e.target.value })} maxLength={200} />
        </label>
        <label>
          <span>Job title</span>
          <input value={form.title} onChange={(e) => set({ title: e.target.value })} maxLength={200} />
        </label>
      </div>
      <label>
        <span>Notes</span>
        <textarea rows={4} value={form.notes} onChange={(e) => set({ notes: e.target.value })} maxLength={5000} />
      </label>
      <div className="inline-fields">
        <button className="primary" type="submit" disabled={save.isPending}>
          {save.isPending ? 'Saving…' : 'Save'}
        </button>
        <button type="button" className="link" onClick={onCancel}>
          Cancel
        </button>
        {save.error && <span className="error small">{save.error.message}</span>}
      </div>
    </form>
  )
}
