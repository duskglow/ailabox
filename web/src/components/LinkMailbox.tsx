import { useMutation, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import { api, unwrap, type User } from '../api/client'
import { Logo } from './Logo'

/** Shown after sign-in until this account is linked to a Stalwart mailbox. */
export function LinkMailbox({ user }: { user: User }) {
  const qc = useQueryClient()
  const [address, setAddress] = useState('')
  const link = useMutation({
    mutationFn: async () => unwrap(await api.POST('/api/v1/mailbox', { body: { address } })),
    onSuccess: (data) => qc.setQueryData(['mailbox-link'], data),
  })

  return (
    <main className="center-screen">
      <form
        className="card"
        onSubmit={(e) => {
          e.preventDefault()
          link.mutate()
        }}
      >
        <Logo />
        <h1>Connect your mailbox</h1>
        {user.is_admin ? (
          <>
            <p className="muted">
              Enter the address of an account on your mail server. Ailabox will index its
              mail. Nothing is changed or deleted.
            </p>
            <label className="field">
              <span>Email address</span>
              <input
                type="email"
                value={address}
                onChange={(e) => setAddress(e.target.value)}
                placeholder="you@example.com"
                autoFocus
                required
              />
            </label>
            {link.error && (
              <p className="error" role="alert">
                {link.error.message}
              </p>
            )}
            <button type="submit" className="primary" disabled={link.isPending}>
              {link.isPending ? 'Connecting…' : 'Connect'}
            </button>
          </>
        ) : (
          <p className="muted">Ask your administrator to connect a mailbox to your account.</p>
        )}
      </form>
    </main>
  )
}
