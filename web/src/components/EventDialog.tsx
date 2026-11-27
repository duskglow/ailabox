import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useEffect, useMemo, useState } from 'react'
import { api, unwrap, type Recipient } from '../api/client'
import {
  STATUS_TEXT,
  TZ,
  addDays,
  calendarColor,
  formatLongDay,
  formatTime,
  hm,
  parseYmd,
  refreshCalendar,
  ymd,
  type Calendar,
  type EventDetail,
  type EventIn,
  type Rsvp,
} from '../lib/calendar'
import { RecipientField } from './RecipientField'

/** What the dialog opens on: an existing event (or one occurrence), or a new one. */
export type EventTarget =
  | { kind: 'event'; id: string; occurrence: string | null }
  | { kind: 'new'; start: Date; end: Date; allDay: boolean }

type Frequency = NonNullable<EventIn['recurrence']>['frequency']
type Repeat = 'none' | Frequency | 'custom'

const REPEAT_TEXT: Record<Repeat, string> = {
  none: 'Does not repeat',
  daily: 'Every day',
  weekly: 'Every week',
  monthly: 'Every month',
  yearly: 'Every year',
  custom: 'Custom (kept as it is)',
}

const ZONES: string[] = (() => {
  try {
    return Intl.supportedValuesOf('timeZone')
  } catch {
    return [TZ, 'UTC']
  }
})()

export function EventDialog({ target, calendars, onClose }: {
  target: EventTarget
  calendars: Calendar[]
  onClose: () => void
}) {
  // For a repeating event: edit only this occurrence, or the whole series.
  const [editing, setEditing] = useState<'one' | 'all' | null>(target.kind === 'new' ? 'all' : null)
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => e.key === 'Escape' && onClose()
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [onClose])

  const detail = useQuery({
    queryKey: ['event', target.kind === 'event' ? target.id : '', target.kind === 'event' ? target.occurrence : ''],
    enabled: target.kind === 'event',
    queryFn: async () => {
      if (target.kind !== 'event') throw new Error('no event')
      return unwrap(
        await api.GET('/api/v1/calendar/events/{event_id}', {
          params: {
            path: { event_id: target.id },
            query: { occurrence: target.occurrence ?? undefined, tz: TZ },
          },
        }),
      )
    },
  })

  const series = useQuery({
    queryKey: ['event', target.kind === 'event' ? target.id : '', null],
    enabled: target.kind === 'event' && !!target.occurrence && editing === 'all',
    queryFn: async () => {
      if (target.kind !== 'event') throw new Error('no event')
      return unwrap(
        await api.GET('/api/v1/calendar/events/{event_id}', {
          params: { path: { event_id: target.id }, query: { tz: TZ } },
        }),
      )
    },
  })
  const formDetail = target.kind === 'event' && target.occurrence && editing === 'all' ? series.data : detail.data
  const formOccurrence = target.kind === 'event' && editing === 'one' ? target.occurrence : null

  return (
    <div className="overlay" onMouseDown={onClose}>
      <div
        className="dialog event-dialog"
        role="dialog"
        aria-modal="true"
        aria-labelledby="event-title"
        onMouseDown={(e) => e.stopPropagation()}
      >
        <header className="dialog-head">
          <h2 id="event-title">{target.kind === 'new' ? 'New event' : editing ? 'Edit event' : 'Event'}</h2>
          <button className="link" onClick={onClose} aria-label="Close">
            Close
          </button>
        </header>
        {target.kind === 'event' && detail.isPending && <p className="muted">Loading…</p>}
        {target.kind === 'event' && detail.isError && <p className="error">{detail.error.message}</p>}
        {editing ? (
          (target.kind === 'new' || formDetail) && (
            <EventForm
              key={editing}
              target={target}
              detail={formDetail}
              occurrence={formOccurrence}
              calendars={calendars}
              onDone={onClose}
              onCancel={() => (target.kind === 'new' ? onClose() : setEditing(null))}
            />
          )
        ) : (
          detail.data && (
            <EventView
              event={detail.data}
              calendars={calendars}
              onEdit={(scope) => setEditing(scope)}
              onDone={onClose}
            />
          )
        )}
      </div>
    </div>
  )
}

