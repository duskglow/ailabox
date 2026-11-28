import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useEffect, useState } from 'react'
import { api, unwrap, type RuleHint } from '../api/client'
import type { components } from '../api/schema'
import { shortDate } from '../lib/format'
import { refreshMail } from '../lib/mail'

type Group = components['schemas']['GroupOut']
type Scope = 'inbox' | 'unlabelled'

const PERIODS: [string, number | null][] = [
  ['the last 3 months', 90],
  ['the last year', 365],
  ['the last 5 years', 1825],
  ['all of it', null],
]
const LEVELS: [string, number][] = [
  ['50% sure or more', 0.5],
  ['70% sure or more', 0.7],
  ['80% sure or more', 0.8],
  ['90% sure or more', 0.9],
]

const pct = (n: number) => `${Math.round(n * 100)}%`

interface Props {
  /** Show matching mail in the message list. */
  onShowMessages: (query: string) => void
  onMakeRule: (hint: RuleHint) => void
  onClose: () => void
}

/** Sort the mail you already have: a pass that suggests labels for existing mail, and
 * reviewing the suggestions a group (one label, one sender) at a time. */
export function SortDialog({ onShowMessages, onMakeRule, onClose }: Props) {
  const qc = useQueryClient()
  const [scope, setScope] = useState<Scope>('inbox')
  const [sinceDays, setSinceDays] = useState<number | null>(365)
  const [useLlm, setUseLlm] = useState(false)
  const [minConfidence, setMinConfidence] = useState(0.7)
  const [notice, setNotice] = useState<{ text: string; hint?: RuleHint | null } | null>(null)

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => e.key === 'Escape' && onClose()
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [onClose])

  const estimate = useQuery({
    queryKey: ['sort-estimate', scope, sinceDays],
    queryFn: async () =>
      unwrap(
        await api.GET('/api/v1/sorting/estimate', {
          params: { query: { scope, since_days: sinceDays ?? undefined } },
        }),
      ),
  })
  const run = useQuery({
    queryKey: ['sort-run'],
    queryFn: async () => unwrap(await api.GET('/api/v1/sorting/runs/current')),
    refetchInterval: (q) => (q.state.data?.status === 'running' ? 3000 : false),
  })
  const running = run.data?.status === 'running'
  const groups = useQuery({
    queryKey: ['sort-groups', minConfidence],
    queryFn: async () =>
      unwrap(await api.GET('/api/v1/sorting/groups', { params: { query: { min_confidence: minConfidence } } })),
    refetchInterval: running ? 10000 : false,
  })

  const start = useMutation({
    mutationFn: async () =>
      unwrap(
        await api.POST('/api/v1/sorting/runs', {
          body: { scope, since_days: sinceDays, use_llm: useLlm && !!estimate.data?.llm },
        }),
      ),
    onSuccess: (r) => qc.setQueryData(['sort-run'], r),
  })
  const cancel = useMutation({
    mutationFn: async (id: string) =>
      unwrap(await api.POST('/api/v1/sorting/runs/{run_id}/cancel', { params: { path: { run_id: id } } })),
    onSuccess: (r) => qc.setQueryData(['sort-run'], r),
  })
  const decide = useMutation({
    mutationFn: async ({ g, decision }: { g: Group; decision: 'accept' | 'reject' }) => {
      // Accepting labels up to a thousand messages per request; keep going until done.
      let changed = 0
      for (;;) {
        const out = unwrap(
          await api.POST('/api/v1/sorting/groups/decide', {
            body: { mailbox_id: g.mailbox_id, sender: g.sender, decision, min_confidence: minConfidence },
          }),
        )
        changed += out.changed
        if (decision === 'reject' || out.remaining === 0 || out.changed === 0) return { ...out, changed }
      }
    },
    onSuccess: (out, { g, decision }) => {
      setNotice({
        text:
          decision === 'accept'
            ? `Labelled ${out.changed.toLocaleString()} messages from ${g.sender} as ${g.label}.`
            : `Dismissed ${out.changed.toLocaleString()} suggestions for ${g.sender}.`,
        hint: out.rule_hint,
      })
      void qc.invalidateQueries({ queryKey: ['sort-groups'] })
      void qc.invalidateQueries({ queryKey: ['labels-ai'] })
      if (decision === 'accept') refreshMail(qc)
    },
  })

  const est = estimate.data
  const r = run.data

  return (
    <div className="overlay" onMouseDown={onClose}>
      <div
        className="dialog wide sort-dialog"
        role="dialog"
        aria-modal="true"
        aria-labelledby="sort-title"
        onMouseDown={(e) => e.stopPropagation()}
      >
        <header className="dialog-head">
          <h2 id="sort-title">Sort the mail you already have</h2>
          <button className="link" onClick={onClose}>
            Close
          </button>
        </header>
        <p className="muted">
          Ailabox compares each message with mail you've already labelled and suggests a label for
          it. Nothing is filed until you say so: you review the suggestions below a group at a time,
          one label and one sender per group.
        </p>

        <section className="settings-section">
          <h3>Look for suggestions</h3>
          {est && !est.embeddings ? (
            <p className="notice small">
              This needs an embedding model, which compares messages with each other. See the AI
              providers guide to set one up.
            </p>
          ) : (
            <form
              className="import-form"
              onSubmit={(e) => {
                e.preventDefault()
                setNotice(null)
                start.mutate()
              }}
            >
              <div role="radiogroup" aria-label="Which mail">
                <label>
                  <input type="radio" checked={scope === 'inbox'} onChange={() => setScope('inbox')} /> Mail in
                  my inbox
                </label>
                <label>
                  <input type="radio" checked={scope === 'unlabelled'} onChange={() => setScope('unlabelled')} />{' '}
                  All mail that has no label yet (inbox, archive and anywhere else)
                </label>
              </div>
              <label className="field">
                <span>How far back</span>
                <select
                  value={String(sinceDays ?? '')}
                  onChange={(e) => setSinceDays(e.target.value ? Number(e.target.value) : null)}
                >
                  {PERIODS.map(([text, days]) => (
                    <option key={text} value={String(days ?? '')}>
                      {text}
                    </option>
                  ))}
                </select>
              </label>
              {est?.llm && (
                <label className="check-row small">
                  <input type="checkbox" checked={useLlm} onChange={(e) => setUseLlm(e.target.checked)} /> Also ask
                  the language model when similar mail doesn't settle it, and flag recent mail that needs a
                  reply. Slower: roughly {est.llm_hours.toLocaleString()} more hours for this much mail.
                </label>
              )}
              {est && (
                <p className="small">
                  {est.messages.toLocaleString()} messages to look at.{' '}
                  {est.embedded < est.messages && (
                    <span className="muted">
                      {est.embedded.toLocaleString()} are indexed so far; the rest are done as indexing
                      catches up.
                    </span>
                  )}
                </p>
              )}
              {est &&
                (est.labels_ready === 0 ? (
                  <p className="notice small">
                    None of your labels has 3 messages yet, so there's nothing to learn from. Label some
                    mail first, or import mail that already has labels or folders.
                  </p>
                ) : (
                  <p className="muted small">
                    Suggestions come from your {est.labels_ready} label{est.labels_ready === 1 ? '' : 's'} with
                    at least 3 messages. The more mail a label has, the better its suggestions.
                  </p>
                ))}
              <div className="inline-fields">
                <button type="submit" className="primary" disabled={start.isPending || !est?.messages}>
                  {running ? 'Start over with these settings' : 'Start'}
                </button>
                {start.error && <span className="error small">{start.error.message}</span>}
              </div>
            </form>
          )}
          {r && (
            <div className="sort-run" role="status">
              {r.status === 'running' ? (
                <>
                  <progress max={Math.max(r.total, 1)} value={r.processed} />
                  <span className="small">
                    Looked at {r.processed.toLocaleString()} of {r.total.toLocaleString()} ·{' '}
                    {r.suggested.toLocaleString()} suggestions
                    {r.waiting && <span className="muted"> · waiting for indexing to catch up</span>}
                  </span>
                  <button className="link small" onClick={() => cancel.mutate(r.id)} disabled={cancel.isPending}>
                    Stop
                  </button>
                </>
              ) : (
                <span className="small muted">
                  {r.status === 'done' ? 'Last pass finished' : 'Last pass stopped'} {shortDate(r.finished_at ?? r.created_at)}:
                  looked at {r.processed.toLocaleString()} messages and made {r.suggested.toLocaleString()}{' '}
                  suggestions.
                </span>
              )}
            </div>
          )}
        </section>

        <section className="settings-section">
          <div className="sort-review-head">
            <h3>Review</h3>
            <select
              aria-label="Show suggestions"
              value={String(minConfidence)}
              onChange={(e) => setMinConfidence(Number(e.target.value))}
            >
              {LEVELS.map(([text, v]) => (
                <option key={v} value={String(v)}>
                  {text}
                </option>
              ))}
            </select>
          </div>
          {notice && (
            <p className="notice small" role="status">
              {notice.text}{' '}
              {notice.hint && (
                <button className="link small" onClick={() => onMakeRule(notice.hint!)}>
                  Make a rule so future mail from {notice.hint.query.slice(5)} is labelled {notice.hint.label}
                </button>
              )}
            </p>
          )}
          {decide.error && <p className="error small">{decide.error.message}</p>}
          {groups.data && (
            <p className="muted small">
              {groups.data.pending === 0
                ? running
                  ? 'No suggestions at this level yet. They appear here as the pass goes.'
                  : 'No suggestions waiting at this level.'
                : `${groups.data.pending.toLocaleString()} suggestions waiting, biggest groups first.`}
            </p>
          )}
          <ul className="sort-groups">
            {groups.data?.groups.map((g) => (
              <li key={`${g.mailbox_id}|${g.sender}`} className="sort-group">
                <div className="sort-group-main">
                  <div>
                    <strong>{g.label}</strong> <span className="muted">for mail from</span> <strong>{g.sender}</strong>
                  </div>
                  <div className="muted small">
                    {g.count.toLocaleString()} message{g.count === 1 ? '' : 's'} ·{' '}
                    {g.min_confidence === g.avg_confidence
                      ? `${pct(g.avg_confidence)} sure`
                      : `${pct(g.min_confidence)}–${pct(g.avg_confidence)} sure (lowest–average)`}
                  </div>
                  <ul className="sort-samples small">
                    {g.samples.map((s) => (
                      <li key={s.message_id}>
                        {s.subject || '(no subject)'} <span className="muted">· {shortDate(s.received_at)}</span>
                      </li>
                    ))}
                  </ul>
                </div>
                <div className="sort-group-buttons">
                  <button
                    className="primary"
                    disabled={decide.isPending}
                    onClick={() => decide.mutate({ g, decision: 'accept' })}
                  >
                    {g.count === 1 ? 'Label it' : `Label all ${g.count.toLocaleString()}`}
                  </button>
                  <button disabled={decide.isPending} onClick={() => decide.mutate({ g, decision: 'reject' })}>
                    Not this label
                  </button>
                  <button className="link small" onClick={() => onShowMessages(`has:suggestion from:${g.sender}`)}>
                    Show messages
                  </button>
                </div>
              </li>
            ))}
          </ul>
        </section>
      </div>
    </div>
  )
}
