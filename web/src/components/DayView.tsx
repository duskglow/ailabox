import { useInfiniteQuery } from '@tanstack/react-query'
import { useState } from 'react'
import { api, unwrap } from '../api/client'
import type { components } from '../api/schema'

type Days = components['schemas']['DaysOut']
type Card = components['schemas']['DayCard']
type Line = components['schemas']['DayLine']
type Ref = components['schemas']['DayRef']

const TZ = Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC'

// What each footer count is, for the lists it opens.
const FOOTER_NAMES: Record<string, string> = {
  scam: 'Likely scams',
  spam: 'Spam',
  unclassified: 'Unclassified',
  unread: 'Not read by a model',
  missing: 'Without a record yet',
}

interface Props {
  openThreadId: string | null
  onOpen: (threadId: string) => void
}

function time(iso: string): string {
  return new Date(iso).toLocaleTimeString(undefined, { hour: 'numeric', minute: '2-digit' })
}

function dayName(day: string): string {
  // Noon, so no time zone moves it to another date.
  const d = new Date(`${day}T12:00:00`)
  const today = new Date()
  const yesterday = new Date()
  yesterday.setDate(today.getDate() - 1)
  const same = (a: Date, b: Date) => a.toDateString() === b.toDateString()
  const name = d.toLocaleDateString(undefined, { weekday: 'long', month: 'long', day: 'numeric' })
  if (same(d, today)) return `Today · ${name}`
  if (same(d, yesterday)) return `Yesterday · ${name}`
  return name
}

function shortDay(day: string): string {
  return new Date(`${day}T12:00:00`).toLocaleDateString(undefined, { month: 'short', day: 'numeric' })
}

/** The messages behind a line or a count, each opening its conversation. */
function RefList({ refs, openThreadId, onOpen }: { refs: Ref[]; openThreadId: string | null } & Pick<Props, 'onOpen'>) {
  return (
    <ul className="day-refs">
      {refs.map((r) => (
        <li key={r.message_id}>
          <button
            className={r.thread_id === openThreadId ? 'day-ref active' : 'day-ref'}
            onClick={() => onOpen(r.thread_id)}
          >
            <span className="day-ref-time">{time(r.received_at)}</span>
            <span className="day-ref-who">{r.sender}</span>
            <span className="day-ref-subject">{r.subject}</span>
          </button>
        </li>
      ))}
    </ul>
  )
}

function LineRow({ line, openThreadId, onOpen }: { line: Line; openThreadId: string | null } & Pick<Props, 'onOpen'>) {
  const [open, setOpen] = useState(false)
  const many = line.refs.length > 1
  const active = line.refs.some((r) => r.thread_id === openThreadId)
  const classes = [
    'day-line',
    active && 'active',
    line.urgency === 'critical' && 'critical',
    line.urgency === 'high' && 'high',
    line.trust === 'suspicious' && 'suspicious',
  ]
  return (
    <li className={classes.filter(Boolean).join(' ')}>
      <button
        className="day-open"
        aria-expanded={many ? open : undefined}
        onClick={() => (many ? setOpen((v) => !v) : onOpen(line.refs[0].thread_id))}
      >
        {line.trust === 'suspicious' && (
          <span className="day-warn" title="Suspicious: it may not be who it says">
            ⚠{' '}
          </span>
        )}
        {line.label && <span className="day-label">{line.label}: </span>}
        <span className="day-text">{line.text}</span>
        {line.detail && <span className="day-detail"> · {line.detail}</span>}
        <span className="day-meta">
          {line.state === 'firing' && <span className="day-state firing">firing</span>}
          {line.state === 'resolved' && <span className="day-state resolved">resolved</span>}
          {line.deadline && <span className="day-deadline">due {shortDay(line.deadline)}</span>}
          {many && <span className="day-count">×{line.refs.length}</span>}
          {line.received_at && !many && <span className="day-when">{time(line.received_at)}</span>}
        </span>
      </button>
      {many && open && <RefList refs={line.refs} openThreadId={openThreadId} onOpen={onOpen} />}
    </li>
  )
}

