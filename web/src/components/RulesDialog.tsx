import { useMutation, useQueryClient } from '@tanstack/react-query'
import { useEffect, useState } from 'react'
import { api, unwrap, type Mailbox, type Rule, type RuleAction } from '../api/client'
import { labelOptions, labelPath } from '../lib/labels'
import { refreshMail } from '../lib/mail'
import { ACTION_LABELS, useMatchCount, useRules } from '../lib/views'

interface Props {
  labels: Mailbox[]
  /** Open straight into a new rule with this search filled in. */
  initialQuery?: string
  initialActions?: RuleAction[]
  onShowMatches: (q: string) => void
  onClose: () => void
}

type Draft = { id?: string; name: string; query: string; actions: RuleAction[]; stop: boolean }

export function RulesDialog({ labels, initialQuery, initialActions, onShowMatches, onClose }: Props) {
  const qc = useQueryClient()
  const rules = useRules()
  const [editing, setEditing] = useState<Draft | null>(
    initialQuery ? { name: '', query: initialQuery, actions: initialActions ?? [], stop: false } : null,
  )
  const [notice, setNotice] = useState('')

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => e.key === 'Escape' && onClose()
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [onClose])

  const refresh = () => qc.invalidateQueries({ queryKey: ['rules'] })
  const toggle = useMutation({
    mutationFn: async (r: Rule) =>
      unwrap(
        await api.PATCH('/api/v1/rules/{rule_id}', {
          params: { path: { rule_id: r.id } },
          body: { enabled: !r.enabled },
        }),
      ),
    onSuccess: refresh,
  })
  const remove = useMutation({
    mutationFn: async (r: Rule) =>
      unwrap(await api.DELETE('/api/v1/rules/{rule_id}', { params: { path: { rule_id: r.id } } })),
    onSuccess: refresh,
  })
  const reorder = useMutation({
    mutationFn: async (ids: string[]) =>
      unwrap(await api.POST('/api/v1/rules/reorder', { body: { ids } })),
    onSuccess: refresh,
  })
  const applyNow = useMutation({
    mutationFn: async (r: Rule) =>
      unwrap(await api.POST('/api/v1/rules/{rule_id}/apply', { params: { path: { rule_id: r.id } } })),
    onSuccess: (out, r) => {
      setNotice(
        `"${r.name}" changed ${out.changed.toLocaleString()} messages` +
          (out.capped ? ' (the newest 10,000; apply again for more).' : '.'),
      )
      refreshMail(qc)
    },
    onError: (e) => setNotice(e.message),
  })

  const list = rules.data ?? []
  const move = (index: number, delta: number) => {
    const ids = list.map((r) => r.id)
    const [id] = ids.splice(index, 1)
    ids.splice(index + delta, 0, id)
    reorder.mutate(ids)
  }

  return (
    <div className="overlay" onMouseDown={onClose}>
      <div
        className="dialog wide"
        role="dialog"
        aria-modal="true"
        aria-labelledby="rules-title"
        onMouseDown={(e) => e.stopPropagation()}
      >
        <header className="dialog-head">
          <h2 id="rules-title">Rules</h2>
          <button className="link" onClick={onClose}>
            Close
          </button>
        </header>
        {editing ? (
          <RuleEditor
            draft={editing}
            labels={labels}
            onShowMatches={onShowMatches}
            onDone={(message) => {
              setEditing(null)
              if (message) setNotice(message)
              refresh()
            }}
          />
        ) : (
          <>
            <p className="muted">
              Rules act on new mail as it arrives, in this order. Conditions use the same syntax as
              search.
            </p>
            {notice && (
              <p className="notice small" role="status">
                {notice}
              </p>
            )}
            <ol className="rule-list">
              {list.map((r, i) => (
                <li key={r.id} className={r.enabled ? 'rule' : 'rule disabled'}>
                  <div className="rule-main">
                    <label className="rule-toggle" title={r.enabled ? 'On' : 'Off'}>
                      <input type="checkbox" checked={r.enabled} onChange={() => toggle.mutate(r)} />
                      <strong>{r.name}</strong>
                    </label>
                    <code className="rule-query">{r.query}</code>
                    <span className="muted small">
                      {r.actions.map((a) => actionText(a, labels)).join(', ')}
                      {r.stop ? ' · then stop' : ''}
                      {' · '}
                      {r.match_count ? `matched ${r.match_count.toLocaleString()}` : 'no matches yet'}
                    </span>
                  </div>
                  <div className="rule-buttons">
                    <button className="icon" disabled={i === 0} onClick={() => move(i, -1)} aria-label="Move up">
                      ↑
                    </button>
                    <button
                      className="icon"
                      disabled={i === list.length - 1}
                      onClick={() => move(i, 1)}
                      aria-label="Move down"
                    >
                      ↓
                    </button>
                    <button
                      className="link small"
                      onClick={() => setEditing({ id: r.id, name: r.name, query: r.query, actions: r.actions, stop: r.stop })}
                    >
                      Edit
                    </button>
                    <button
                      className="link small"
                      disabled={applyNow.isPending}
                      onClick={() => {
                        if (window.confirm(`Apply "${r.name}" to all existing mail that matches it?`)) {
                          applyNow.mutate(r)
                        }
                      }}
                    >
                      Apply now
                    </button>
                    <button
                      className="link small danger"
                      onClick={() => window.confirm(`Delete the rule "${r.name}"?`) && remove.mutate(r)}
                    >
                      Delete
                    </button>
                  </div>
                </li>
              ))}
              {list.length === 0 && <li className="muted">No rules yet.</li>}
            </ol>
            <button className="primary" onClick={() => setEditing({ name: '', query: '', actions: [], stop: false })}>
              New rule
            </button>
          </>
        )}
      </div>
    </div>
  )
}

