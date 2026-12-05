import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState, type FormEvent } from 'react'
import { api, unwrap, type MailboxLink, type User } from '../api/client'
import { Field } from './AuthScreens'
import { Logo } from './Logo'

type Done = { link: MailboxLink; domain: string | null }

/** Shown after sign-in until this account has a mailbox: create one on Ailabox's mail
 * server (adding its domain if it's new), or use one that's already there. */
export function MailboxSetup({ user }: { user: User }) {
  const [done, setDone] = useState<Done | null>(null)
  if (!user.is_admin) {
    return (
      <main className="center-screen">
        <div className="card">
          <Logo />
          <h1>No mailbox yet</h1>
          <p className="muted">Ask your administrator to set up a mailbox for your account.</p>
        </div>
      </main>
    )
  }
  return (
    <main className="center-screen">
      {done ? <Ready done={done} /> : <Choose onDone={setDone} />}
    </main>
  )
}

function Choose({ onDone }: { onDone: (d: Done) => void }) {
  const setup = useQuery({
    queryKey: ['mailbox-setup'],
    queryFn: async () => unwrap(await api.GET('/api/v1/mailbox/setup')),
  })
  const [useExisting, setUseExisting] = useState(false)
  if (setup.isPending) return <div className="card" aria-busy="true" />
  if (setup.isError) {
    return (
      <div className="card">
        <Logo />
        <h1>Can't reach the mail server</h1>
        <p className="error" role="alert">
          {setup.error.message}
        </p>
        <p className="muted small">
          Ailabox needs its mail server (Stalwart) to be running. Check{' '}
          <code>docker compose ps</code> and <code>docker compose logs stalwart</code>.
        </p>
        <button onClick={() => void setup.refetch()}>Try again</button>
      </div>
    )
  }
  const existing = setup.data.existing
  return useExisting && existing.length > 0 ? (
    <UseExisting existing={existing} onDone={onDone} onBack={() => setUseExisting(false)} />
  ) : (
    <CreateNew
      domains={setup.data.domains}
      suggested={setup.data.suggested_domain}
      hasExisting={existing.length > 0}
      onDone={onDone}
      onUseExisting={() => setUseExisting(true)}
    />
  )
}

function CreateNew(props: {
  domains: string[]
  suggested: string | null | undefined
  hasExisting: boolean
  onDone: (d: Done) => void
  onUseExisting: () => void
}) {
  const [address, setAddress] = useState('')
  const [password, setPassword] = useState('')
  const [confirm, setConfirm] = useState('')
  const [localError, setLocalError] = useState('')
  const create = useMutation({
    mutationFn: async () =>
      unwrap(await api.POST('/api/v1/mailbox/create', { body: { address, password } })),
    onSuccess: (r) => props.onDone({ link: r.link, domain: r.domain_added ? r.domain : null }),
  })
  const domain = address.includes('@') ? address.split('@').pop()!.trim().toLowerCase() : ''
  const newDomain = domain.includes('.') && !props.domains.includes(domain)

  function submit(e: FormEvent) {
    e.preventDefault()
    if (password !== confirm) {
      setLocalError("The passwords don't match.")
      return
    }
    setLocalError('')
    create.mutate()
  }
  const error = localError || (create.error ? create.error.message : '')

  return (
    <form className="card" onSubmit={submit}>
      <Logo />
      <h1>Create your mailbox</h1>
      <p className="muted">
        Ailabox comes with its own mail server, and your mail lives there. Choose the address
        you want: Ailabox sets it up on the server for you.
      </p>
      <label className="field">
        <span>Your email address</span>
        <input
          type="email"
          value={address}
          onChange={(e) => setAddress(e.target.value)}
          placeholder={`you@${props.suggested ?? 'example.com'}`}
          autoComplete="off"
          autoFocus
          required
        />
        {newDomain && (
          <small className="muted">
            {domain} isn't on this server yet. Ailabox will add it and show you the DNS
            records to publish for it.
          </small>
        )}
      </label>
      <Field
        label="Password for mail apps"
        type="password"
        value={password}
        onChange={setPassword}
        autoComplete="new-password"
        hint="Phones and mail programs such as Thunderbird sign in with your address and this password. It's separate from your Ailabox password. At least 8 characters."
      />
      <Field
        label="Confirm password"
        type="password"
        value={confirm}
        onChange={setConfirm}
        autoComplete="new-password"
      />
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      <button type="submit" className="primary" disabled={create.isPending}>
        {create.isPending ? 'Creating…' : 'Create mailbox'}
      </button>
      <p className="muted small">
        Moving from Gmail, Proton or another provider? Create your mailbox here first, then
        import your old mail into it.
      </p>
      {props.hasExisting && (
        <button type="button" className="link small" onClick={props.onUseExisting}>
          Use a mailbox that's already on this server
        </button>
      )}
    </form>
  )
}

function UseExisting(props: { existing: string[]; onDone: (d: Done) => void; onBack: () => void }) {
  const [address, setAddress] = useState(props.existing[0])
  const link = useMutation({
    mutationFn: async () => unwrap(await api.POST('/api/v1/mailbox', { body: { address } })),
    onSuccess: (r) => props.onDone({ link: r, domain: null }),
  })
  return (
    <form
      className="card"
      onSubmit={(e) => {
        e.preventDefault()
        link.mutate()
      }}
    >
      <Logo />
      <h1>Use an existing mailbox</h1>
      <p className="muted">
        These mailboxes are on your mail server but not used by anyone in Ailabox. Ailabox
        shows and sorts the mail that's already in it; nothing is deleted.
      </p>
      <label className="field">
        <span>Mailbox</span>
        <select value={address} onChange={(e) => setAddress(e.target.value)}>
          {props.existing.map((a) => (
            <option key={a}>{a}</option>
          ))}
        </select>
      </label>
      {link.error && (
        <p className="error" role="alert">
          {link.error.message}
        </p>
      )}
      <button type="submit" className="primary" disabled={link.isPending}>
        {link.isPending ? 'Connecting…' : 'Use this mailbox'}
      </button>
      <button type="button" className="link small" onClick={props.onBack}>
        Create a new mailbox instead
      </button>
    </form>
  )
}

function Ready({ done }: { done: Done }) {
  const qc = useQueryClient()
  // Entering the app; a settings tab opens through the same launch link the app uses.
  const finish = (settings?: 'domains' | 'import') => {
    if (settings) window.history.replaceState(null, '', `/?settings=${settings}`)
    qc.setQueryData(['mailbox-link'], done.link)
  }
  return (
    <div className="card">
      <Logo />
      <h1>Your mailbox is ready</h1>
      <p>
        <strong>{done.link.email_address}</strong> is set up.
      </p>
      <ol className="setup-steps">
        {done.domain && (
          <li>
            <strong>Publish the DNS records for {done.domain}</strong>
            <span className="muted small">
              Until then, mail can't reach you and other servers may treat yours as spam.
            </span>
            <button onClick={() => finish('domains')}>Show the DNS records</button>
          </li>
        )}
        <li>
          <strong>Bring your old mail</strong>
          <span className="muted small">
            From Gmail, Proton (through Proton Mail Bridge), any IMAP server, or mbox and
            Maildir files.
          </span>
          <button onClick={() => finish('import')}>Import mail</button>
        </li>
      </ol>
      <button className="primary" onClick={() => finish()}>
        Go to your inbox
      </button>
      <p className="muted small">
        You can {done.domain ? 'do both' : 'do this'} later: Import mail is in your account menu (your initial at the
        top){done.domain ? ', domains in the Administration menu (the gear)' : ''}.
      </p>
    </div>
  )
}
