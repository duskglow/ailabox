import { useMutation, useQueryClient } from '@tanstack/react-query'
import { useEffect, useMemo, useRef, useState } from 'react'
import { api, unwrap } from '../api/client'
import {
  addDays,
  addMonths,
  calendarColor,
  formatDay,
  formatTime,
  instanceDays,
  refreshCalendar,
  sameDay,
  startOfDay,
  startOfWeek,
  useCalendars,
  useEvents,
  weekdayNames,
  ymd,
  type Calendar,
  type Instance,
} from '../lib/calendar'
import { EventDialog, type EventTarget } from './EventDialog'

type ViewKind = 'month' | 'week' | 'agenda'

const VIEW_KEY = 'neutron.calendar.view'
const HOUR_PX = 48
const AGENDA_DAYS = 30

function savedView(): ViewKind {
  try {
    const v = localStorage.getItem(VIEW_KEY)
    if (v === 'month' || v === 'week' || v === 'agenda') return v
  } catch {
    // storage unavailable
  }
  return window.innerWidth < 700 ? 'agenda' : 'week'
}

function rangeOf(view: ViewKind, cursor: Date): [Date, Date] {
  if (view === 'month') {
    const first = startOfWeek(new Date(cursor.getFullYear(), cursor.getMonth(), 1))
    return [first, addDays(first, 42)]
  }
  if (view === 'week') {
    const first = startOfWeek(cursor)
    return [first, addDays(first, 7)]
  }
  const first = startOfDay(cursor)
  return [first, addDays(first, AGENDA_DAYS)]
}

function titleOf(view: ViewKind, cursor: Date, from: Date, to: Date): string {
  if (view === 'month') return new Intl.DateTimeFormat(undefined, { month: 'long', year: 'numeric' }).format(cursor)
  const last = addDays(to, -1)
  const f = new Intl.DateTimeFormat(undefined, { day: 'numeric', month: 'short' })
  const year = last.getFullYear() !== new Date().getFullYear() ? ` ${last.getFullYear()}` : ''
  return `${f.format(from)} – ${f.format(last)}${year}`
}

/** The calendar: month, week and agenda views of every visible calendar. */
export function CalendarView() {
  const [view, setView] = useState<ViewKind>(savedView)
  const [cursor, setCursor] = useState(() => startOfDay(new Date()))
  const [dialog, setDialog] = useState<EventTarget | null>(null)
  const calendars = useCalendars()
  const [from, to] = rangeOf(view, cursor)
  const events = useEvents(from, to)
  const cals = useMemo(() => calendars.data ?? [], [calendars.data])
  const hidden = new Set(cals.filter((c) => !c.is_visible).map((c) => c.id))
  const shown = (events.data ?? []).filter((e) => !e.calendar_ids.every((id) => hidden.has(id)))

  const chooseView = (v: ViewKind) => {
    setView(v)
    try {
      localStorage.setItem(VIEW_KEY, v)
    } catch {
      // storage unavailable
    }
  }
  const step = (n: number) =>
    setCursor((c) => (view === 'month' ? addMonths(c, n) : addDays(c, n * (view === 'week' ? 7 : AGENDA_DAYS))))
  const open = (e: Instance) => setDialog({ kind: 'event', id: e.id, occurrence: e.occurrence ?? null })
  const create = (start: Date, allDay: boolean) =>
    setDialog({ kind: 'new', start, end: allDay ? addDays(start, 1) : new Date(start.getTime() + 3600_000), allDay })

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const el = e.target as HTMLElement | null
      if (dialog || el?.closest('input, textarea, select, [contenteditable="true"]')) return
      if (e.key === 't') setCursor(startOfDay(new Date()))
      else if (e.key === 'ArrowLeft' || e.key === 'p') step(-1)
      else if (e.key === 'ArrowRight' || e.key === 'n') step(1)
      else if (e.key === 'm') chooseView('month')
      else if (e.key === 'w') chooseView('week')
      else if (e.key === 'a') chooseView('agenda')
      else return
      e.preventDefault()
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  })

  return (
    <section className="calendar-pane" aria-label="Calendar">
      <header className="calendar-head">
        <div className="inline-fields">
          <button onClick={() => setCursor(startOfDay(new Date()))} title="Today (t)">
            Today
          </button>
          <button className="icon-button" onClick={() => step(-1)} aria-label="Previous" title="Previous (←)">
            ‹
          </button>
          <button className="icon-button" onClick={() => step(1)} aria-label="Next" title="Next (→)">
            ›
          </button>
          <h2 className="calendar-title">{titleOf(view, cursor, from, to)}</h2>
          {events.isFetching && <span className="muted small">Loading…</span>}
        </div>
        <div className="inline-fields">
          <div className="segmented" role="tablist" aria-label="View">
            {(['month', 'week', 'agenda'] as const).map((v) => (
              <button
                key={v}
                role="tab"
                aria-selected={view === v}
                className={view === v ? 'active' : undefined}
                onClick={() => chooseView(v)}
                title={`${v[0].toUpperCase()}${v.slice(1)} (${v[0]})`}
              >
                {v === 'month' ? 'Month' : v === 'week' ? 'Week' : 'Agenda'}
              </button>
            ))}
          </div>
          <button className="primary" onClick={() => create(defaultStart(cursor), false)}>
            New event
          </button>
        </div>
      </header>
      {events.isError && <p className="error">{events.error.message}</p>}
      <div className="calendar-body">
        <CalendarList calendars={cals} />
        <div className="calendar-main">
          {view === 'month' && (
            <MonthGrid from={from} cursor={cursor} events={shown} calendars={cals} onOpen={open} onCreate={create} />
          )}
          {view === 'week' && <WeekGrid from={from} events={shown} calendars={cals} onOpen={open} onCreate={create} />}
          {view === 'agenda' && <Agenda from={from} events={shown} calendars={cals} onOpen={open} />}
        </div>
      </div>
      {dialog && <EventDialog target={dialog} calendars={cals} onClose={() => setDialog(null)} />}
    </section>
  )
}

