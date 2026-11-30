import { useMutation, useQueryClient } from '@tanstack/react-query'
import { useState, type FormEvent } from 'react'
import { ApiError, api, unwrap } from '../api/client'
import { Logo } from './Logo'

export function Field(props: {
  label: string
  type?: string
  value: string
  onChange: (v: string) => void
  autoComplete?: string
  hint?: string
  autoFocus?: boolean
  inputMode?: 'numeric'
}) {
  return (
    <label className="field">
      <span>{props.label}</span>
      <input
        type={props.type ?? 'text'}
        value={props.value}
        onChange={(e) => props.onChange(e.target.value)}
        autoComplete={props.autoComplete}
        autoFocus={props.autoFocus}
        inputMode={props.inputMode}
        required
      />
      {props.hint && <small className="muted">{props.hint}</small>}
    </label>
  )
}

export function SetupScreen() {
  const qc = useQueryClient()
  const [token, setToken] = useState('')
  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  const [confirm, setConfirm] = useState('')
  const [localError, setLocalError] = useState('')

  const create = useMutation({
    mutationFn: async () =>
      unwrap(
        await api.POST('/api/v1/setup/admin', {
          body: { setup_token: token, username, password },
        }),
      ),
    onSuccess: async () => {
      await qc.invalidateQueries()
    },
  })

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
    <main className="center-screen">
      <form className="card" onSubmit={submit}>
        <Logo />
        <h1>Set up Ailabox</h1>
        <p className="muted">
          Create the administrator account. The setup token is printed in the API log; run{' '}
          <code>docker compose logs api</code> to find it.
        </p>
        <Field label="Setup token" value={token} onChange={setToken} autoComplete="off" autoFocus />
        <Field label="User name" value={username} onChange={setUsername} autoComplete="username" />
        <Field
          label="Password"
          type="password"
          value={password}
          onChange={setPassword}
          autoComplete="new-password"
          hint="At least 12 characters."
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
          {create.isPending ? 'Creating…' : 'Create administrator'}
        </button>
      </form>
    </main>
  )
}

export function LoginScreen() {
  const qc = useQueryClient()
  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  const [code, setCode] = useState('')
  const [needsCode, setNeedsCode] = useState(false)

  const login = useMutation({
    mutationFn: async () =>
      unwrap(
        await api.POST('/api/v1/auth/login', {
          body: { username, password, totp_code: needsCode ? code : null },
        }),
      ),
    onSuccess: (user) => qc.setQueryData(['me'], user),
    onError: (e) => {
      if (e instanceof ApiError && e.message === 'totp_required') setNeedsCode(true)
    },
  })

  const error =
    login.error && !(login.error instanceof ApiError && login.error.message === 'totp_required')
      ? login.error.message
      : ''

  return (
    <main className="center-screen">
      <form
        className="card"
        onSubmit={(e) => {
          e.preventDefault()
          login.mutate()
        }}
      >
        <Logo />
        <h1>Sign in</h1>
        <p className="muted small">Alpha version: expect bugs, and don&apos;t rely on it for important mail yet.</p>
        {!needsCode ? (
          <>
            <Field
              label="User name"
              value={username}
              onChange={setUsername}
              autoComplete="username"
              autoFocus
            />
            <Field
              label="Password"
              type="password"
              value={password}
              onChange={setPassword}
              autoComplete="current-password"
            />
          </>
        ) : (
          <Field
            label="Two-factor code"
            value={code}
            onChange={setCode}
            autoComplete="one-time-code"
            inputMode="numeric"
            hint="The 6-digit code from your authenticator app."
            autoFocus
          />
        )}
        {error && (
          <p className="error" role="alert">
            {error}
          </p>
        )}
        <button type="submit" className="primary" disabled={login.isPending}>
          {login.isPending ? 'Signing in…' : needsCode ? 'Verify' : 'Sign in'}
        </button>
        {needsCode && (
          <button
            type="button"
            className="link"
            onClick={() => {
              setNeedsCode(false)
              setCode('')
              login.reset()
            }}
          >
            Back
          </button>
        )}
      </form>
    </main>
  )
}
