import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import { ApiError, api, unwrap, type User } from './api/client'
import { LoginScreen, SetupScreen } from './components/AuthScreens'
import { Logo } from './components/Logo'
import { MailboxSetup } from './components/MailboxSetup'
import { TwoFactor } from './components/SettingsDialog'
import { Shell } from './components/Shell'

export default function App() {
  const setup = useQuery({
    queryKey: ['setup'],
    queryFn: async () => unwrap(await api.GET('/api/v1/setup')),
    // Ride out a server restart (e.g. during an upgrade) before showing an error.
    retry: 6,
    retryDelay: (attempt) => Math.min(1000 * 2 ** attempt, 8000),
  })
  const me = useQuery({
    queryKey: ['me'],
    enabled: setup.data?.needs_setup === false,
    retry: false,
    queryFn: async () => {
      try {
        return unwrap(await api.GET('/api/v1/auth/me'))
      } catch (e) {
        if (e instanceof ApiError && e.status === 401) return null
        throw e
      }
    },
  })

  if (setup.isError || me.isError) {
    return (
      <main className="center-screen">
        <div className="card">
          <h1>Can't reach Ailabox</h1>
          <p className="muted">The API isn't responding. Check that the server is running.</p>
          <button onClick={() => window.location.reload()}>Try again</button>
        </div>
      </main>
    )
  }
  if (setup.isPending || (setup.data.needs_setup === false && me.isPending)) {
    return <main className="center-screen" aria-busy="true" />
  }
  if (setup.data.needs_setup) return <SetupScreen />
  if (!me.data) return <LoginScreen />
  if (me.data.must_change_password) return <ChoosePassword user={me.data} />
  if (me.data.must_set_up_2fa) return <TwoFactorRequired user={me.data} />
  return <SignedIn user={me.data} />
}

/** Signed in with a temporary password from an administrator: choose your own first. */
function ChoosePassword({ user }: { user: User }) {
  const qc = useQueryClient()
  const [password, setPassword] = useState('')
  const [again, setAgain] = useState('')
  const change = useMutation({
    mutationFn: async () =>
      unwrap(await api.POST('/api/v1/auth/password', { body: { current_password: '', new_password: password } })),
    onSuccess: () => qc.invalidateQueries({ queryKey: ['me'] }),
  })
  const signOut = useMutation({
    mutationFn: async () => unwrap(await api.POST('/api/v1/auth/logout')),
    onSettled: () => qc.setQueryData(['me'], null),
  })
  const mismatch = again !== '' && again !== password
  return (
    <main className="center-screen">
      <form
        className="card"
        onSubmit={(e) => {
          e.preventDefault()
          if (!mismatch) change.mutate()
        }}
      >
        <Logo />
        <h1>Choose your password</h1>
        <p className="muted">
          Welcome, {user.username}. You signed in with a temporary password; choose one of your own (at least 12
          characters) to continue.
        </p>
        <label className="field">
          <span>New password</span>
          <input
            type="password"
            autoComplete="new-password"
            minLength={12}
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            required
            autoFocus
          />
        </label>
        <label className="field">
          <span>Again</span>
          <input
            type="password"
            autoComplete="new-password"
            value={again}
            onChange={(e) => setAgain(e.target.value)}
            required
          />
        </label>
        {mismatch && <p className="error small">The two don't match.</p>}
        {change.error && <p className="error small">{change.error.message}</p>}
        <button type="submit" className="primary" disabled={change.isPending || mismatch}>
          Save and continue
        </button>
        <button type="button" className="link" onClick={() => signOut.mutate()}>
          Sign out
        </button>
      </form>
    </main>
  )
}

/** Two-step sign-in is required and not set up yet: that's all this account can do. */
function TwoFactorRequired({ user }: { user: User }) {
  const qc = useQueryClient()
  const signOut = useMutation({
    mutationFn: async () => unwrap(await api.POST('/api/v1/auth/logout')),
    onSettled: () => qc.setQueryData(['me'], null),
  })
  return (
    <main className="center-screen">
      <div className="card">
        <Logo />
        <h1>Set up two-step sign-in</h1>
        <p className="muted">
          Your administrator requires an authenticator app (such as Aegis, 2FAS or your password manager) for every
          sign-in. Set it up to continue.
        </p>
        <TwoFactor user={user} />
        <button className="link" onClick={() => signOut.mutate()}>
          Sign out
        </button>
      </div>
    </main>
  )
}

function SignedIn({ user }: { user: User }) {
  const link = useQuery({
    queryKey: ['mailbox-link'],
    queryFn: async () => unwrap(await api.GET('/api/v1/mailbox')),
  })
  if (link.isPending) return <main className="center-screen" aria-busy="true" />
  if (link.isError) {
    return (
      <main className="center-screen">
        <div className="card">
          <h1>Something went wrong</h1>
          <p className="error">{link.error.message}</p>
        </div>
      </main>
    )
  }
  if (!link.data.linked) return <MailboxSetup user={user} />
  return <Shell user={user} />
}