/** Today: the next whole hour; another day: 9:00. */
function defaultStart(day: Date): Date {
  const now = new Date()
  if (sameDay(day, now)) {
    const next = new Date(now)
    next.setMinutes(0, 0, 0)
    next.setHours(now.getHours() + 1)
    return next
  }
  const d = new Date(day)
  d.setHours(9, 0, 0, 0)
  return d
}

function CalendarList({ calendars }: { calendars: Calendar[] }) {
  const qc = useQueryClient()
  const [name, setName] = useState('')
  const [adding, setAdding] = useState(false)
  const toggle = useMutation({
    mutationFn: async (c: Calendar) =>
      unwrap(
        await api.PATCH('/api/v1/calendars/{calendar_id}', {
          params: { path: { calendar_id: c.id } },
          body: { is_visible: !c.is_visible },
        }),
      ),
    onSuccess: () => refreshCalendar(qc),
  })
  const add = useMutation({
    mutationFn: async () => unwrap(await api.POST('/api/v1/calendars', { body: { name: name.trim() } })),
    onSuccess: () => {
      setName('')
      setAdding(false)
      refreshCalendar(qc)
    },
  })
  return (
    <aside className="calendar-list" aria-label="Calendars">
      <h3 className="rail-section">Calendars</h3>
      <ul>
        {calendars.map((c) => (
          <li key={c.id}>
            <label className="check-row small">
              <input
                type="checkbox"
                checked={c.is_visible}
                onChange={() => toggle.mutate(c)}
                style={{ accentColor: calendarColor(calendars, c.id) }}
              />
              <span className="cal-dot" style={{ background: calendarColor(calendars, c.id) }} aria-hidden="true" />
              <span className="cal-name">{c.name}</span>
            </label>
          </li>
        ))}
      </ul>
      {adding ? (
        <form
          className="inline-fields"
          onSubmit={(e) => {
            e.preventDefault()
            if (name.trim()) add.mutate()
          }}
        >
          <input value={name} onChange={(e) => setName(e.target.value)} placeholder="Name" aria-label="New calendar name" autoFocus maxLength={100} />
          <button type="submit" disabled={add.isPending || !name.trim()}>
            Add
          </button>
        </form>
      ) : (
        <button className="link small" onClick={() => setAdding(true)}>
          + Add calendar
        </button>
      )}
      {(add.error ?? toggle.error) && <p className="error small">{(add.error ?? toggle.error)?.message}</p>}
    </aside>
  )
}

function Chip({ e, calendars, onOpen, showTime = true }: {
  e: Instance
  calendars: Calendar[]
  onOpen: (e: Instance) => void
  showTime?: boolean
}) {
  const color = calendarColor(calendars, e.calendar_ids[0])
  const declined = e.my_status === 'declined'
  const pending = e.my_status === 'needs-action'
  return (
    <button
      className={`event-chip${e.all_day ? ' all-day' : ''}${declined ? ' declined' : ''}${pending ? ' pending' : ''}`}
      style={{ '--event-color': color } as React.CSSProperties}
      onClick={(ev) => {
        ev.stopPropagation()
        onOpen(e)
      }}
      title={e.title}
    >
      {!e.all_day && showTime && <span className="event-time">{formatTime(new Date(e.start))}</span>}
      <span className="event-title">{e.title || '(no title)'}</span>
    </button>
  )
}

