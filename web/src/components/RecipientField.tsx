import { useQuery } from '@tanstack/react-query'
import { useEffect, useId, useState } from 'react'
import { api, unwrap, type Recipient } from '../api/client'
import { isAddress, parseAddresses } from '../lib/compose'

interface Props {
  label: string
  value: Recipient[]
  onChange: (value: Recipient[]) => void
  autoFocus?: boolean
}

/** Addresses as removable chips, with suggestions from your contacts and mail you've exchanged. */
export function RecipientField({ label, value, onChange, autoFocus }: Props) {
  const [text, setText] = useState('')
  const [query, setQuery] = useState('')
  const [active, setActive] = useState(0)
  const id = useId()

  // Ask the server only after typing pauses.
  useEffect(() => {
    const t = setTimeout(() => setQuery(text.trim()), 150)
    return () => clearTimeout(t)
  }, [text])

  const suggestions = useQuery({
    queryKey: ['suggest', query],
    enabled: query.length >= 1,
    staleTime: 60_000,
    queryFn: async () =>
      unwrap(await api.GET('/api/v1/contacts/suggest', { params: { query: { q: query } } })),
  })
  const present = new Set(value.map((r) => r.email.toLowerCase()))
  const options = (text.trim() ? (suggestions.data ?? []) : []).filter(
    (s) => !present.has(s.email.toLowerCase()),
  )

  function add(items: Recipient[]) {
    const next = [...value]
    for (const r of items) {
      if (!next.some((x) => x.email.toLowerCase() === r.email.toLowerCase())) next.push(r)
    }
    onChange(next)
    setText('')
    setActive(0)
  }

  function commitText(): boolean {
    const parsed = parseAddresses(text)
    if (parsed.length) {
      add(parsed)
      return true
    }
    return false
  }

  function onKeyDown(e: React.KeyboardEvent<HTMLInputElement>) {
    if (e.key === 'ArrowDown' && options.length) {
      e.preventDefault()
      setActive((i) => Math.min(i + 1, options.length - 1))
    } else if (e.key === 'ArrowUp' && options.length) {
      e.preventDefault()
      setActive((i) => Math.max(i - 1, 0))
    } else if (e.key === 'Enter' || e.key === 'Tab' || e.key === ',' || e.key === ';') {
      if (options.length && text.trim() && !isAddress(text)) {
        e.preventDefault()
        add([options[active]])
      } else if (text.trim()) {
        if (commitText() || e.key !== 'Tab') e.preventDefault()
      }
    } else if (e.key === 'Backspace' && !text && value.length) {
      onChange(value.slice(0, -1))
    }
  }

  return (
    <div className="recipient-field">
      <label htmlFor={id} className="recipient-label">
        {label}
      </label>
      <div className="chips">
        {value.map((r) => (
          <span key={r.email} className="chip" title={r.email}>
            {r.name || r.email}
            <button
              type="button"
              className="chip-remove"
              aria-label={`Remove ${r.email}`}
              onClick={() => onChange(value.filter((x) => x.email !== r.email))}
            >
              ×
            </button>
          </span>
        ))}
        <input
          id={id}
          value={text}
          autoFocus={autoFocus}
          autoComplete="off"
          onChange={(e) => setText(e.target.value)}
          onKeyDown={onKeyDown}
          onBlur={() => commitText()}
          onPaste={(e) => {
            const pasted = e.clipboardData.getData('text')
            const parsed = parseAddresses(pasted)
            if (parsed.length > 1 || (parsed.length === 1 && isAddress(pasted))) {
              e.preventDefault()
              add(parsed)
            }
          }}
          role="combobox"
          aria-expanded={options.length > 0}
          aria-controls={`${id}-list`}
          aria-autocomplete="list"
        />
      </div>
      {options.length > 0 && (
        <ul id={`${id}-list`} className="suggestions" role="listbox">
          {options.map((s, i) => (
            <li
              key={s.email}
              role="option"
              aria-selected={i === active}
              className={i === active ? 'selected' : undefined}
              onMouseDown={(e) => {
                e.preventDefault()
                add([{ email: s.email, name: s.name }])
              }}
            >
              <span>{s.name || s.email}</span>
              {s.name && <span className="muted small"> {s.email}</span>}
              {s.contact && <span className="badge small contact-badge">Contact</span>}
            </li>
          ))}
        </ul>
      )}
    </div>
  )
}
