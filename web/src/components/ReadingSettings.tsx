import { useMutation, useQueryClient } from '@tanstack/react-query'
import { api, unwrap } from '../api/client'
import type { components } from '../api/schema'
import { usePreferences } from '../lib/mail'

type Patch = components['schemas']['PreferencesPatch']
type FirstView = NonNullable<Patch['first_view']>

const FIRST_VIEWS: [FirstView, string][] = [
  ['mail', 'The mail list'],
  ['today', 'Today'],
  ['days', 'Days'],
]

/** How the mail list shows messages, and which view the app opens on. */
export function ReadingSettings() {
  const qc = useQueryClient()
  const prefs = usePreferences()
  const save = useMutation({
    mutationFn: async (body: Patch) => unwrap(await api.PATCH('/api/v1/preferences', { body })),
    onSuccess: (p) => {
      qc.setQueryData(['preferences'], p)
      void qc.invalidateQueries({ queryKey: ['conversations'] })
    },
  })
  if (!prefs.data) return null
  return (
    <section className="settings-section">
      <h3>Reading</h3>
      <label className="check-row small">
        <input
          type="checkbox"
          checked={prefs.data.conversations}
          disabled={save.isPending}
          onChange={(e) => save.mutate({ conversations: e.target.checked })}
        />{' '}
        Group messages into conversations
      </label>
      <p className="muted small">
        A conversation is a message and its replies, yours included. It shows in the list once, where its latest
        message is, with how many messages it has. Turned off, each message is its own row.
      </p>
      <label className="small">
        Open on{' '}
        <select
          value={prefs.data.first_view}
          disabled={save.isPending}
          onChange={(e) => save.mutate({ first_view: e.target.value as FirstView })}
        >
          {FIRST_VIEWS.map(([value, name]) => (
            <option key={value} value={value}>
              {name}
            </option>
          ))}
        </select>
      </label>
      <p className="muted small">
        Days shows a card for each day, with what needs you first. The other views are always a click away.
      </p>
      {save.error && <p className="error small">{save.error.message}</p>}
    </section>
  )
}
