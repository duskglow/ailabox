import { useQuery } from '@tanstack/react-query'
import { ApiError, api, unwrap, type User } from './api/client'
import { LoginScreen, SetupScreen } from './components/AuthScreens'
import { MailboxSetup } from './components/MailboxSetup'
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
  return <SignedIn user={me.data} />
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
