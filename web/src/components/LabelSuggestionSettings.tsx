import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { api, unwrap } from '../api/client'

const AUTO_LEVELS: [string, number | null][] = [
  ['Never', null],
  ['When 95% sure', 0.95],
  ['When 90% sure', 0.9],
  ['When 80% sure', 0.8],
]

/** Per-label suggestion switches and how each label's suggestions have fared. */
export function LabelSuggestionSettings() {
  const qc = useQueryClient()
  const labels = useQuery({
    queryKey: ['labels-ai'],
    queryFn: async () => unwrap(await api.GET('/api/v1/labels/ai')),
  })
  const save = useMutation({
    mutationFn: async (v: { id: string; suggest: boolean; auto: number | null }) =>
      unwrap(
        await api.PUT('/api/v1/labels/{mailbox_id}/ai', {
          params: { path: { mailbox_id: v.id } },
          body: { suggest: v.suggest, auto_apply_at: v.auto },
        }),
      ),
    onSuccess: () => qc.invalidateQueries({ queryKey: ['labels-ai'] }),
  })

  if (!labels.data?.length) return null
  return (
    <section className="settings-section">
      <h3>Label suggestions</h3>
      <p className="muted">
        New inbox mail is compared with mail you've already labelled. A label needs at least 3
        labelled messages before it's suggested. Applying automatically is off until you turn it
        on. For mail you already have, use <strong>Sort</strong> in the sidebar.
      </p>
      <table className="label-ai">
        <thead>
          <tr>
            <th>Label</th>
            <th>Suggest</th>
            <th>Apply automatically</th>
            <th>Track record</th>
          </tr>
        </thead>
        <tbody>
          {labels.data.map((l) => (
            <tr key={l.mailbox_id}>
              <td>
                {l.label}
                <div className="muted small">{l.examples} messages</div>
              </td>
              <td>
                <input
                  type="checkbox"
                  aria-label={`Suggest ${l.label}`}
                  checked={l.suggest}
                  onChange={(e) => save.mutate({ id: l.mailbox_id, suggest: e.target.checked, auto: l.auto_apply_at ?? null })}
                />
              </td>
              <td>
                <select
                  aria-label={`Apply ${l.label} automatically`}
                  disabled={!l.suggest}
                  value={String(l.auto_apply_at ?? '')}
                  onChange={(e) =>
                    save.mutate({
                      id: l.mailbox_id,
                      suggest: l.suggest,
                      auto: e.target.value ? Number(e.target.value) : null,
                    })
                  }
                >
                  {AUTO_LEVELS.map(([text, v]) => (
                    <option key={text} value={String(v ?? '')}>
                      {text}
                    </option>
                  ))}
                </select>
              </td>
              <td className="small muted">
                {l.accepted + l.rejected === 0
                  ? l.examples < 3
                    ? 'Needs more examples'
                    : 'No decisions yet'
                  : `${l.accepted} of ${l.accepted + l.rejected} accepted`}
                {l.auto ? ` · ${l.auto} applied automatically` : ''}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </section>
  )
}
