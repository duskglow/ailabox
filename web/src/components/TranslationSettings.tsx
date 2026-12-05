import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import { api, unwrap } from '../api/client'
import type { components } from '../api/schema'

type Config = components['schemas']['ConfigOut']
type Pack = components['schemas']['PackOut']
type Mode = Config['mode']

const MODES: [Mode, string, string][] = [
  ['builtin', 'Built in', "Runs on this server's processor. Mail never leaves the server. Install the languages you need below."],
  ['llm', 'The language model', 'Uses the language model from the AI settings. No extra setup, but slower and less literal.'],
  ['remote', 'Another server', 'A LibreTranslate server, e.g. its CUDA build on a machine with a GPU.'],
  ['off', 'Off', "Messages are never offered a translation."],
]

function mb(bytes: number): string {
  return `${Math.round(bytes / 1_000_000)} MB`
}

/** Administration → Translation: how messages in other languages are translated. */
export function TranslationSettings() {
  const config = useQuery({
    queryKey: ['translation-config'],
    queryFn: async () => unwrap(await api.GET('/api/v1/admin/translation')),
    refetchInterval: (q) => (q.state.data?.installed.some((p) => p.installing) ? 2000 : false),
  })
  if (config.isPending) return <p className="muted">Loading…</p>
  if (config.isError) return <p className="error">{config.error.message}</p>
  return <Form key={`${config.data.mode}|${config.data.remote_url}|${config.data.target}`} config={config.data} />
}

function Form({ config }: { config: Config }) {
  const qc = useQueryClient()
  const [mode, setMode] = useState<Mode>(config.mode)
  const [url, setUrl] = useState(config.remote_url)
  const [key, setKey] = useState<string | null>(null)
  const [target, setTarget] = useState(config.target)
  const [read, setRead] = useState<string[]>(config.read_languages)
  const [viaLlm, setViaLlm] = useState<string[]>(config.llm_languages)
  const [notice, setNotice] = useState('')
  const names = config.languages

  const body = { mode, remote_url: url, remote_api_key: key, target, read_languages: read, llm_languages: viaLlm }
  const save = useMutation({
    mutationFn: async () => unwrap(await api.PUT('/api/v1/admin/translation', { body })),
    onSuccess: (c) => {
      qc.setQueryData(['translation-config'], c)
      void qc.invalidateQueries({ queryKey: ['message'] })
      void qc.invalidateQueries({ queryKey: ['translation-available'] })
      setNotice('Saved.')
    },
    onError: (e) => setNotice(e.message),
  })
  const check = useMutation({
    mutationFn: async () =>
      unwrap(await api.POST('/api/v1/admin/translation/check', { body: { mode, remote_url: url, remote_api_key: key } })),
    onSuccess: (r) => setNotice(r.message),
    onError: (e) => setNotice(e.message),
  })

  return (
    <form
      className="ai-form"
      onSubmit={(e) => {
        e.preventDefault()
        save.mutate()
      }}
    >
      <p className="muted small">
        Ailabox tells which language each message is written in. Mail in a language you don't read offers a
        translation when you open it; the original is always shown first, and nothing is translated until you ask.
      </p>

      <section className="settings-section">
        <h3>How to translate</h3>
        {MODES.filter(([m]) => m !== 'llm' || config.llm_available || mode === 'llm').map(([m, label, help]) => (
          <label key={m} className="check-row small">
            <input type="radio" name="mode" checked={mode === m} onChange={() => setMode(m)} /> <strong>{label}</strong>
            {': '}
            <span className="muted">{help}</span>
          </label>
        ))}
        {mode === 'remote' && (
          <div className="ai-grid">
            <label className="field">
              <span>Server address</span>
              <input value={url} onChange={(e) => setUrl(e.target.value)} placeholder="http://gpu-box.lan:5000" />
            </label>
            <label className="field">
              <span>API key {config.has_remote_api_key && key === null ? '(saved)' : '(if it needs one)'}</span>
              <input
                type="password"
                autoComplete="off"
                value={key ?? ''}
                placeholder={config.has_remote_api_key ? '••••••••' : ''}
                onChange={(e) => setKey(e.target.value)}
              />
            </label>
          </div>
        )}
      </section>

      <section className="settings-section">
        <h3>Languages</h3>
        <label className="field">
          <span>Translate into</span>
          <select value={target} onChange={(e) => setTarget(e.target.value)}>
            {Object.entries(names)
              .sort((a, b) => a[1].localeCompare(b[1]))
              .map(([c, n]) => (
                <option key={c} value={c}>
                  {n}
                </option>
              ))}
          </select>
        </label>
        <div className="field">
          <span>Languages I read (never offered a translation)</span>
          <LanguageChips names={names} chosen={read} onChange={setRead} label="Add a language I read" />
        </div>
        {config.llm_available && mode !== 'llm' && mode !== 'off' && (
          <div className="field">
            <span>Use the language model instead for</span>
            <p className="muted small">
              Small translation models do badly with some languages, Japanese, Korean and Chinese especially. The
              language model from the AI settings is slower but much better at them; its translations are marked.
            </p>
            <LanguageChips names={names} chosen={viaLlm} onChange={setViaLlm} label="Add a language for the language model" />
          </div>
        )}
      </section>

      <div className="inline-fields">
        <button type="submit" className="primary" disabled={save.isPending}>
          Save
        </button>
        <button type="button" onClick={() => check.mutate()} disabled={check.isPending}>
          {check.isPending ? 'Checking…' : 'Check'}
        </button>
      </div>
      {notice && (
        <p className="notice small" role="status">
          {notice}
        </p>
      )}

      {config.mode === 'builtin' && <Packs config={config} />}
    </form>
  )
}