function repeatSummary(r: EventDetail['recurrence']): string | null {
  if (!r) return null
  if (r.custom) return 'Repeats (custom rule)'
  const unit = { daily: 'days', weekly: 'weeks', monthly: 'months', yearly: 'years' }[r.frequency]
  let every = r.interval > 1 ? `Every ${r.interval} ${unit}` : REPEAT_TEXT[r.frequency]
  if (r.frequency === 'weekly' && r.by_day?.length) {
    const names = new Intl.DateTimeFormat(undefined, { weekday: 'short' })
    const order = ['mo', 'tu', 'we', 'th', 'fr', 'sa', 'su']
    // 2023-01-02 was a Monday.
    every += ` on ${r.by_day.map((d) => names.format(new Date(2023, 0, 2 + order.indexOf(d)))).join(', ')}`
  }
  if (r.count) return `${every}, ${r.count} times`
  if (r.until) return `${every}, until ${formatLongDay(parseYmd(r.until))}`
  return every
}

function eventWhen(e: EventDetail): string {
  const start = new Date(e.utc_start)
  const end = new Date(e.utc_end)
  if (e.all_day) {
    const first = parseYmd(e.start.slice(0, 10))
    const last = addDays(parseYmd(e.end.slice(0, 10)), -1)
    return first.getTime() >= last.getTime() ? `${formatLongDay(first)}, all day` : `${formatLongDay(first)} – ${formatLongDay(last)}`
  }
  const sameDay = ymd(start) === ymd(end)
  const zone = e.time_zone && e.time_zone !== TZ ? ` (your time; set in ${e.time_zone})` : ''
  return sameDay
    ? `${formatLongDay(start)}, ${formatTime(start)} – ${formatTime(end)}${zone}`
    : `${formatLongDay(start)} ${formatTime(start)} – ${formatLongDay(end)} ${formatTime(end)}${zone}`
}

function EventView({ event: e, calendars, onEdit, onDone }: {
  event: EventDetail
  calendars: Calendar[]
  onEdit: (scope: 'one' | 'all') => void
  onDone: () => void
}) {
  const qc = useQueryClient()
  const [confirming, setConfirming] = useState(false)
  const cal = calendars.find((c) => e.calendar_ids.includes(c.id))
  const rsvp = useMutation({
    mutationFn: async (status: Rsvp) =>
      unwrap(
        await api.POST('/api/v1/calendar/events/{event_id}/rsvp', {
          params: { path: { event_id: e.id }, query: { tz: TZ } },
          body: { status },
        }),
      ),
    onSuccess: () => refreshCalendar(qc),
  })
  const remove = useMutation({
    mutationFn: async (only: boolean) =>
      unwrap(
        await api.DELETE('/api/v1/calendar/events/{event_id}', {
          params: { path: { event_id: e.id }, query: { occurrence: only ? e.occurrence ?? undefined : undefined } },
        }),
      ),
    onSuccess: () => {
      refreshCalendar(qc)
      onDone()
    },
  })
  const repeats = repeatSummary(e.recurrence)
  const hasGuests = e.guests.length > 0

  return (
    <div className="event-view">
      <h3>
        <span className="cal-dot" style={{ background: calendarColor(calendars, cal?.id) }} aria-hidden="true" />
        {e.title || '(no title)'}
      </h3>
      <p>{eventWhen(e)}</p>
      {repeats && <p className="muted small">{repeats}</p>}
      {e.location && <p>📍 {e.location}</p>}
      {cal && <p className="muted small">Calendar: {cal.name}</p>}
      {e.description && <p className="event-description">{e.description}</p>}
      {hasGuests && (
        <div className="event-guests">
          <h4>Guests</h4>
          <ul>
            {e.guests.map((g) => (
              <li key={g.email}>
                <span>{g.name || g.email}</span>
                {g.name && <span className="muted small"> {g.email}</span>}
                <span className={`badge rsvp ${g.status}`}>
                  {g.organizer ? 'Organizer' : STATUS_TEXT[g.status] ?? g.status}
                </span>
              </li>
            ))}
          </ul>
        </div>
      )}
      {e.my_status !== null && e.my_status !== undefined && (
        <div className="rsvp-bar">
          <span className="small">Going?</span>
          {(['accepted', 'tentative', 'declined'] as const).map((s) => (
            <button
              key={s}
              className={e.my_status === s ? 'primary' : undefined}
              disabled={rsvp.isPending}
              aria-pressed={e.my_status === s}
              onClick={() => rsvp.mutate(s)}
            >
              {s === 'accepted' ? 'Yes' : s === 'tentative' ? 'Maybe' : 'No'}
            </button>
          ))}
          {rsvp.error && <span className="error small">{rsvp.error.message}</span>}
          <span className="muted small">The organizer is told by email.</span>
        </div>
      )}
      <div className="inline-fields event-actions">
        {e.is_organizer &&
          (e.occurrence ? (
            <>
              <button onClick={() => onEdit('one')}>Edit this event</button>
              <button onClick={() => onEdit('all')}>Edit all events</button>
            </>
          ) : (
            <button onClick={() => onEdit('all')}>Edit</button>
          ))}
        {!confirming ? (
          <button className="link danger" onClick={() => setConfirming(true)}>
            {e.is_organizer ? 'Delete' : 'Remove from my calendar'}
          </button>
        ) : (
          <span className="confirm-row">
            <span className="small">
              {e.is_organizer && hasGuests ? 'Guests will get a cancellation.' : 'Delete it?'}
            </span>
            {e.occurrence && (
              <button className="danger" disabled={remove.isPending} onClick={() => remove.mutate(true)}>
                This event
              </button>
            )}
            <button className="danger" disabled={remove.isPending} onClick={() => remove.mutate(false)}>
              {e.occurrence ? 'All events' : 'Delete'}
            </button>
            <button className="link" onClick={() => setConfirming(false)}>
              Cancel
            </button>
          </span>
        )}
        {remove.error && <span className="error small">{remove.error.message}</span>}
      </div>
    </div>
  )
}

