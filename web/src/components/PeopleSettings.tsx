import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import { api, unwrap, type User } from '../api/client'
import type { components } from '../api/schema'
import { ImportSettings } from './ImportSettings'

type Person = components['schemas']['PersonOut']
type Exception = components['schemas']['ExceptionOut']

const ALPHABET = 'abcdefghjkmnpqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789'

/** A password to hand over in person: 16 characters without look-alikes. */
function temporaryPassword(): string {
  const bytes = crypto.getRandomValues(new Uint8Array(16))
  return Array.from(bytes, (b) => ALPHABET[b % ALPHABET.length]).join('')
}

function when(iso: string | null | undefined): string {
  return iso ? new Date(iso).toLocaleDateString() : 'never'
}

/** Administration → People: everyone on this server, adding people and managing them. */
export function PeopleSettings({ me }: { me: User }) {
  const [adding, setAdding] = useState(false)
  const [open, setOpen] = useState<string | null>(null)
  const people = useQuery({
    queryKey: ['people'],
    queryFn: async () => unwrap(await api.GET('/api/v1/admin/users')),
  })
  if (people.isPending) return <p className="muted">Loading…</p>
  if (people.isError) return <p className="error">{people.error.message}</p>
  const person = people.data.find((p) => p.id === open)
  if (person) return <PersonPanel person={person} me={me} onBack={() => setOpen(null)} />

  return (
    <div className="ai-form">
      <p className="muted small">
        Everyone with an account here. Each person has their own mailbox and settings; what they may change is up to
        the policies, with exceptions per person.
      </p>
      <ul className="people-list">
        {people.data.map((p) => (
          <li key={p.id}>
            <button className="person-row" onClick={() => setOpen(p.id)}>
              <span className="avatar" aria-hidden="true">
                {(p.name.trim()[0] ?? '?').toUpperCase()}
              </span>
              <span className="person-main">
                <strong>{p.name}</strong>
                <span className="muted small">
                  {p.email_address ?? 'no mailbox'} · signs in as {p.username}
                </span>
              </span>
              <span className="person-tags small">
                {p.is_admin && <span className="tag">administrator</span>}
                {p.disabled && <span className="tag danger-tag">disabled</span>}
                {p.must_change_password && <span className="tag">temporary password</span>}
                <span className="muted">{p.disabled ? '' : `active ${when(p.last_active)}`}</span>
              </span>
            </button>
          </li>
        ))}
      </ul>
      {adding ? (
        <AddPerson onDone={() => setAdding(false)} />
      ) : (
        <button className="primary" onClick={() => setAdding(true)}>
          Add a person
        </button>
      )}
    </div>
  )
}

