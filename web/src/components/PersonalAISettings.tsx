import { useChoose, useMySettings, type ManagedSetting } from '../lib/mySettings'
import { LanguageChips } from './LanguageChips'

/** Settings → AI: what AI may do with your own mail, and the languages you read. */
export function PersonalAISettings() {
  const mine = useMySettings()
  const choose = useChoose()
  if (mine.isPending) return <p className="muted">Loading…</p>
  if (mine.isError) return <p className="error">{mine.error.message}</p>
  const { settings, llm_configured: llm, languages } = mine.data
  const ai = settings.filter((s) => s.type === 'bool')
  const read = settings.find((s) => s.key === 'translate.read_languages')

  return (
    <div className="ai-form">
      <section className="settings-section">
        <h3>What AI may do with your mail</h3>
        {!llm && (
          <p className="muted small">
            No language model is set up on this server, so the options that need one do nothing for now.
          </p>
        )}
        {ai.map((s) => (
          <Toggle key={s.key} setting={s} busy={choose.isPending} onChange={(v) => choose.mutate({ [s.key]: v })} />
        ))}
      </section>
      {read && (
        <section className="settings-section">
          <h3>{read.label}</h3>
          <p className="muted small">{read.help}</p>
          {read.locked ? (
            <p className="small">
              {(read.value as string[]).map((c) => languages[c] ?? c).join(', ') || 'None'}{' '}
              <span className="muted">· Set by your administrator</span>
            </p>
          ) : (
            <>
              <LanguageChips
                names={languages}
                chosen={read.value as string[]}
                onChange={(codes) => choose.mutate({ [read.key]: codes })}
                label="Add a language I read"
              />
              {read.chosen && (
                <button className="link small" onClick={() => choose.mutate({ [read.key]: null })}>
                  Use the default ({(read.default as string[]).map((c) => languages[c] ?? c).join(', ') || 'none'})
                </button>
              )}
            </>
          )}
        </section>
      )}
      {choose.error && <p className="error small">{choose.error.message}</p>}
    </div>
  )
}

function Toggle({
  setting: s,
  busy,
  onChange,
}: {
  setting: ManagedSetting
  busy: boolean
  onChange: (value: boolean | null) => void
}) {
  return (
    <div className="managed-row">
      <label className="check-row small">
        <input
          type="checkbox"
          checked={s.value === true}
          disabled={s.locked || busy}
          onChange={(e) => onChange(e.target.checked)}
        />{' '}
        <span>
          <strong>{s.label}</strong>
          <span className="muted"> · {s.help}</span>
        </span>
      </label>
      <span className="managed-state muted small">
        {s.locked ? (
          'Set by your administrator'
        ) : s.chosen ? (
          <button className="link small" disabled={busy} onClick={() => onChange(null)}>
            Use the default ({s.default ? 'on' : 'off'})
          </button>
        ) : (
          `Default (${s.default ? 'on' : 'off'})`
        )}
      </span>
    </div>
  )
}