interface FormState {
  title: string
  allDay: boolean
  startDate: string
  startTime: string
  endDate: string
  endTime: string
  timeZone: string
  repeat: Repeat
  interval: number
  ends: 'never' | 'until' | 'count'
  until: string
  count: number
  location: string
  description: string
  calendarId: string
  guests: Recipient[]
}

function initialForm(target: EventTarget, e: EventDetail | undefined, calendars: Calendar[]): FormState {
  const fallbackCal = calendars.find((c) => c.is_default)?.id ?? calendars[0]?.id ?? ''
  if (e) {
    const endDay = e.all_day ? ymd(addDays(parseYmd(e.end.slice(0, 10)), -1)) : e.end.slice(0, 10)
    const r = e.recurrence
    return {
      title: e.title,
      allDay: e.all_day,
      startDate: e.start.slice(0, 10),
      startTime: e.all_day ? '09:00' : e.start.slice(11, 16),
      endDate: endDay,
      endTime: e.all_day ? '10:00' : e.end.slice(11, 16),
      timeZone: e.time_zone ?? TZ,
      repeat: r ? (r.custom ? 'custom' : r.frequency) : 'none',
      interval: r?.interval ?? 1,
      ends: r?.count ? 'count' : r?.until ? 'until' : 'never',
      until: r?.until ?? '',
      count: r?.count ?? 10,
      location: e.location,
      description: e.description,
      calendarId: e.calendar_ids[0] ?? fallbackCal,
      guests: e.guests.filter((g) => !g.organizer).map((g) => ({ email: g.email, name: g.name })),
    }
  }
  const t = target.kind === 'new' ? target : { start: new Date(), end: new Date(), allDay: false }
  return {
    title: '',
    allDay: t.allDay,
    startDate: ymd(t.start),
    startTime: hm(t.start),
    endDate: ymd(t.allDay ? addDays(t.end, -1) : t.end),
    endTime: hm(t.end),
    timeZone: TZ,
    repeat: 'none',
    interval: 1,
    ends: 'never',
    until: '',
    count: 10,
    location: '',
    description: '',
    calendarId: fallbackCal,
    guests: [],
  }
}

