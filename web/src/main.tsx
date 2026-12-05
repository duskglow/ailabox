import { MutationCache, QueryCache, QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import { ApiError } from './api/client'
import App from './App.tsx'
import './index.css'
import { registerServiceWorker } from './lib/pwa'

registerServiceWorker()

// An administrator required two-step sign-in while this person is signed in: ask the
// server again who they are, which shows the setup screen.
const onError = (e: Error) => {
  // Signed out elsewhere (disabled, a password reset): back to the sign-in screen.
  if (e instanceof ApiError && e.status === 401) {
    void queryClient.invalidateQueries({ queryKey: ['me'] })
    return
  }
  if (
    e instanceof ApiError &&
    e.status === 403 &&
    (e.message === 'two_factor_required' || e.message === 'password_change_required')
  ) {
    void queryClient.invalidateQueries({ queryKey: ['me'] })
  }
}

const queryClient: QueryClient = new QueryClient({
  queryCache: new QueryCache({ onError }),
  mutationCache: new MutationCache({ onError }),
  defaultOptions: {
    queries: { retry: 1, refetchOnWindowFocus: false },
  },
})

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <QueryClientProvider client={queryClient}>
      <App />
    </QueryClientProvider>
  </StrictMode>,
)
