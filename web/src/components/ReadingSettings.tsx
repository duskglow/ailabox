import { useMutation, useQueryClient } from '@tanstack/react-query'
import { api, unwrap } from '../api/client'
import { usePreferences } from '../lib/mail'

/** How the mail list shows messages: grouped into conversations, or one by one. */
export function ReadingSettings() {
  const qc = useQueryClient()
  const prefs = usePreferences()
  const save = useMutation({
    mutationFn: async (conversations: boolean) =>
      unwrap(await api.PATCH('/api/v1/preferences', { body: { conversations } })),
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
          onChange={(e) => save.mutate(e.target.checked)}
        />{' '}
        Group messages into conversations
      </label>
      <p className="muted small">
        A conversation is a message and its replies, yours included. It shows in the list once, where its latest
        message is, with how many messages it has. Turned off, each message is its own row.
      </p>
      {save.error && <p className="error small">{save.error.message}</p>}
    </section>
  )
}
