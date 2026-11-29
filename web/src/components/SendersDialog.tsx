import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useEffect, useMemo, useState } from 'react'
import { api, unwrap } from '../api/client'
import type { components } from '../api/schema'
import { shortDate } from '../lib/format'
import { refreshMail } from '../lib/mail'

type Sender = components['schemas']['SenderOut']
type Decision = 'keep' | 'low' | 'spam'
type Show = 'undecided' | 'low' | 'spam' | 'keep' | 'all'
type Sort = 'count' | 'unread' | 'recent'

const PAGE = 200
const SHOW: [Show, string][] = [
  ['undecided', 'Not decided yet'],
  ['low', 'Low priority'],
  ['spam', 'Spam'],
  ['keep', 'Kept'],
  ['all', 'Everyone'],
]
const DECISION_TEXT: Record<Decision, string> = { low: 'Low priority', spam: 'Spam', keep: 'Kept' }
const CATEGORY_TEXT: Record<string, string> = {
  personal: 'Personal',
  transactional: 'Receipts & accounts',
  notification: 'Notifications',
  newsletter: 'Newsletter',
  marketing: 'Marketing',
  spam: 'Looks like spam',
}

interface Props {
  onShowMail: (query: string) => void
  onClose: () => void
}

type Progress = { label: string; done: number; total: number }

/** Mail grouped by sender, biggest first, with a decision per sender: low priority, spam
 * or keep. Decisions apply to mail already here (in batches) and to new mail. */
