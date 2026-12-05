import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useEffect, useState } from 'react'
import { api, unwrap } from '../api/client'
import type { components } from '../api/schema'
import { shortDate } from '../lib/format'
import { refreshMail } from '../lib/mail'

type Today = components['schemas']['TodayOut']
type Item = components['schemas']['TodayItem']
type Subscription = components['schemas']['TodaySubscription']

const TZ = Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC'

interface Props {
  openThreadId: string | null
  onOpen: (threadId: string) => void
  onSearch: (query: string) => void
  onSenders: () => void
}

function time(iso: string): string {
  return new Date(iso).toLocaleTimeString(undefined, { hour: 'numeric', minute: '2-digit' })
}

function count(n: number, one: string, many: string): string {
  return `${n.toLocaleString()} ${n === 1 ? one : many}`
}

function who(i: Item): string {
  return i.from_name || i.from_email
}

/** The day's mail as a briefing: a written summary with links to the messages, what
 * needs you, subscriptions and junk. Everything stays in the mailbox; this only reads. */
export function TodayView({ openThreadId, onOpen, onSearch, onSenders }: Props) {
  const qc = useQueryClient()
  const [notice, setNotice] = useState('')
  const today = useQuery({
    queryKey: ['today', TZ],
    queryFn: async (): Promise<Today> =>
      unwrap(await api.GET('/api/v1/today', { params: { query: { tz: TZ } } })),
    refetchInterval: 60_000,
  })
  // Opening Today marks what's here as seen, for "new" next time. Once per visit.
  useEffect(() => {
    void api.POST('/api/v1/today/seen', { body: { tz: TZ } })
  }, [])

  const done = useMutation({
    mutationFn: async (i: Item) =>
      unwrap(await api.POST('/api/v1/today/done', { body: { message_id: i.id } })),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ['today'] })
      refreshMail(qc)
    },
    onError: (e) => setNotice(e.message),
  })
  const decide = useMutation({
    mutationFn: async ({ s, decision }: { s: Subscription; decision: 'low' | 'spam' }) => {
      for (;;) {
        const out = unwrap(
          await api.POST('/api/v1/senders/decide', { body: { key: s.key, decision } }),
        )
        if (out.remaining === 0 || out.changed === 0) return
      }
    },
    onSuccess: (_, { s, decision }) => {
      setNotice(
        decision === 'low'
          ? `Mail from ${s.name} now goes to Low priority.`
          : `Mail from ${s.name} now goes to spam.`,
      )
      void qc.invalidateQueries({ queryKey: ['today'] })
      refreshMail(qc)
    },
    onError: (e) => setNotice(e.message),
  })
  const unsubscribe = useMutation({
    mutationFn: async (s: Subscription) =>
      unwrap(
        await api.POST('/api/v1/messages/{message_id}/unsubscribe', {
          params: { path: { message_id: s.latest_id } },
        }),
      ),
    onSuccess: (r, s) =>
      setNotice(r.done ? `Unsubscribed from ${s.name}.` : `${s.name} answered with an error (${r.status}).`),
    onError: (e, s) => setNotice(`${s.name}: ${e.message} Open their latest message to unsubscribe there.`),
  })

  if (today.isPending) return <section className="list today"><div className="empty muted">Loading…</div></section>
  if (today.isError)
    return (
      <section className="list today">
        <div className="empty error">{today.error.message}</div>
      </section>
    )
  const t = today.data
  const dayName = new Date(`${t.day}T12:00:00`).toLocaleDateString(undefined, {
    weekday: 'long',
    month: 'long',
    day: 'numeric',
  })

  const row = (i: Item, extra?: React.ReactNode) => (
    <li key={i.id} className={i.thread_id === openThreadId ? 'today-item active' : 'today-item'}>
      <button className="today-open" onClick={() => onOpen(i.thread_id)}>
        <span className="today-who">
          {i.new && <span className="today-new" title="New since you last looked" aria-label="New" />}
          {who(i)}
        </span>
        <span className="today-subject">{i.subject || '(no subject)'}</span>
        <span className="today-when muted small">{i.carried ? shortDate(i.received_at) : time(i.received_at)}</span>
        {(i.note || i.digest) && <span className="today-note muted small">{i.note || i.digest}</span>}
        {i.risk_level !== 'ok' && (
          <span className="today-risk small" title={i.risk_reasons.join('\n')}>
            ⚠ {i.risk_level === 'scam' ? 'Likely scam' : 'Suspicious'}: {i.risk_reasons[0]}
          </span>
        )}
      </button>
      {extra}
    </li>
  )

  const today_ = t.needs_you.filter((i) => !i.carried)
  const carried = t.needs_you.filter((i) => i.carried)
  const needsIds = new Set(t.needs_you.map((i) => i.id))
  const otherMail = t.mail.filter((i) => !needsIds.has(i.id))

  return (
    <section className="list today" aria-label="Today">
      <header className="pane-head">
        <h2>Today</h2>
        <p className="muted small">{dayName}</p>
      </header>
      <div className="today-body">
        <p className="today-disclaimer small" role="note">
          {t.disclaimer}
        </p>
        {notice && (
          <p className="notice small" role="status">
            {notice}{' '}
            <button className="link small" onClick={() => setNotice('')}>
              Dismiss
            </button>
          </p>
        )}

        <section className="today-summary" aria-label="Summary">
          {t.summary.length > 0 ? (
            t.summary.map((p, n) => (
              <p key={n}>
                {p.sentences.map((s, k) => (
                  <span key={k}>
                    {s.text}
                    {s.refs.map((ref, j) => (
                      <button
                        key={ref.id}
                        className="today-ref"
                        onClick={() => onOpen(ref.thread_id)}
                        title="Open the message"
                      >
                        {j + 1}
                      </button>
                    ))}{' '}
                  </span>
                ))}
              </p>
            ))
          ) : (
            <p className="muted">
              {t.summary_status === 'off'
                ? 'The written summary is turned off (Settings → AI and translation).'
                : t.summary_status === 'no_model'
                  ? 'A written summary needs a language model that may read your mail (Settings → AI and translation; an administrator sets up the model).'
                  : t.summary_status === 'waiting'
                    ? 'The language model is unavailable right now; the summary will be written when it is back.'
                    : t.summary_status === 'writing'
                      ? 'The summary is being written…'
                      : t.total === 0
                        ? 'Nothing has arrived yet today.'
                        : 'Nothing today beyond what is listed below.'}
            </p>
          )}
          {t.summary_written_at && (
            <p className="muted small">
              Written at {time(t.summary_written_at)}
              {t.summary_omitted > 0 && `; ${count(t.summary_omitted, 'more message', 'more messages')} didn't fit`}.
            </p>
          )}
        </section>

        {t.needs_you.length > 0 && (
          <section aria-label="Needs you">
            <h3 className="today-heading">Needs you</h3>
            <ul className="today-list">
              {[...today_, ...carried].map((i) =>
                row(
                  i,
                  <button className="link small today-done" onClick={() => done.mutate(i)} disabled={done.isPending}>
                    Done
                  </button>,
                ),
              )}
            </ul>
            {t.needs_you_older > 0 && (
              <button className="link small" onClick={() => onSearch('(tag:needs-reply OR tag:needs-action OR is:starred) in:inbox -is:answered older_than:14d')}>
                {count(t.needs_you_older, 'older open item', 'older open items')}
              </button>
            )}
          </section>
        )}

        {otherMail.length > 0 && (
          <section aria-label="Other mail today">
            <h3 className="today-heading">Everything else today</h3>
            <ul className="today-list">{otherMail.map((i) => row(i))}</ul>
          </section>
        )}

        {t.scams.length > 0 && (
          <section aria-label="Likely scams">
            <h3 className="today-heading">Likely scams</h3>
            <ul className="today-list">{t.scams.map((i) => row(i))}</ul>
          </section>
        )}

        {t.subscriptions.length > 0 && (
          <section aria-label="Subscriptions">
            <h3 className="today-heading">Subscriptions</h3>
            <ul className="today-list">
              {t.subscriptions.map((s) => (
                <li key={s.key} className="today-item">
                  <button className="today-open" onClick={() => onOpen(s.latest_thread_id)}>
                    <span className="today-who">{s.name}</span>
                    <span className="today-subject">{s.latest_subject || '(no subject)'}</span>
                    <span className="today-when muted small">
                      {s.count > 1 ? `${s.count} today` : ''}
                    </span>
                  </button>
                  <span className="today-actions">
                    <button className="link small" onClick={() => unsubscribe.mutate(s)} disabled={unsubscribe.isPending}>
                      Unsubscribe
                    </button>
                    {s.decision !== 'low' && (
                      <button
                        className="link small"
                        onClick={() => decide.mutate({ s, decision: 'low' })}
                        disabled={decide.isPending}
                        title="This sender's mail gets the Low priority label and leaves the inbox, now and in future"
                      >
                        Low priority
                      </button>
                    )}
                    <button
                      className="link small"
                      onClick={() => decide.mutate({ s, decision: 'spam' })}
                      disabled={decide.isPending}
                    >
                      Spam
                    </button>
                  </span>
                </li>
              ))}
            </ul>
            <button className="link small" onClick={onSenders}>
              All senders…
            </button>
          </section>
        )}

        <section className="today-counts muted small" aria-label="Not shown">
          {t.junk > 0 && <p>{count(t.junk, 'junk message', 'junk messages')} today, not shown.</p>}
          {t.scams_hidden > 0 && (
            <p>
              {count(t.scams_hidden, 'likely scam', 'likely scams')} left out of this briefing.{' '}
              <button className="link small" onClick={() => onSearch('risk:scam newer_than:2d')}>
                View
              </button>
            </p>
          )}
          {t.earlier_unseen > 0 && (
            <p>
              {count(t.earlier_unseen, 'unread message', 'unread messages')} from earlier days.{' '}
              <button className="link small" onClick={() => onSearch('in:inbox is:unread older_than:1d')}>
                View
              </button>
            </p>
          )}
        </section>
      </div>
    </section>
  )
}
