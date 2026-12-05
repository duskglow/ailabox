import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import { api, unwrap } from '../api/client'
import type { components } from '../api/schema'

type Config = components['schemas']['AIConfigOut']
type ConfigIn = components['schemas']['AIConfigIn']
type Check = components['schemas']['AICheckOut']
type Result = Check['embeddings']

const EMBEDDING_PROVIDERS: [ConfigIn['embedding_provider'], string][] = [
  ['none', 'Off'],
  ['ollama', 'Ollama'],
  ['openai_compatible', 'An OpenAI-compatible server (llama.cpp, vLLM, LM Studio…)'],
]
const LLM_PROVIDERS: [ConfigIn['llm_provider'], string][] = [
  ['none', 'Off'],
  ['ollama', 'Ollama'],
  ['openai_compatible', 'An OpenAI-compatible server (llama.cpp, vLLM, LM Studio…)'],
  ['anthropic', 'Claude (Anthropic, a cloud service)'],
]

/** Administration → AI: where embeddings and the language model run, and what the model may read. */
export function AISettings() {
  const config = useQuery({
    queryKey: ['ai-config'],
    queryFn: async () => unwrap(await api.GET('/api/v1/admin/ai')),
  })
  if (config.isPending) return <p className="muted">Loading…</p>
  if (config.isError) return <p className="error">{config.error.message}</p>
  return <AIForm key={JSON.stringify(config.data)} config={config.data} />
}

function toForm(c: Config): ConfigIn {
  return {
    embedding_provider: c.embedding_provider,
    embedding_model: c.embedding_model,
    embedding_url: c.embedding_url,
    embedding_api_key: null,
    llm_provider: c.llm_provider,
    llm_model: c.llm_model,
    llm_url: c.llm_url,
    api_key: null,
    ollama_url: c.ollama_url,
    llm_temperature: c.llm_temperature,
    llm_disable_thinking: c.llm_disable_thinking,
    llm_classification: c.llm_classification,
    suggest_labels: c.suggest_labels,
    today_briefing: c.today_briefing,
    today_hide_scams: c.today_hide_scams,
  }
}