function Packs({ config }: { config: Config }) {
  const qc = useQueryClient()
  const [error, setError] = useState('')
  const available = useQuery({
    queryKey: ['translation-available', config.target],
    queryFn: async () => unwrap(await api.GET('/api/v1/admin/translation/available')),
    refetchInterval: (q) => (q.state.data?.languages.some((p) => p.installing) ? 2000 : false),
  })
  const refresh = () => {
    void qc.invalidateQueries({ queryKey: ['translation-config'] })
    void qc.invalidateQueries({ queryKey: ['translation-available'] })
    void qc.invalidateQueries({ queryKey: ['message'] })
  }
  const install = useMutation({
    mutationFn: async (lang: string) =>
      unwrap(await api.POST('/api/v1/admin/translation/install', { body: { lang } })),
    onSuccess: refresh,
    onError: (e) => setError(e.message),
  })
  const remove = useMutation({
    mutationFn: async (key: string) =>
      unwrap(await api.DELETE('/api/v1/admin/translation/packs/{key}', { params: { path: { key } } })),
    onSuccess: refresh,
    onError: (e) => setError(e.message),
  })
  const installing = (p: Pack) => config.installed.find((x) => x.installing && x.source === p.source)

  return (
    <section className="settings-section">
      <h3>Installed languages</h3>
      <p className="muted small">
        Each language is a download of about 100 to 150 MB (open models from the Argos Translate project), kept on
        this server. A language used in the last ten minutes takes about 250 MB of memory.
      </p>
      {config.installed.length > 0 ? (
        <ul className="pack-list small">
          {config.installed.map((p) => (
            <li key={p.key}>
              {p.source_name} → {p.target_name}{' '}
              {p.installing ? (
                <span className="muted">
                  downloading{p.size ? ` ${mb(p.downloaded)} of ${mb(p.size)}` : '…'}
                </span>
              ) : p.error ? (
                <span className="error">failed: {p.error}</span>
              ) : null}{' '}
              <button type="button" className="link small" onClick={() => remove.mutate(p.key)}>
                {p.installed ? 'Remove' : 'Dismiss'}
              </button>
            </li>
          ))}
        </ul>
      ) : (
        <p className="muted small">None yet.</p>
      )}
      <h3>Add a language</h3>
      {available.isPending ? (
        <p className="muted small">Fetching the list of languages…</p>
      ) : available.isError ? (
        <p className="error small">{available.error.message}</p>
      ) : (
        <div className="chips">
          {available.data.languages
            .filter((p) => !p.installed)
            .map((p) => (
              <button
                key={p.key}
                type="button"
                className="chip"
                disabled={!!installing(p) || p.installing || install.isPending}
                onClick={() => install.mutate(p.source)}
                title={`Translate ${p.source_name} into ${config.languages[config.target] ?? config.target}`}
              >
                + {p.source_name}
              </button>
            ))}
        </div>
      )}
      {error && <p className="error small">{error}</p>}
    </section>
  )
}

function LanguageChips({
  names,
  chosen,
  onChange,
  label,
}: {
  names: Record<string, string>
  chosen: string[]
  onChange: (codes: string[]) => void
  label: string
}) {
  const langName = (c: string) => names[c] ?? c
  return (
    <div className="chips">
      {chosen.map((c) => (
        <span key={c} className="chip">
          {langName(c)}{' '}
          <button
            type="button"
            className="link small"
            aria-label={`Remove ${langName(c)}`}
            onClick={() => onChange(chosen.filter((x) => x !== c))}
          >
            ×
          </button>
        </span>
      ))}
      <select aria-label={label} value="" onChange={(e) => e.target.value && onChange([...chosen, e.target.value])}>
        <option value="">Add…</option>
        {Object.entries(names)
          .filter(([c]) => !chosen.includes(c))
          .sort((a, b) => a[1].localeCompare(b[1]))
          .map(([c, n]) => (
            <option key={c} value={c}>
              {n}
            </option>
          ))}
      </select>
    </div>
  )
}
