import { useMutation, useQueryClient } from '@tanstack/react-query'
import { api, unwrap, type Preferences } from '../api/client'
import { usePreferences } from '../lib/mail'

const UNDO_CHOICES: Preferences['undo_seconds'][] = [0, 5, 10, 20, 30]

/** How long a sent message waits so it can be undone. */
export function SendingSettings() {
  const qc = useQueryClient()
  const prefs = usePreferences()
  const save = useMutation({
    mutationFn: async (undo: Preferences['undo_seconds']) =>
      unwrap(await api.PATCH('/api/v1/preferences', { body: { undo_seconds: undo } })),
    onSuccess: (p) => qc.setQueryData(['preferences'], p),
  })
  if (!prefs.data) return null
  return (
    <section className="settings-section">
      <h3>Sending</h3>
      <label className="inline-fields">
        <span>Undo send</span>
        <select
          value={prefs.data.undo_seconds}
          disabled={save.isPending}
          onChange={(e) => save.mutate(Number(e.target.value) as Preferences['undo_seconds'])}
        >
          {UNDO_CHOICES.map((s) => (
            <option key={s} value={s}>
              {s === 0 ? 'Off: send at once' : `${s} seconds`}
            </option>
          ))}
        </select>
      </label>
      <p className="muted small">
        Sent mail waits on the server this long, so <strong>Undo</strong> can still stop it.
      </p>
      {save.error && <p className="error small">{save.error.message}</p>}
    </section>
  )
}