function byDay(events: Instance[]): Map<string, Instance[]> {
  const map = new Map<string, Instance[]>()
  for (const e of events) {
    for (const d of instanceDays(e)) {
      const key = ymd(d)
      map.set(key, [...(map.get(key) ?? []), e])
    }
  }
  for (const list of map.values()) {
    list.sort((a, b) => Number(b.all_day) - Number(a.all_day) || a.start.localeCompare(b.start))
  }
  return map
}

function MonthGrid({ from, cursor, events, calendars, onOpen, onCreate }: {
  from: Date
  cursor: Date
  events: Instance[]
  calendars: Calendar[]
  onOpen: (e: Instance) => void
  onCreate: (start: Date, allDay: boolean) => void
}) {
  const days = byDay(events)
  const [today] = useState(() => new Date())
  const [expanded, setExpanded] = useState<string | null>(null)
  return (
    <div className="month-grid">
      {weekdayNames().map((n) => (
        <div key={n} className="month-weekday">
          {n}
        </div>
      ))}
      {Array.from({ length: 42 }, (_, i) => {
        const day = addDays(from, i)
        const key = ymd(day)
        const list = days.get(key) ?? []
        const limit = expanded === key ? list.length : 3
        return (
          <div
            key={key}
            className={`month-cell${day.getMonth() !== cursor.getMonth() ? ' other-month' : ''}${sameDay(day, today) ? ' today' : ''}`}
            onClick={() => onCreate(defaultStart(day), false)}
          >
            <span className="month-date">{day.getDate()}</span>
            {list.slice(0, limit).map((e) => (
              <Chip key={`${e.id}-${e.occurrence ?? ''}`} e={e} calendars={calendars} onOpen={onOpen} />
            ))}
            {list.length > limit && (
              <button
                className="link small more"
                onClick={(ev) => {
                  ev.stopPropagation()
                  setExpanded(key)
                }}
              >
                {list.length - limit} more
              </button>
            )}
          </div>
        )
      })}
    </div>
  )
}

interface Placed {
  e: Instance
  top: number
  height: number
  lane: number
  lanes: number
}

/** Lay out one day's timed events in side-by-side lanes where they overlap. */
function placeDay(day: Date, events: Instance[]): Placed[] {
  const dayStart = day.getTime()
  const dayEnd = addDays(day, 1).getTime()
  const items = events
    .filter((e) => !e.all_day)
    .map((e) => {
      const s = Math.max(new Date(e.start).getTime(), dayStart)
      const end = Math.min(Math.max(new Date(e.end).getTime(), s + 15 * 60_000), dayEnd)
      return { e, s, end }
    })
    .sort((a, b) => a.s - b.s || b.end - a.end)
  const out: Placed[] = []
  let cluster: { item: (typeof items)[number]; lane: number }[] = []
  let clusterEnd = 0
  const flush = () => {
    const lanes = Math.max(1, ...cluster.map((c) => c.lane + 1))
    for (const c of cluster) {
      out.push({
        e: c.item.e,
        top: ((c.item.s - dayStart) / 3600_000) * HOUR_PX,
        height: Math.max(((c.item.end - c.item.s) / 3600_000) * HOUR_PX, 18),
        lane: c.lane,
        lanes,
      })
    }
    cluster = []
  }
  for (const item of items) {
    if (cluster.length && item.s >= clusterEnd) flush()
    const used = new Set(cluster.filter((c) => c.item.end > item.s).map((c) => c.lane))
    let lane = 0
    while (used.has(lane)) lane++
    cluster.push({ item, lane })
    clusterEnd = Math.max(clusterEnd, item.end)
  }
  if (cluster.length) flush()
  return out
}