function AddPerson({ onDone }: { onDone: () => void }) {
  const qc = useQueryClient()
  const setup = useQuery({
    queryKey: ['mailbox-setup'],
    queryFn: async () => unwrap(await api.GET('/api/v1/mailbox/setup')),
  })
  const [name, setName] = useState('')
  const [kind, setKind] = useState<'new' | 'existing' | 'none'>('new')
  const [local, setLocal] = useState('')
  const [domain, setDomain] = useState('')
  const [existing, setExisting] = useState('')
  const [mailPassword, setMailPassword] = useState('')
  const [username, setUsername] = useState('')
  const [password] = useState(temporaryPassword)
  const [admin, setAdmin] = useState(false)
  const [made, setMade] = useState<Person | null>(null)
  const domains = setup.data?.domains ?? []
  const chosenDomain = domain || setup.data?.suggested_domain || domains[0] || ''
  const address = kind === 'new' ? (local ? `${local.trim().toLowerCase()}@${chosenDomain}` : '') : existing
  const signIn = username || address

  const add = useMutation({
    mutationFn: async () =>
      unwrap(
        await api.POST('/api/v1/admin/users', {
          body: {
            name,
            username: signIn,
            password,
            is_admin: admin,
            mailbox:
              kind === 'new'
                ? { kind: 'new', address, mail_password: mailPassword }
                : kind === 'existing'
                  ? { kind: 'existing', address }
                  : null,
          },
        }),
      ),
    onSuccess: (p) => {
      setMade(p)
      void qc.invalidateQueries({ queryKey: ['people'] })
      void qc.invalidateQueries({ queryKey: ['mailbox-setup'] })
    },
  })

  if (made) {
    return (
      <section className="settings-section">
        <h3>{made.name} is added</h3>
        <div className="notice" role="status">
          <p>
            Give {made.name} these, in person or another way you trust. The password is shown only now; they choose
            their own when they first sign in.
          </p>
          <p>
            Sign-in name: <code>{made.username}</code>
            <br />
            Temporary password: <code className="token">{password}</code>
          </p>
        </div>
        <button onClick={onDone}>Done</button>
      </section>
    )
  }

  return (
    <form
      className="settings-section person-form"
      onSubmit={(e) => {
        e.preventDefault()
        add.mutate()
      }}
    >
      <h3>Add a person</h3>
      <label className="field">
        <span>Name</span>
        <input value={name} onChange={(e) => setName(e.target.value)} required autoFocus />
      </label>
      <fieldset className="field">
        <legend>Mailbox</legend>
        <label className="check-row small">
          <input type="radio" checked={kind === 'new'} onChange={() => setKind('new')} /> A new mailbox
        </label>
        {(setup.data?.existing.length ?? 0) > 0 && (
          <label className="check-row small">
            <input type="radio" checked={kind === 'existing'} onChange={() => setKind('existing')} /> One already on
            the mail server
          </label>
        )}
        <label className="check-row small">
          <input type="radio" checked={kind === 'none'} onChange={() => setKind('none')} /> None yet
        </label>
      </fieldset>
      {kind === 'new' && (
        <>
          <div className="inline-fields">
            <input
              aria-label="Address, before the @"
              placeholder="name"
              value={local}
              onChange={(e) => setLocal(e.target.value)}
              required
            />
            <span>@</span>
            <select aria-label="Domain" value={chosenDomain} onChange={(e) => setDomain(e.target.value)}>
              {domains.map((d) => (
                <option key={d} value={d}>
                  {d}
                </option>
              ))}
            </select>
          </div>
          <label className="field">
            <span>Password for mail apps (phones, Thunderbird; at least 8 characters)</span>
            <input
              type="password"
              autoComplete="new-password"
              value={mailPassword}
              minLength={8}
              onChange={(e) => setMailPassword(e.target.value)}
              required
            />
          </label>
        </>
      )}
      {kind === 'existing' && (
        <label className="field">
          <span>Mailbox</span>
          <select value={existing} onChange={(e) => setExisting(e.target.value)} required>
            <option value="">Choose…</option>
            {setup.data?.existing.map((a) => (
              <option key={a} value={a}>
                {a}
              </option>
            ))}
          </select>
        </label>
      )}
      <label className="field">
        <span>Sign-in name for Ailabox</span>
        <input
          value={signIn}
          placeholder="their address, or a name"
          onChange={(e) => setUsername(e.target.value)}
          required
        />
      </label>
      <p className="muted small">
        A temporary password is made for them and shown once they're added. They choose their own at their first
        sign-in.
      </p>
      <label className="check-row small">
        <input type="checkbox" checked={admin} onChange={(e) => setAdmin(e.target.checked)} /> Administrator (can
        manage the server and everyone on it)
      </label>
      {add.error && <p className="error small">{add.error.message}</p>}
      <div className="inline-fields">
        <button type="submit" className="primary" disabled={add.isPending}>
          {add.isPending ? 'Adding…' : 'Add'}
        </button>
        <button type="button" onClick={onDone}>
          Cancel
        </button>
      </div>
    </form>
  )
}