function toBody(f: FormState, original: EventDetail | undefined): EventIn {
  const start = `${f.startDate}T${f.allDay ? '00:00' : f.startTime}:00`
  const end = f.allDay ? `${ymd(addDays(parseYmd(f.endDate), 1))}T00:00:00` : `${f.endDate}T${f.endTime}:00`
  let recurrence: EventIn['recurrence'] = null
  if (f.repeat === 'custom' && original?.recurrence) {
    recurrence = original.recurrence
  } else if (f.repeat !== 'none' && f.repeat !== 'custom') {
    const keepDays = original?.recurrence?.frequency === f.repeat ? original.recurrence.by_day ?? [] : []
    recurrence = {
      frequency: f.repeat,
      interval: Math.max(1, f.interval || 1),
      count: f.ends === 'count' ? Math.max(1, f.count || 1) : null,
      until: f.ends === 'until' && f.until ? f.until : null,
      by_day: keepDays,
      custom: false,
    }
  }
  return {
    calendar_id: f.calendarId || null,
    title: f.title,
    description: f.description,
    location: f.location,
    all_day: f.allDay,
    start,
    end,
    time_zone: f.allDay ? null : f.timeZone,
    recurrence,
    guests: f.guests.map((g) => g.email),
  }
}

/** Minutes between two local "YYYY-MM-DD" + "HH:MM" values. */
function minutesBetween(d1: string, t1: string, d2: string, t2: string): number {
  const a = parseYmd(d1)
  const b = parseYmd(d2)
  const [h1, m1] = t1.split(':').map(Number)
  const [h2, m2] = t2.split(':').map(Number)
  return Math.round((b.getTime() - a.getTime()) / 60000) + (h2 * 60 + m2) - (h1 * 60 + m1)
}

function shifted(date: string, time: string, minutes: number): { date: string; time: string } {
  const [h, m] = time.split(':').map(Number)
  const d = parseYmd(date)
  d.setMinutes(h * 60 + m + minutes)
  return { date: ymd(d), time: hm(d) }
}