function WeekGrid({ from, events, calendars, onOpen, onCreate }: {
  from: Date
  events: Instance[]
  calendars: Calendar[]
  onOpen: (e: Instance) => void
  onCreate: (start: Date, allDay: boolean) => void
}) {
  const scroller = useRef<HTMLDivElement>(null)
  const [now, setNow] = useState(() => new Date())
  useEffect(() => {
    if (scroller.current) scroller.current.scrollTop = 7 * HOUR_PX
    const t = setInterval(() => setNow(new Date()), 60_000)
    return () => clearInterval(t)
  }, [])
  const days = Array.from({ length: 7 }, (_, i) => addDays(from, i))
  const names = weekdayNames()
  const grouped = byDay(events)
  const hours = Array.from({ length: 24 }, (_, h) => h)
  const hourLabel = new Intl.DateTimeFormat(undefined, { hour: 'numeric' })
  return (
    <div className="week">
      <div className="week-head">
        <div className="week-gutter" />
        {days.map((d, i) => (
          <div key={i} className={`week-day-name${sameDay(d, now) ? ' today' : ''}`}>
            <span>{names[i]}</span> <strong>{d.getDate()}</strong>
          </div>
        ))}
      </div>
      <div className="week-allday">
        <div className="week-gutter small muted">all day</div>
        {days.map((d) => (
          <div key={ymd(d)} className="week-allday-cell" onClick={() => onCreate(d, true)}>
            {(grouped.get(ymd(d)) ?? [])
              .filter((e) => e.all_day)
              .map((e) => (
                <Chip key={`${e.id}-${e.occurrence ?? ''}`} e={e} calendars={calendars} onOpen={onOpen} />
              ))}
          </div>
        ))}
      </div>
      <div className="week-scroll" ref={scroller}>
        <div className="week-grid" style={{ height: 24 * HOUR_PX }}>
          <div className="week-gutter">
            {hours.map((h) => (
              <div key={h} className="week-hour-label small muted" style={{ top: h * HOUR_PX }}>
                {h === 0 ? '' : hourLabel.format(new Date(2000, 0, 1, h))}
              </div>
            ))}
          </div>
          {days.map((d) => (
            <div
              key={ymd(d)}
              className="week-col"
              onClick={(ev) => {
                const rect = (ev.currentTarget as HTMLElement).getBoundingClientRect()
                const minutes = Math.floor(((ev.clientY - rect.top) / HOUR_PX) * 2) * 30
                const start = new Date(d)
                start.setMinutes(minutes)
                onCreate(start, false)
              }}
            >
              {hours.map((h) => (
                <div key={h} className="week-hour-line" style={{ top: h * HOUR_PX }} />
              ))}
              {placeDay(d, grouped.get(ymd(d)) ?? []).map((p) => (
                <div
                  key={`${p.e.id}-${p.e.occurrence ?? ''}`}
                  className={p.height < 36 ? 'week-event short' : 'week-event'}
                  style={{
                    top: p.top,
                    height: p.height,
                    left: `${(p.lane / p.lanes) * 100}%`,
                    width: `${100 / p.lanes}%`,
                  }}
                >
                  <Chip e={p.e} calendars={calendars} onOpen={onOpen} />
                </div>
              ))}
              {sameDay(d, now) && (
                <div className="week-now" style={{ top: ((now.getHours() * 60 + now.getMinutes()) / 60) * HOUR_PX }} />
              )}
            </div>
          ))}
        </div>
      </div>
    </div>
  )
}

function Agenda({ from, events, calendars, onOpen }: {
  from: Date
  events: Instance[]
  calendars: Calendar[]
  onOpen: (e: Instance) => void
}) {
  const [today] = useState(() => new Date())
  const grouped = byDay(events)
  const days = Array.from({ length: AGENDA_DAYS }, (_, i) => addDays(from, i)).filter((d) => grouped.has(ymd(d)))
  if (!days.length) return <p className="muted agenda-empty">Nothing in the next {AGENDA_DAYS} days.</p>
  return (
    <ol className="agenda">
      {days.map((d) => (
        <li key={ymd(d)} className={sameDay(d, today) ? 'today' : undefined}>
          <h3 className="agenda-day">{sameDay(d, today) ? `Today, ${formatDay(d)}` : formatDay(d)}</h3>
          <ul>
            {(grouped.get(ymd(d)) ?? []).map((e) => (
              <li key={`${e.id}-${e.occurrence ?? ''}`}>
                <button className="agenda-item" onClick={() => onOpen(e)}>
                  <span className="cal-dot" style={{ background: calendarColor(calendars, e.calendar_ids[0]) }} aria-hidden="true" />
                  <span className="agenda-time">
                    {e.all_day ? 'All day' : `${formatTime(new Date(e.start))} – ${formatTime(new Date(e.end))}`}
                  </span>
                  <span className={e.my_status === 'declined' ? 'agenda-title declined' : 'agenda-title'}>
                    {e.title || '(no title)'}
                    {e.location && <span className="muted small"> · {e.location}</span>}
                    {e.my_status === 'needs-action' && <span className="badge rsvp needs-action">Invited</span>}
                  </span>
                </button>
              </li>
            ))}
          </ul>
        </li>
      ))}
    </ol>
  )
}