function PersonPanel({ person: p, me, onBack }: { person: Person; me: User; onBack: () => void }) {
  const qc = useQueryClient()
  const self = p.id === me.id
  const [notice, setNotice] = useState('')
  const [secret, setSecret] = useState<string | null>(null)
  const [mailPassword, setMailPassword] = useState('')
  const [importing, setImporting] = useState(false)
  const [removing, setRemoving] = useState(false)
  const path = { params: { path: { user_id: p.id } } }
  const done = (message: string) => {
    setNotice(message)
    void qc.invalidateQueries({ queryKey: ['people'] })
  }
  const act = useMutation({
    mutationFn: async (fn: () => Promise<unknown>) => fn(),
    onError: (e) => setNotice(e.message),
  })
  const busy = act.isPending

  return (
    <div className="ai-form">
      <button className="link small" onClick={onBack}>
        ← Everyone
      </button>
      <h3>
        {p.name} {p.is_admin && <span className="tag">administrator</span>}{' '}
        {p.disabled && <span className="tag danger-tag">disabled</span>}
      </h3>
      <p className="muted small">
        {p.email_address ?? 'No mailbox'} · signs in as <code>{p.username}</code> · two-step sign-in{' '}
        {p.totp_enabled ? 'on' : 'off'} · added {when(p.created_at)} · last active {when(p.last_active)}
      </p>
      {notice && (
        <p className="notice small" role="status">
          {notice}
        </p>
      )}
      {secret && (
        <div className="notice" role="status">
          <p>
            New temporary password for {p.name} (shown only now): <code className="token">{secret}</code>
          </p>
          <button className="link" onClick={() => setSecret(null)}>
            Done
          </button>
        </div>
      )}

      <section className="settings-section">
        <h3>Account</h3>
        <div className="person-actions">
          {!self && (
            <label className="check-row small">
              <input
                type="checkbox"
                checked={p.is_admin}
                disabled={busy}
                onChange={(e) =>
                  act.mutate(async () => {
                    unwrap(await api.PATCH('/api/v1/admin/users/{user_id}', { ...path, body: { is_admin: e.target.checked } }))
                    done(e.target.checked ? `${p.name} is now an administrator.` : `${p.name} is no longer an administrator.`)
                  })
                }
              />{' '}
              Administrator
            </label>
          )}
          {!self && (
            <button
              disabled={busy}
              onClick={() => {
                const pw = temporaryPassword()
                act.mutate(async () => {
                  unwrap(await api.POST('/api/v1/admin/users/{user_id}/password', { ...path, body: { password: pw } }))
                  setSecret(pw)
                  done(`${p.name} is signed out everywhere and chooses a new password at the next sign-in.`)
                })
              }}
            >
              Reset password
            </button>
          )}
          {p.totp_enabled && (
            <button
              disabled={busy}
              onClick={() =>
                act.mutate(async () => {
                  unwrap(await api.POST('/api/v1/admin/users/{user_id}/two-factor/reset', path))
                  done(`Two-step sign-in is off for ${p.name}.`)
                })
              }
            >
              Reset two-step sign-in
            </button>
          )}
          {!self &&
            (p.disabled ? (
              <button
                disabled={busy}
                onClick={() =>
                  act.mutate(async () => {
                    unwrap(await api.POST('/api/v1/admin/users/{user_id}/enable', path))
                    done(`${p.name} can sign in again.`)
                  })
                }
              >
                Enable
              </button>
            ) : (
              <button
                className="danger"
                disabled={busy}
                onClick={() =>
                  act.mutate(async () => {
                    unwrap(await api.POST('/api/v1/admin/users/{user_id}/disable', path))
                    done(
                      `${p.name} is signed out and can't sign in. Mail to them still arrives; their mail apps keep ` +
                        'working until you change the mail-app password.',
                    )
                  })
                }
              >
                Disable
              </button>
            ))}
        </div>
        {p.email_address && (
          <form
            className="inline-fields"
            onSubmit={(e) => {
              e.preventDefault()
              act.mutate(async () => {
                unwrap(
                  await api.POST('/api/v1/admin/users/{user_id}/mail-password', {
                    ...path,
                    body: { password: mailPassword },
                  }),
                )
                setMailPassword('')
                done(`${p.name}'s mail apps need the new password now.`)
              })
            }}
          >
            <input
              type="password"
              autoComplete="new-password"
              aria-label="New password for mail apps"
              placeholder="New password for mail apps"
              minLength={8}
              value={mailPassword}
              onChange={(e) => setMailPassword(e.target.value)}
              required
            />
            <button type="submit" disabled={busy}>
              Set mail-app password
            </button>
          </form>
        )}
      </section>

      <Exceptions person={p} />

      {p.email_address && (
        <section className="settings-section">
          <h3>Import mail for {p.name}</h3>
          {importing ? (
            <ImportSettings forAccount={p.account_id} />
          ) : (
            <button onClick={() => setImporting(true)}>Import into {p.email_address}</button>
          )}
        </section>
      )}

      {!self && (
        <section className="settings-section">
          <h3>Remove</h3>
          {removing ? (
            <RemovePerson person={p} onCancel={() => setRemoving(false)} onRemoved={onBack} />
          ) : (
            <button className="danger" onClick={() => setRemoving(true)}>
              Remove {p.name}…
            </button>
          )}
        </section>
      )}
    </div>
  )
}

function describe(x: Exception): string {
  const yes = x.key === 'security.require_2fa' ? 'required' : x.kind === 'permission' ? 'allowed' : 'on'
  const no = x.key === 'security.require_2fa' ? 'not required' : x.kind === 'permission' ? 'not allowed' : 'off'
  const p = x.policy as { mode?: string; value?: unknown; default?: unknown; allowed?: boolean; domains?: unknown } | null
  if (x.type === 'domains') {
    const d = p?.domains ?? x.built_in
    return d === 'all' ? 'every domain' : `${(d as string[]).length} domain(s)`
  }
  if (x.kind === 'permission') return (p?.allowed ?? x.built_in) ? yes : no
  if (p?.mode === 'set') return `${p.value ? yes : no} for everyone`
  return `each person chooses, default ${(p?.default ?? x.built_in) ? yes : no}`
}