function EventForm({ target, detail, occurrence, calendars, onDone, onCancel }: {
  target: EventTarget
  detail: EventDetail | undefined
  occurrence: string | null
  calendars: Calendar[]
  onDone: () => void
  onCancel: () => void
}) {
  const qc = useQueryClient()
  const [f, setF] = useState<FormState>(() => initialForm(target, detail, calendars))
  const set = (patch: Partial<FormState>) => setF((s) => ({ ...s, ...patch }))
  const length = minutesBetween(f.startDate, f.startTime, f.endDate, f.endTime)
  const dayLength = minutesBetween(f.startDate, '00:00', f.endDate, '00:00')
  const invalid = f.allDay ? dayLength < 0 : length < 0
  const guestsChanged = useMemo(() => {
    const before = (detail?.guests ?? []).filter((g) => !g.organizer).map((g) => g.email.toLowerCase()).sort()
    const after = f.guests.map((g) => g.email.toLowerCase()).sort()
    return before.join() !== after.join()
  }, [detail, f.guests])

  const save = useMutation({
    mutationFn: async () => {
      const body = toBody(f, detail)
      if (target.kind === 'new') {
        return unwrap(await api.POST('/api/v1/calendar/events', { params: { query: { tz: TZ } }, body }))
      }
      return unwrap(
        await api.PUT('/api/v1/calendar/events/{event_id}', {
          params: {
            path: { event_id: target.id },
            query: { occurrence: occurrence ?? undefined, tz: TZ },
          },
          body,
        }),
      )
    },
    onSuccess: () => {
      refreshCalendar(qc)
      onDone()
    },
  })

  const writable = calendars.filter((c) => c.may_write)

  return (
    <form
      className="event-form"
      onSubmit={(e) => {
        e.preventDefault()
        if (!invalid) save.mutate()
      }}
    >
      <label>
        <span>Title</span>
        <input value={f.title} onChange={(e) => set({ title: e.target.value })} autoFocus maxLength={500} placeholder="(no title)" />
      </label>
      <label className="check-row small">
        <input type="checkbox" checked={f.allDay} onChange={(e) => set({ allDay: e.target.checked })} /> All day
      </label>
      <div className="event-times">
        <label>
          <span>Starts</span>
          <span className="inline-fields">
            <input
              type="date"
              aria-label="Start date"
              value={f.startDate}
              required
              onChange={(e) => {
                const v = e.target.value
                if (!v) return
                // Moving the start keeps the length.
                if (f.allDay) {
                  set({ startDate: v, endDate: ymd(addDays(parseYmd(v), Math.max(0, Math.round(dayLength / 1440)))) })
                } else {
                  const end = shifted(v, f.startTime, length)
                  set({ startDate: v, endDate: end.date, endTime: end.time })
                }
              }}
            />
            {!f.allDay && (
              <input
                type="time"
                aria-label="Start time"
                value={f.startTime}
                required
                onChange={(e) => {
                  const v = e.target.value
                  if (!v) return
                  const end = shifted(f.startDate, v, length)
                  set({ startTime: v, endDate: end.date, endTime: end.time })
                }}
              />
            )}
          </span>
        </label>
        <label>
          <span>Ends</span>
          <span className="inline-fields">
            <input type="date" aria-label="End date" value={f.endDate} required onChange={(e) => e.target.value && set({ endDate: e.target.value })} />
            {!f.allDay && (
              <input type="time" aria-label="End time" value={f.endTime} required onChange={(e) => e.target.value && set({ endTime: e.target.value })} />
            )}
          </span>
        </label>
      </div>
      {invalid && <p className="error small">The event ends before it starts.</p>}
      {!f.allDay && (
        <label>
          <span>Time zone</span>
          <select value={f.timeZone} onChange={(e) => set({ timeZone: e.target.value })}>
            {(ZONES.includes(f.timeZone) ? ZONES : [f.timeZone, ...ZONES]).map((z) => (
              <option key={z} value={z}>
                {z.replace(/_/g, ' ')}
              </option>
            ))}
          </select>
        </label>
      )}
      {!occurrence && (
        <div className="event-repeat">
          <label>
            <span>Repeat</span>
            <select value={f.repeat} onChange={(e) => set({ repeat: e.target.value as Repeat })}>
              {(Object.keys(REPEAT_TEXT) as Repeat[])
                .filter((r) => r !== 'custom' || detail?.recurrence?.custom)
                .map((r) => (
                  <option key={r} value={r}>
                    {REPEAT_TEXT[r]}
                  </option>
                ))}
            </select>
          </label>
          {f.repeat !== 'none' && f.repeat !== 'custom' && (
            <>
              <label>
                <span>Every</span>
                <input type="number" min={1} max={999} value={f.interval} onChange={(e) => set({ interval: Number(e.target.value) })} />
              </label>
              <label>
                <span>Ends</span>
                <select value={f.ends} onChange={(e) => set({ ends: e.target.value as FormState['ends'] })}>
                  <option value="never">Never</option>
                  <option value="until">On a date</option>
                  <option value="count">After a number of times</option>
                </select>
              </label>
              {f.ends === 'until' && (
                <label>
                  <span>Last date</span>
                  <input type="date" value={f.until} min={f.startDate} required onChange={(e) => set({ until: e.target.value })} />
                </label>
              )}
              {f.ends === 'count' && (
                <label>
                  <span>Times</span>
                  <input type="number" min={1} max={9999} value={f.count} onChange={(e) => set({ count: Number(e.target.value) })} />
                </label>
              )}
            </>
          )}
        </div>
      )}
      <label>
        <span>Location</span>
        <input value={f.location} onChange={(e) => set({ location: e.target.value })} maxLength={500} />
      </label>
      {!occurrence && (
        <div className="event-guest-field">
          <RecipientField label="Guests" value={f.guests} onChange={(guests) => set({ guests })} />
          {guestsChanged && <p className="muted small">Guests get an invitation by email when you save.</p>}
        </div>
      )}
      <label>
        <span>Description</span>
        <textarea rows={4} value={f.description} onChange={(e) => set({ description: e.target.value })} maxLength={20000} />
      </label>
      {writable.length > 1 && !occurrence && (
        <label>
          <span>Calendar</span>
          <select value={f.calendarId} onChange={(e) => set({ calendarId: e.target.value })}>
            {writable.map((c) => (
              <option key={c.id} value={c.id}>
                {c.name}
              </option>
            ))}
          </select>
        </label>
      )}
      <div className="inline-fields event-actions">
        <button type="submit" className="primary" disabled={save.isPending || invalid}>
          {save.isPending ? 'Saving…' : occurrence ? 'Save this event' : 'Save'}
        </button>
        <button type="button" className="link" onClick={onCancel}>
          Cancel
        </button>
        {save.error && <span className="error small">{save.error.message}</span>}
      </div>
    </form>
  )
}
