import { useEffect, useState, type ReactNode } from 'react'
import { toLocalInput, whenText, type When } from '../lib/when'

interface Props {
  title: string
  presets: When[]
  /** Latest time allowed (e.g. 30 days ahead for send later). */
  max?: Date
  onPick: (at: Date) => void
  onClose: () => void
  /** Extra content under the choices, such as "Unsnooze now". */
  children?: ReactNode
}

/** Pick a time: a few common choices, or a date and time of your own. */
export function WhenDialog({ title, presets, max, onPick, onClose, children }: Props) {
  const [custom, setCustom] = useState(() => toLocalInput(presets[0]?.at ?? new Date()))
  const [error, setError] = useState('')
  const [earliest] = useState(() => toLocalInput(new Date()))

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.stopPropagation()
        onClose()
      }
    }
    window.addEventListener('keydown', onKey, true)
    return () => window.removeEventListener('keydown', onKey, true)
  }, [onClose])

  const pickCustom = () => {
    const at = new Date(custom)
    if (Number.isNaN(at.getTime())) return setError('Enter a date and time.')
    if (at.getTime() <= Date.now() + 60_000) return setError('Pick a time in the future.')
    if (max && at > max) return setError(`Pick a time before ${whenText(max)}.`)
    onPick(at)
  }

  return (
    <div className="overlay" onMouseDown={onClose}>
      <div
        className="dialog when-dialog"
        role="dialog"
        aria-modal="true"
        aria-labelledby="when-title"
        onMouseDown={(e) => e.stopPropagation()}
      >
        <header className="dialog-head">
          <h2 id="when-title">{title}</h2>
          <button className="link" onClick={onClose} aria-label="Close">
            Close
          </button>
        </header>
        <ul className="when-choices">
          {presets.map((p, i) => (
            <li key={p.label}>
              <button autoFocus={i === 0} onClick={() => onPick(p.at)}>
                <span>{p.label}</span>
                <span className="muted small">{whenText(p.at)}</span>
              </button>
            </li>
          ))}
        </ul>
        <form
          className="when-custom"
          onSubmit={(e) => {
            e.preventDefault()
            pickCustom()
          }}
        >
          <label>
            <span className="muted small">Date and time</span>
            <input
              type="datetime-local"
              value={custom}
              min={earliest}
              max={max ? toLocalInput(max) : undefined}
              onChange={(e) => {
                setCustom(e.target.value)
                setError('')
              }}
            />
          </label>
          <button type="submit">Set</button>
        </form>
        {error && <p className="error small">{error}</p>}
        {children}
      </div>
    </div>
  )
}