function DayCardView({ card, openThreadId, onOpen }: { card: Card; openThreadId: string | null } & Pick<Props, 'onOpen'>) {
  const [footerOpen, setFooterOpen] = useState<string | null>(null)
  return (
    <article className={card.total ? 'day-card' : 'day-card quiet'} aria-label={dayName(card.day)}>
      <h3 className="day-date">{dayName(card.day)}</h3>
      {card.sections.map((s) => (
        <section key={s.key} className={`day-section day-${s.key}`}>
          <h4>
            <span aria-hidden="true">{s.emoji}</span> {s.title}
          </h4>
          {s.key === 'ticker' ? (
            <p className="day-ticker-items">
              {s.lines.map((l, i) => (
                <span key={l.refs[0].message_id}>
                  {i > 0 && ' · '}
                  <button
                    className={l.refs[0].thread_id === openThreadId ? 'link active' : 'link'}
                    onClick={() => onOpen(l.refs[0].thread_id)}
                  >
                    {l.text}
                  </button>
                </span>
              ))}
            </p>
          ) : (
            <ul className="day-lines">
              {s.lines.map((l) => (
                <LineRow key={l.refs[0].message_id} line={l} openThreadId={openThreadId} onOpen={onOpen} />
              ))}
            </ul>
          )}
        </section>
      ))}
      <footer className="day-footer">
        <span>{card.footer}</span>
        {Object.entries(card.footer_refs).map(([status, refs]) => (
          <button
            key={status}
            className="link small"
            aria-expanded={footerOpen === status}
            onClick={() => setFooterOpen((v) => (v === status ? null : status))}
          >
            {FOOTER_NAMES[status] ?? status} ({refs.length})
          </button>
        ))}
        {footerOpen && card.footer_refs[footerOpen] && (
          <RefList refs={card.footer_refs[footerOpen]} openThreadId={openThreadId} onOpen={onOpen} />
        )}
      </footer>
    </article>
  )
}

/** Day View: a card for each day's mail, newest first, from the records Ailabox keeps
 * for every message. Reading only: every line opens the messages behind it. */
export function DayView({ openThreadId, onOpen }: Props) {
  const days = useInfiniteQuery({
    queryKey: ['days', TZ],
    initialPageParam: null as string | null,
    queryFn: async ({ pageParam }): Promise<Days> =>
      unwrap(
        await api.GET('/api/v1/days', {
          params: { query: { tz: TZ, count: 7, ...(pageParam ? { before: pageParam } : {}) } },
        }),
      ),
    getNextPageParam: (last) => last.earlier ?? undefined,
    // Records are made after the mail arrives (the model reads it first).
    refetchInterval: 60_000,
  })

  if (days.isPending) {
    return (
      <section className="list today days">
        <div className="empty muted">Loading…</div>
      </section>
    )
  }
  if (days.isError) {
    return (
      <section className="list today days">
        <div className="empty error">{days.error.message}</div>
      </section>
    )
  }
  const cards = days.data.pages.flatMap((p) => p.cards)
  return (
    <section className="list today days" aria-label="Days">
      <div className="today-body days-body">
        <div className="day-grid">
          {cards.map((c) => (
            <DayCardView key={c.day} card={c} openThreadId={openThreadId} onOpen={onOpen} />
          ))}
        </div>
        {days.hasNextPage ? (
          <button className="days-earlier" disabled={days.isFetchingNextPage} onClick={() => void days.fetchNextPage()}>
            {days.isFetchingNextPage ? 'Loading…' : 'Earlier days'}
          </button>
        ) : (
          <p className="muted small days-end">Days go back 30 days. Older mail is in the mail list and search.</p>
        )}
      </div>
    </section>
  )
}