function actionText(a: RuleAction, labels: Mailbox[]): string {
  const box = a.type === 'add_label' ? labels.find((l) => l.id === a.mailbox_id) : undefined
  if (a.type === 'add_label') return `label ${box ? labelPath(box, labels) : '?'}`
  return ACTION_LABELS[a.type].toLowerCase()
}

function RuleEditor(props: {
  draft: Draft
  labels: Mailbox[]
  onShowMatches: (q: string) => void
  onDone: (message?: string) => void
}) {
  const [name, setName] = useState(props.draft.name)
  const [query, setQuery] = useState(props.draft.query)
  const [debounced, setDebounced] = useState(props.draft.query)
  const [stop, setStop] = useState(props.draft.stop)
  const has = (t: string) => props.draft.actions.some((a) => a.type === t)
  const [flags, setFlags] = useState({
    read: has('read'),
    star: has('star'),
    archive: has('archive'),
  })
  const [move, setMove] = useState<'' | 'spam' | 'trash'>(
    has('trash') ? 'trash' : has('spam') ? 'spam' : '',
  )
  const [labelId, setLabelId] = useState(
    props.draft.actions.find((a) => a.type === 'add_label')?.mailbox_id ?? '',
  )

  useEffect(() => {
    const t = setTimeout(() => setDebounced(query), 300)
    return () => clearTimeout(t)
  }, [query])
  const count = useMatchCount(debounced)

  const actions: RuleAction[] = [
    ...(labelId ? [{ type: 'add_label' as const, mailbox_id: labelId }] : []),
    ...(flags.read ? [{ type: 'read' as const }] : []),
    ...(flags.star ? [{ type: 'star' as const }] : []),
    ...(flags.archive && !move ? [{ type: 'archive' as const }] : []),
    ...(move ? [{ type: move }] : []),
  ]

  const save = useMutation({
    mutationFn: async () => {
      const body = { name: name.trim() || query.trim(), query: query.trim(), actions, stop }
      if (props.draft.id) {
        return unwrap(
          await api.PATCH('/api/v1/rules/{rule_id}', {
            params: { path: { rule_id: props.draft.id } },
            body,
          }),
        )
      }
      return unwrap(await api.POST('/api/v1/rules', { body: { ...body, enabled: true } }))
    },
    onSuccess: (r) => props.onDone(`Saved "${r.name}". It applies to new mail from now on.`),
  })

  return (
    <form
      className="rule-editor"
      onSubmit={(e) => {
        e.preventDefault()
        save.mutate()
      }}
    >
      <label className="field">
        <span>When new mail matches</span>
        <input
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          placeholder='e.g. from:shop.example OR subject:"your order"'
          autoFocus={!props.draft.query}
          required
        />
        <small className="muted">
          {count.data
            ? `${count.data.messages.toLocaleString()} existing messages match. `
            : debounced
              ? 'Counting… '
              : ''}
          {debounced && (
            <button type="button" className="link small" onClick={() => props.onShowMatches(query)}>
              Show them
            </button>
          )}
        </small>
      </label>
      <fieldset className="rule-actions">
        <legend>Do this</legend>
        <label>
          <span>Add label</span>
          <select value={labelId} onChange={(e) => setLabelId(e.target.value)}>
            <option value="">(none)</option>
            {labelOptions(props.labels, props.labels).map(({ box: l, path }) => (
              <option key={l.id} value={l.id}>
                {path}
              </option>
            ))}
          </select>
        </label>
        {(['read', 'star', 'archive'] as const).map((k) => (
          <label key={k} className="check">
            <input
              type="checkbox"
              checked={flags[k]}
              disabled={k === 'archive' && !!move}
              onChange={(e) => setFlags({ ...flags, [k]: e.target.checked })}
            />
            {ACTION_LABELS[k]}
          </label>
        ))}
        <label>
          <span>Move to</span>
          <select value={move} onChange={(e) => setMove(e.target.value as '' | 'spam' | 'trash')}>
            <option value="">(leave it)</option>
            <option value="spam">Spam</option>
            <option value="trash">Trash</option>
          </select>
        </label>
        <label className="check">
          <input type="checkbox" checked={stop} onChange={(e) => setStop(e.target.checked)} />
          Then stop: later rules don't see this mail
        </label>
      </fieldset>
      <label className="field">
        <span>Name</span>
        <input value={name} onChange={(e) => setName(e.target.value)} placeholder="(the search)" />
      </label>
      {save.error && <p className="error">{save.error.message}</p>}
      <div className="inline-fields">
        <button type="submit" className="primary" disabled={!query.trim() || actions.length === 0 || save.isPending}>
          {props.draft.id ? 'Save rule' : 'Create rule'}
        </button>
        <button type="button" className="link" onClick={() => props.onDone()}>
          Cancel
        </button>
      </div>
    </form>
  )
}
