import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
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
  if (me.data.must_set_up_2fa) return <TwoFactorRequired user={me.data} />
  return <SignedIn user={me.data} />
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