export function SendersDialog({ onShowMail, onClose }: Props) {
  const qc = useQueryClient()
  const [show, setShow] = useState<Show>('undecided')
  const [sort, setSort] = useState<Sort>('count')
  const [byAddress, setByAddress] = useState(false)
  const [search, setSearch] = useState('')
  const [q, setQ] = useState('')
  const [pages, setPages] = useState(1)
  const [selected, setSelected] = useState<Set<string>>(new Set())
  const [progress, setProgress] = useState<Progress | null>(null)
  const [notice, setNotice] = useState('')
  const [error, setError] = useState('')

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => e.key === 'Escape' && !progress && onClose()
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [onClose, progress])
  useEffect(() => {
    const t = setTimeout(() => setQ(search.trim()), 300)
    return () => clearTimeout(t)
  }, [search])

  const list = useQuery({
    queryKey: ['senders', show, sort, byAddress, q, pages],
    queryFn: async () =>
      unwrap(
        await api.GET('/api/v1/senders', {
          params: {
            query: { show, sort, by: byAddress ? 'address' : 'domain', q, limit: PAGE * pages, offset: 0 },
          },
        }),
      ),
    placeholderData: (prev) => prev,
    refetchInterval: (query) => (query.state.data?.senders.some((s) => s.category_pending) ? 4000 : false),
  })
  const senders = useMemo(() => list.data?.senders ?? [], [list.data])
  const chosen = senders.filter((s) => selected.has(s.key))
  const refresh = () => {
    setSelected(new Set())
    void qc.invalidateQueries({ queryKey: ['senders'] })
    refreshMail(qc)
  }
  const resetView = (fn: () => void) => {
    fn()
    setPages(1)
    setSelected(new Set())
  }

  /** Decide for each sender in turn, filing their mail a thousand messages at a time. */
  async function decide(targets: Sender[], decision: Decision | null) {
    setError('')
    setNotice('')
    const total = targets.reduce((n, s) => n + s.count, 0)
    let done = 0
    let moved = 0
    let current = ''
    try {
      for (const s of targets) {
        current = s.key
        setProgress({ label: s.key, done, total })
        for (;;) {
          const out = unwrap(
            await api.POST('/api/v1/senders/decide', { body: { key: s.key, decision } }),
          )
          moved += out.changed
          setProgress({ label: s.key, done: done + (s.count - out.remaining), total })
          if (out.remaining === 0 || out.changed === 0) break
        }
        done += s.count
      }
      const who = targets.length === 1 ? targets[0].key : `${targets.length.toLocaleString()} senders`
      setNotice(
        decision === null
          ? `Cleared the decision for ${who}. Mail already filed stays where it is.`
          : decision === 'keep'
            ? `Keeping mail from ${who}.`
            : `${DECISION_TEXT[decision]}: ${who}. Moved ${moved.toLocaleString()} messages; new mail from ${targets.length === 1 ? 'them' : 'these senders'} goes there too.`,
      )
    } catch (e) {
      setError(`Stopped at ${current}: ${(e as Error).message}. Running it again carries on where it stopped.`)
    } finally {
      setProgress(null)
      refresh()
    }
  }

  const categorize = useMutation({
    mutationFn: async (keys: string[]) =>
      unwrap(await api.POST('/api/v1/senders/categorize', { body: { keys } })),
    onSuccess: (r) => {
      setNotice(`Asking the language model about ${r.queued.toLocaleString()} senders; categories appear as they come in.`)
      setSelected(new Set())
      void qc.invalidateQueries({ queryKey: ['senders'] })
    },
    onError: (e) => setError(e.message),
  })
  const unsubscribe = useMutation({
    mutationFn: async (s: Sender) =>
      unwrap(
        await api.POST('/api/v1/messages/{message_id}/unsubscribe', {
          params: { path: { message_id: s.unsubscribe_message_id! } },
        }),
      ),
    onSuccess: (r, s) =>
      setNotice(r.done ? `Unsubscribed from ${s.key}.` : `${s.key} answered with an error (${r.status}).`),
    onError: (e) => setError(e.message),
  })

  const busy = progress !== null
  const allShown = senders.length > 0 && senders.every((s) => selected.has(s.key))
  const toggle = (key: string) =>
    setSelected((old) => {
      const next = new Set(old)
      if (next.has(key)) next.delete(key)
      else next.add(key)
      return next
    })
  const selectedMail = chosen.reduce((n, s) => n + s.count, 0)

  return (
    <div className="overlay" onMouseDown={() => !busy && onClose()}>
      <div
        className="dialog wide senders-dialog"
        role="dialog"
        aria-modal="true"
        aria-labelledby="senders-title"
        onMouseDown={(e) => e.stopPropagation()}
      >
        <header className="dialog-head">
          <h2 id="senders-title">Senders</h2>
          <button className="link" onClick={onClose} disabled={busy}>
            Close
          </button>
        </header>
        <p className="muted small">
          Everyone who sends you mail, biggest first. Decide once per sender: <strong>Low priority</strong>{' '}
          labels their mail and takes it out of the inbox, <strong>Spam</strong> moves it to spam, and{' '}
          <strong>Keep</strong> marks them as fine. A decision covers their mail already here and new mail as
          it arrives.
        </p>

        <div className="senders-controls">
          <select aria-label="Which senders" value={show} onChange={(e) => resetView(() => setShow(e.target.value as Show))}>
            {SHOW.map(([v, t]) => (
              <option key={v} value={v}>
                {t}
              </option>
            ))}
          </select>
          <input
            type="search"
            placeholder="Find a sender"
            aria-label="Find a sender"
            value={search}
            onChange={(e) => resetView(() => setSearch(e.target.value))}
          />
          <select aria-label="Order" value={sort} onChange={(e) => resetView(() => setSort(e.target.value as Sort))}>
            <option value="count">Most mail</option>
            <option value="unread">Most unread</option>
            <option value="recent">Latest</option>
          </select>
          <label className="check-row small">
            <input type="checkbox" checked={byAddress} onChange={(e) => resetView(() => setByAddress(e.target.checked))} />{' '}
            Each address separately
          </label>
        </div>

        {list.data && (
          <p className="muted small">
            {list.data.total.toLocaleString()} sender{list.data.total === 1 ? '' : 's'} ·{' '}
            {list.data.messages.toLocaleString()} messages
            {list.isFetching && ' · updating…'}
          </p>
        )}
        {list.error && <p className="error small">{list.error.message}</p>}
        {notice && (
          <p className="notice small" role="status">
            {notice}
          </p>
        )}
        {error && <p className="error small">{error}</p>}

        {progress && (
          <div className="senders-progress" role="status">
            <progress max={Math.max(progress.total, 1)} value={progress.done} />
            <span className="small">
              {progress.label}: {progress.done.toLocaleString()} of {progress.total.toLocaleString()} messages
            </span>
          </div>
        )}

        {chosen.length > 0 && !busy && (
          <div className="senders-bulk">
            <span className="small">
              {chosen.length.toLocaleString()} selected · {selectedMail.toLocaleString()} messages
            </span>
            <button className="primary" onClick={() => void decide(chosen, 'low')}>
              Low priority
            </button>
            <button onClick={() => void decide(chosen, 'spam')}>Spam</button>
            <button onClick={() => void decide(chosen, 'keep')}>Keep</button>
            {list.data?.llm && (
              <button onClick={() => categorize.mutate(chosen.map((s) => s.key))} disabled={categorize.isPending}>
                Suggest categories
              </button>
            )}
            <button className="link small" onClick={() => setSelected(new Set())}>
              Clear
            </button>
          </div>
        )}

        <table className="senders-table">
          <thead>
            <tr>
              <th>
                <input
                  type="checkbox"
                  aria-label="Select every sender shown"
                  checked={allShown}
                  disabled={busy || senders.length === 0}
                  onChange={() => setSelected(allShown ? new Set() : new Set(senders.map((s) => s.key)))}
                />
              </th>
              <th>Sender</th>
              <th>Mail</th>
              <th>Latest</th>
              <th />
            </tr>
          </thead>
          <tbody>
            {senders.map((s) => (
              <tr key={s.key} className={selected.has(s.key) ? 'selected' : undefined}>
                <td>
                  <input
                    type="checkbox"
                    aria-label={`Select ${s.key}`}
                    checked={selected.has(s.key)}
                    disabled={busy}
                    onChange={() => toggle(s.key)}
                  />
                </td>
                <td className="sender-who">
                  <strong>{s.key}</strong>
                  {s.name && <span className="muted small"> {s.name}</span>}
                  <div className="sender-badges">
                    {s.addresses > 1 && <span className="badge">{s.addresses} addresses</span>}
                    {s.replied && <span className="badge ok">You've written to them</span>}
                    {s.on_list && <span className="badge">Mailing list</span>}
                    {s.category_pending ? (
                      <span className="badge muted">Asking…</span>
                    ) : (
                      s.category && (
                        <span className={`badge category ${s.category}`} title={s.category_reason ?? undefined}>
                          {CATEGORY_TEXT[s.category] ?? s.category}
                        </span>
                      )
                    )}
                    {s.decision && <span className="badge decision">{DECISION_TEXT[s.decision as Decision]}</span>}
                  </div>
                </td>
                <td className="small">
                  {s.count.toLocaleString()}
                  {s.unread > 0 && (
                    <div className="muted">
                      {s.unread === s.count ? 'none read' : `${s.unread.toLocaleString()} unread`}
                    </div>
                  )}
                </td>
                <td className="small">{shortDate(s.last)}</td>
                <td className="sender-actions">
                  {s.decision ? (
                    <button className="link small" disabled={busy} onClick={() => void decide([s], null)}>
                      Undo
                    </button>
                  ) : (
                    <>
                      <button className="small" disabled={busy} onClick={() => void decide([s], 'low')}>
                        Low priority
                      </button>
                      <button className="small" disabled={busy} onClick={() => void decide([s], 'spam')}>
                        Spam
                      </button>
                      <button className="small" disabled={busy} onClick={() => void decide([s], 'keep')}>
                        Keep
                      </button>
                    </>
                  )}
                  <button className="link small" onClick={() => onShowMail(`from:${s.key}`)}>
                    Show mail
                  </button>
                  {s.unsubscribe_message_id && (
                    <button
                      className="link small"
                      disabled={unsubscribe.isPending}
                      onClick={() =>
                        window.confirm(`Ask ${s.key} to stop sending you mail? Their server is contacted directly.`) &&
                        unsubscribe.mutate(s)
                      }
                    >
                      Unsubscribe
                    </button>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
        {list.data && senders.length === 0 && !list.isFetching && (
          <p className="muted small">{show === 'undecided' ? 'Every sender has a decision.' : 'No senders here.'}</p>
        )}
        {list.data && senders.length < list.data.total && (
          <button className="link" disabled={list.isFetching} onClick={() => setPages((p) => p + 1)}>
            Show more ({(list.data.total - senders.length).toLocaleString()} left)
          </button>
        )}
      </div>
    </div>
  )
}