function AIForm({ config }: { config: Config }) {
  const qc = useQueryClient()
  const [form, setForm] = useState<ConfigIn>(() => toForm(config))
  const [checked, setChecked] = useState<Check | null>(null)
  const [notice, setNotice] = useState('')
  const set = <K extends keyof ConfigIn>(k: K, v: ConfigIn[K]) => {
    setChecked(null)
    setNotice('')
    setForm((f) => ({ ...f, [k]: v }))
  }
  const check = useMutation({
    mutationFn: async () => unwrap(await api.POST('/api/v1/admin/ai/check', { body: form })),
    onSuccess: setChecked,
  })
  const save = useMutation({
    mutationFn: async () => unwrap(await api.PUT('/api/v1/admin/ai', { body: form })),
    onSuccess: (c) => {
      qc.setQueryData(['ai-config'], c)
      void qc.invalidateQueries({ queryKey: ['labels-ai'] })
      setNotice('Saved. Ailabox uses the new settings within a few seconds; nothing needs restarting.')
    },
  })
  const reset = useMutation({
    mutationFn: async () => unwrap(await api.DELETE('/api/v1/admin/ai')),
    onSuccess: (c) => {
      qc.setQueryData(['ai-config'], c)
      setNotice("Back to the configuration file's settings.")
    },
  })
  const busy = check.isPending || save.isPending || reset.isPending
  const error = check.error ?? save.error ?? reset.error
  const embeddingChanged =
    config.embedding_provider !== 'none' &&
    form.embedding_provider !== 'none' &&
    form.embedding_model.trim() !== '' &&
    form.embedding_model.trim() !== config.embedding_model
  const cloud = form.llm_provider === 'anthropic'

  return (
    <form
      className="ai-form"
      onSubmit={(e) => {
        e.preventDefault()
        save.mutate()
      }}
    >
      <p className="muted small">
        Everything AI in Ailabox is optional. Choose where it runs; nothing is sent anywhere until it's set up
        here.{' '}
        {config.source === 'file'
          ? 'These settings come from the configuration file (or the defaults) until you save them here.'
          : 'These settings were saved here.'}
      </p>

      <section className="settings-section">
        <h3>Search by meaning and label suggestions</h3>
        <p className="muted small">
          An embedding model turns each message into numbers, so similar mail can be found and suggested. It's
          small and runs well on your own hardware.
        </p>
        <label className="field">
          <span>Embedding model runs on</span>
          <select
            value={form.embedding_provider}
            onChange={(e) => set('embedding_provider', e.target.value as ConfigIn['embedding_provider'])}
          >
            {EMBEDDING_PROVIDERS.map(([v, t]) => (
              <option key={v} value={v}>
                {t}
              </option>
            ))}
          </select>
        </label>
        {form.embedding_provider === 'ollama' && (
          <OllamaUrl value={form.ollama_url} onChange={(v) => set('ollama_url', v)} />
        )}
        {form.embedding_provider === 'openai_compatible' && (
          <div className="ai-grid">
            <label className="field">
              <span>Server address</span>
              <input
                value={form.embedding_url}
                onChange={(e) => set('embedding_url', e.target.value)}
                placeholder="http://gpu-box.lan:8081"
              />
            </label>
            <Secret
              label="API key, if it needs one"
              saved={config.has_embedding_api_key}
              value={form.embedding_api_key}
              onChange={(v) => set('embedding_api_key', v)}
            />
          </div>
        )}
        {form.embedding_provider !== 'none' && (
          <label className="field">
            <span>Model</span>
            <input
              value={form.embedding_model}
              onChange={(e) => set('embedding_model', e.target.value)}
              placeholder="nomic-embed-text"
            />
            {embeddingChanged && (
              <small className="notice">
                A different embedding model means embedding all your mail again, which takes a while for a large
                mailbox. Search by meaning and suggestions improve as it goes.
              </small>
            )}
          </label>
        )}
        {config.embedding_provider !== 'none' && config.messages > 0 && (
          <p className="muted small">
            {config.embedded.toLocaleString()} of {config.messages.toLocaleString()} messages embedded with{' '}
            {config.embedding_model}.
          </p>
        )}
      </section>

      <section className="settings-section">
        <h3>Language model</h3>
        <p className="muted small">
          Used to understand searches written in plain words, answer questions about your mail (Ask), suggest
          categories for senders, and help sort mail. A capable model needs a good GPU, or a cloud service.
        </p>
        <label className="field">
          <span>Language model runs on</span>
          <select
            value={form.llm_provider}
            onChange={(e) => set('llm_provider', e.target.value as ConfigIn['llm_provider'])}
          >
            {LLM_PROVIDERS.map(([v, t]) => (
              <option key={v} value={v}>
                {t}
              </option>
            ))}
          </select>
        </label>
        {form.llm_provider === 'ollama' && <OllamaUrl value={form.ollama_url} onChange={(v) => set('ollama_url', v)} />}
        {form.llm_provider === 'openai_compatible' && (
          <label className="field">
            <span>Server address</span>
            <input
              value={form.llm_url}
              onChange={(e) => set('llm_url', e.target.value)}
              placeholder="http://gpu-box.lan:8080"
            />
          </label>
        )}
        {form.llm_provider !== 'none' && (
          <div className="ai-grid">
            <label className="field">
              <span>Model</span>
              <input
                value={form.llm_model}
                onChange={(e) => set('llm_model', e.target.value)}
                placeholder={cloud ? config.default_claude_model : 'qwen3:14b'}
              />
            </label>
            {form.llm_provider !== 'ollama' && (
              <Secret
                label={cloud ? 'Anthropic API key' : 'API key, if it needs one'}
                saved={config.has_api_key}
                value={form.api_key}
                onChange={(v) => set('api_key', v)}
              />
            )}
          </div>
        )}
        {form.llm_provider !== 'none' && !cloud && (
          <details className="small">
            <summary>Advanced</summary>
            <div className="ai-grid">
              <label className="field">
                <span>Temperature (empty: the server's default)</span>
                <input
                  type="number"
                  min={0}
                  max={2}
                  step={0.1}
                  value={form.llm_temperature ?? ''}
                  onChange={(e) => set('llm_temperature', e.target.value === '' ? null : Number(e.target.value))}
                />
              </label>
            </div>
            <label className="check-row">
              <input
                type="checkbox"
                checked={form.llm_disable_thinking}
                onChange={(e) => set('llm_disable_thinking', e.target.checked)}
              />{' '}
              Ask models that "think" first (such as Qwen3) to answer straight away. Much faster; turn off if the
              server rejects it.
            </label>
          </details>
        )}
      </section>

      <section className="settings-section">
        <h3>What AI may do with your mail</h3>
        <label className="check-row small">
          <input
            type="checkbox"
            checked={form.suggest_labels}
            onChange={(e) => set('suggest_labels', e.target.checked)}
          />{' '}
          Suggest labels for new mail by comparing it with mail you've labelled. Uses the embedding model only.
        </label>
        <label className="check-row small">
          <input
            type="checkbox"
            checked={form.llm_classification}
            disabled={form.llm_provider === 'none'}
            onChange={(e) => set('llm_classification', e.target.checked)}
          />{' '}
          Let the language model read my mail (subjects and excerpts), to help sort it, suggest categories for
          senders, point out mail that needs a reply or action, judge whether it looks like a scam, and write the
          one-line notes Today is built from.
        </label>
        <label className="check-row small">
          <input
            type="checkbox"
            checked={form.today_briefing}
            onChange={(e) => set('today_briefing', e.target.checked)}
          />{' '}
          Write a short summary of the day's mail in Today. Built from those notes, so it needs the option above.
        </label>
        <label className="check-row small">
          <input
            type="checkbox"
            checked={form.today_hide_scams}
            onChange={(e) => set('today_hide_scams', e.target.checked)}
          />{' '}
          Leave likely scams out of Today. They're counted there, and stay in your mail.
        </label>
        {cloud && form.llm_classification && (
          <p className="notice small">
            With this on, excerpts of your incoming mail are sent to Anthropic. Only turn it on if you're happy
            for them to read your mail.
          </p>
        )}
        {cloud && !form.llm_classification && (
          <p className="muted small">
            Without it, Claude only sees what you type into search and Ask, and the excerpts Ask quotes from.
          </p>
        )}
      </section>

      {checked && <CheckResults checked={checked} />}
      {notice && (
        <p className="notice small" role="status">
          {notice}
        </p>
      )}
      {error && <p className="error small">{error.message}</p>}
      <div className="inline-fields">
        <button type="button" disabled={busy} onClick={() => check.mutate()}>
          {check.isPending ? 'Checking…' : 'Check'}
        </button>
        <button type="submit" className="primary" disabled={busy}>
          Save
        </button>
        {config.source === 'app' && (
          <button
            type="button"
            className="link small"
            disabled={busy}
            onClick={() =>
              window.confirm("Forget the settings saved here and use the configuration file's?") && reset.mutate()
            }
          >
            Use the configuration file's settings
          </button>
        )}
      </div>
      <p className="muted small">
        Check tries the settings above without saving them: it embeds a few invented sentences and asks the
        language model a short question.
      </p>
    </form>
  )
}

function OllamaUrl({ value, onChange }: { value: string; onChange: (v: string) => void }) {
  return (
    <label className="field">
      <span>Ollama address</span>
      <input value={value} onChange={(e) => onChange(e.target.value)} placeholder="http://ollama:11434" />
    </label>
  )
}

function Secret(props: {
  label: string
  saved: boolean
  value: string | null | undefined
  onChange: (v: string | null) => void
}) {
  return (
    <label className="field">
      <span>{props.label}</span>
      <input
        type="password"
        autoComplete="off"
        value={props.value ?? ''}
        placeholder={props.saved ? 'Saved (unchanged)' : ''}
        onChange={(e) => props.onChange(e.target.value === '' && props.saved ? null : e.target.value)}
      />
      {props.saved && (
        <button type="button" className="link small" onClick={() => props.onChange('')}>
          Remove the saved key
        </button>
      )}
    </label>
  )
}

function CheckResults({ checked }: { checked: Check }) {
  const row = (label: string, r: Result) => (
    <li key={label + r.message} className={r.ok ? 'ai-ok' : 'ai-bad'}>
      <strong>
        {r.configured ? (r.ok ? '✓' : '✕') : '–'} {label}:
      </strong>{' '}
      {r.message}
    </li>
  )
  return (
    <ul className="ai-results small" role="status">
      {row('Embeddings', checked.embeddings)}
      {checked.llm.map((r) => row('Language model', r))}
    </ul>
  )
}
