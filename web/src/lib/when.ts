/** Times for snooze and send later, in the viewer's local time zone. */

export interface When {
  label: string
  at: Date
}

const MORNING = 8

function dayAt(from: Date, days: number, hour: number): Date {
  const d = new Date(from)
  d.setDate(d.getDate() + days)
  d.setHours(hour, 0, 0, 0)
  return d
}

/** Days from `now` until the next Monday (1–7). */
function daysToMonday(now: Date): number {
  return (8 - now.getDay()) % 7 || 7
}

export function snoozePresets(now = new Date()): When[] {
  const out: When[] = []
  const later = new Date(now)
  later.setMinutes(0, 0, 0)
  later.setHours(later.getHours() + 3)
  if (later.getDate() === now.getDate() && later.getHours() <= 21) {
    out.push({ label: 'Later today', at: later })
  }
  out.push({ label: 'Tomorrow', at: dayAt(now, 1, MORNING) })
  const day = now.getDay() // 0 Sunday … 6 Saturday
  if (day >= 1 && day <= 4) out.push({ label: 'This weekend', at: dayAt(now, 6 - day, MORNING) })
  out.push({ label: 'Next week', at: dayAt(now, daysToMonday(now), MORNING) })
  return out
}

export function sendLaterPresets(now = new Date()): When[] {
  const out: When[] = [
    { label: 'Tomorrow morning', at: dayAt(now, 1, MORNING) },
    { label: 'Tomorrow afternoon', at: dayAt(now, 1, 13) },
  ]
  const toMonday = daysToMonday(now)
  if (toMonday > 1) out.push({ label: 'Monday morning', at: dayAt(now, toMonday, MORNING) })
  return out
}

function sameDay(a: Date, b: Date): boolean {
  return a.toDateString() === b.toDateString()
}

/** "Today 3:00 PM", "Tomorrow 8:00 AM", "Sat 8:00 AM", or "Mar 3, 8:00 AM". */
export function whenText(d: Date, now = new Date()): string {
  const time = d.toLocaleTimeString(undefined, { hour: 'numeric', minute: '2-digit' })
  if (sameDay(d, now)) return `Today ${time}`
  if (sameDay(d, dayAt(now, 1, 0))) return `Tomorrow ${time}`
  const days = (d.getTime() - now.getTime()) / 86_400_000
  if (days > 0 && days < 6) return `${d.toLocaleDateString(undefined, { weekday: 'short' })} ${time}`
  return `${d.toLocaleDateString(undefined, { month: 'short', day: 'numeric' })}, ${time}`
}

/** A Date as the value of an <input type="datetime-local">. */
export function toLocalInput(d: Date): string {
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`
}
