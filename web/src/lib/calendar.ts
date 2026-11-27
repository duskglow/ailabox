import { useQuery, type QueryClient } from '@tanstack/react-query'
import { api, unwrap } from '../api/client'
import type { components } from '../api/schema'

export type Instance = components['schemas']['EventInstance']
export type EventDetail = components['schemas']['EventOut']
export type EventIn = components['schemas']['EventIn']
export type Calendar = components['schemas']['CalendarOut']
export type Invitation = components['schemas']['InvitationOut']
export type Rsvp = components['schemas']['RsvpIn']['status']

/** The viewer's time zone, sent with every calendar request. */
export const TZ = Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC'

const PALETTE = ['#3b5bdb', '#2b8a3e', '#e8590c', '#ae3ec9', '#0c8599', '#c92a2a', '#5c940d', '#d6336c']

export function calendarColor(calendars: Calendar[], id: string | undefined): string {
  const i = calendars.findIndex((c) => c.id === id)
  if (i < 0) return PALETTE[0]
  return calendars[i].color ?? PALETTE[i % PALETTE.length]
}

// --- dates (local time) ---------------------------------------------------------------

export function startOfDay(d: Date): Date {
  return new Date(d.getFullYear(), d.getMonth(), d.getDate())
}

export function addDays(d: Date, n: number): Date {
  return new Date(d.getFullYear(), d.getMonth(), d.getDate() + n, d.getHours(), d.getMinutes())
}

export function addMonths(d: Date, n: number): Date {
  return new Date(d.getFullYear(), d.getMonth() + n, 1)
}

/** First day of the week for the browser's locale (0 = Sunday, 1 = Monday). */
export const WEEK_START: number = (() => {
  try {
    const info = (new Intl.Locale(navigator.language) as unknown as { weekInfo?: { firstDay: number } })
      .weekInfo
    return info ? info.firstDay % 7 : 1
  } catch {
    return 1
  }
})()

export function startOfWeek(d: Date): Date {
  const day = startOfDay(d)
  return addDays(day, -((day.getDay() - WEEK_START + 7) % 7))
}

export function sameDay(a: Date, b: Date): boolean {
  return a.getFullYear() === b.getFullYear() && a.getMonth() === b.getMonth() && a.getDate() === b.getDate()
}

const pad = (n: number) => String(n).padStart(2, '0')

/** YYYY-MM-DD in local time. */
export function ymd(d: Date): string {
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`
}

/** HH:MM in local time. */
export function hm(d: Date): string {
  return `${pad(d.getHours())}:${pad(d.getMinutes())}`
}

/** A YYYY-MM-DD string as local midnight. */
export function parseYmd(s: string): Date {
  const [y, m, d] = s.split('-').map(Number)
  return new Date(y, m - 1, d)
}

/** The local days an occurrence covers. All-day end dates are exclusive. */
export function instanceDays(e: Instance): Date[] {
  let first: Date
  let last: Date
  if (e.all_day && e.start_date && e.end_date) {
    first = parseYmd(e.start_date)
    last = addDays(parseYmd(e.end_date), -1)
  } else {
    const start = new Date(e.start)
    const end = new Date(e.end)
    first = startOfDay(start)
    // An event ending exactly at midnight doesn't show on the next day.
    last = startOfDay(end.getTime() > start.getTime() ? new Date(end.getTime() - 1) : end)
  }
  const days: Date[] = []
  for (let d = first; d <= last && days.length < 62; d = addDays(d, 1)) days.push(d)
  return days.length ? days : [first]
}

export function weekdayNames(style: 'short' | 'narrow' = 'short'): string[] {
  const f = new Intl.DateTimeFormat(undefined, { weekday: style })
  const sunday = new Date(2023, 0, 1)
  return Array.from({ length: 7 }, (_, i) => f.format(addDays(sunday, (i + WEEK_START) % 7)))
}

const timeFormat = new Intl.DateTimeFormat(undefined, { hour: 'numeric', minute: '2-digit' })
const dayFormat = new Intl.DateTimeFormat(undefined, { weekday: 'short', day: 'numeric', month: 'short' })
const longDay = new Intl.DateTimeFormat(undefined, { weekday: 'long', day: 'numeric', month: 'long', year: 'numeric' })

export const formatTime = (d: Date) => timeFormat.format(d)
export const formatDay = (d: Date) => dayFormat.format(d)
export const formatLongDay = (d: Date) => longDay.format(d)

/** "Tue 1 Dec, 09:00 – 09:30" or "Tue 1 Dec – Thu 3 Dec" for an occurrence. */
export function whenText(e: { all_day: boolean; start: string; end: string; start_date?: string | null; end_date?: string | null }): string {
  if (e.all_day) {
    const first = e.start_date ? parseYmd(e.start_date) : new Date(e.start)
    const last = e.end_date ? addDays(parseYmd(e.end_date), -1) : first
    return sameDay(first, last) ? `${formatDay(first)}, all day` : `${formatDay(first)} – ${formatDay(last)}`
  }
  const start = new Date(e.start)
  const end = new Date(e.end)
  return sameDay(start, end)
    ? `${formatDay(start)}, ${formatTime(start)} – ${formatTime(end)}`
    : `${formatDay(start)} ${formatTime(start)} – ${formatDay(end)} ${formatTime(end)}`
}

export const STATUS_TEXT: Record<string, string> = {
  accepted: 'Going',
  tentative: 'Maybe',
  declined: 'Not going',
  'needs-action': 'No answer yet',
  delegated: 'Delegated',
}

// --- data ------------------------------------------------------------------------------

export function useCalendars() {
  return useQuery({
    queryKey: ['calendars'],
    staleTime: 60_000,
    queryFn: async () => unwrap(await api.GET('/api/v1/calendars')),
  })
}

export function useEvents(from: Date, to: Date) {
  return useQuery({
    queryKey: ['events', from.toISOString(), to.toISOString()],
    placeholderData: (prev) => prev,
    queryFn: async () =>
      unwrap(
        await api.GET('/api/v1/calendar/events', {
          params: { query: { start: from.toISOString(), end: to.toISOString(), tz: TZ } },
        }),
      ),
  })
}

export function refreshCalendar(qc: QueryClient) {
  void qc.invalidateQueries({ queryKey: ['events'] })
  void qc.invalidateQueries({ queryKey: ['event'] })
  void qc.invalidateQueries({ queryKey: ['calendars'] })
  void qc.invalidateQueries({ queryKey: ['invitation'] })
}