function Exceptions({ person }: { person: Person }) {
  const qc = useQueryClient()
  const key = ['person-policies', person.id]
  const rows = useQuery({
    queryKey: key,
    queryFn: async () =>
      unwrap(await api.GET('/api/v1/admin/users/{user_id}/policies', { params: { path: { user_id: person.id } } })),
  })
  const save = useMutation({
    mutationFn: async ({ k, exception }: { k: string; exception: Record<string, unknown> | null }) =>
      unwrap(
        await api.PUT('/api/v1/admin/users/{user_id}/policies/{key}', {
          params: { path: { user_id: person.id, key: k } },
          body: { exception },
        }),
      ),
    onSuccess: (r) => qc.setQueryData(key, r),
  })
  if (!rows.data) return null
  const shown = rows.data.filter((x) => x.type !== 'languages')

  return (
    <section className="settings-section">
      <h3>Exceptions for {person.name}</h3>
      <p className="muted small">
        Different from everyone, for {person.name} only.{' '}
        {person.is_admin && 'Administrators are never restricted by permissions.'}
      </p>
      {shown.map((x) => {
        const e = x.exception as { mode?: string; value?: boolean; allowed?: boolean; domains?: unknown } | null
        const current = !e
          ? 'same'
          : x.type === 'domains'
            ? e.domains === 'all'
              ? 'yes'
              : 'no'
            : x.kind === 'permission'
              ? e.allowed
                ? 'yes'
                : 'no'
              : e.value
                ? 'yes'
                : 'no'
        const [yes, no] =
          x.key === 'security.require_2fa'
            ? ['Required', 'Not required']
            : x.type === 'domains'
              ? ['On every domain', 'On no domain']
              : x.kind === 'permission'
                ? ['Allowed', 'Not allowed']
                : ['On (they can’t change it)', 'Off (they can’t change it)']
        const toException = (v: string): Record<string, unknown> | null =>
          v === 'same'
            ? null
            : x.type === 'domains'
              ? { domains: v === 'yes' ? 'all' : [] }
              : x.kind === 'permission'
                ? { allowed: v === 'yes' }
                : { mode: 'set', value: v === 'yes' }
        return (
          <div key={x.key} className="policy-row">
            <div>
              <strong className="small">{x.label}</strong>
            </div>
            <div className="policy-choice">
              <select
                aria-label={`${x.label}, for ${person.name}`}
                value={current}
                disabled={save.isPending}
                onChange={(ev) => save.mutate({ k: x.key, exception: toException(ev.target.value) })}
              >
                <option value="same">Same as everyone ({describe(x)})</option>
                <option value="yes">{yes}</option>
                <option value="no">{no}</option>
              </select>
            </div>
          </div>
        )
      })}
      {save.error && <p className="error small">{save.error.message}</p>}
    </section>
  )
}

function RemovePerson({ person: p, onCancel, onRemoved }: { person: Person; onCancel: () => void; onRemoved: () => void }) {
  const qc = useQueryClient()
  const [mailbox, setMailbox] = useState<'keep' | 'delete'>('keep')
  const [typed, setTyped] = useState('')
  const remove = useMutation({
    mutationFn: async () =>
      unwrap(
        await api.DELETE('/api/v1/admin/users/{user_id}', {
          params: { path: { user_id: p.id }, query: { mailbox, confirm: typed } },
        }),
      ),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ['people'] })
      void qc.invalidateQueries({ queryKey: ['mailbox-setup'] })
      onRemoved()
    },
  })
  const ok = typed.trim().toLowerCase() === p.username.toLowerCase()
  return (
    <form
      className="remove-person"
      onSubmit={(e) => {
        e.preventDefault()
        if (ok) remove.mutate()
      }}
    >
      <p className="small">
        {p.name} will no longer be able to sign in. Ailabox forgets their settings, rules, views, search index and
        sessions.
      </p>
      <label className="check-row small">
        <input type="radio" checked={mailbox === 'keep'} onChange={() => setMailbox('keep')} />{' '}
        <span>
          <strong>Keep the mailbox</strong>: {p.email_address ?? 'their mail'} stays on the mail server with all its
          mail, and can be linked to someone again.
        </span>
      </label>
      {p.email_address && (
        <label className="check-row small">
          <input type="radio" checked={mailbox === 'delete'} onChange={() => setMailbox('delete')} />{' '}
          <span className="error">
            <strong>Also delete the mailbox and all its mail.</strong> There's no undo.
          </span>
        </label>
      )}
      <label className="field">
        <span>
          Type <code>{p.username}</code> to confirm
        </span>
        <input value={typed} onChange={(e) => setTyped(e.target.value)} autoComplete="off" />
      </label>
      {remove.error && <p className="error small">{remove.error.message}</p>}
      <div className="inline-fields">
        <button type="submit" className="danger" disabled={!ok || remove.isPending}>
          {mailbox === 'delete' ? `Remove ${p.name} and delete the mailbox` : `Remove ${p.name}`}
        </button>
        <button type="button" onClick={onCancel}>
          Cancel
        </button>
      </div>
    </form>
  )
}
