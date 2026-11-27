import { useEffect, useRef } from 'react'
import type { Conversation } from '../api/client'
import { snippetParts } from '../lib/search'
import { shortDate } from '../lib/format'
import { whenText } from '../lib/when'

interface Props {
  items: (Conversation & { snippet?: string | null })[]
  selectedIndex: number
  openThreadId: string | null
  onSelect: (index: number) => void
  onOpen: (index: number) => void
  hasMore: boolean
  loadingMore: boolean
  onLoadMore: () => void
  /** In Sent and Drafts, show who it's to rather than who it's from. */
  showRecipients?: boolean
  checked: Set<string>
  onCheck: (index: number, range: boolean) => void
}

export function ConversationList(props: Props) {
  const { items, selectedIndex, openThreadId, hasMore, loadingMore, onLoadMore, showRecipients, checked } =
    props
  const sentinel = useRef<HTMLLIElement>(null)
  const listRef = useRef<HTMLUListElement>(null)

  // Load the next page when the end of the list scrolls into view.
  useEffect(() => {
    const el = sentinel.current
    if (!el || !hasMore) return
    const obs = new IntersectionObserver((entries) => {
      if (entries.some((e) => e.isIntersecting) && !loadingMore) onLoadMore()
    })
    obs.observe(el)
    return () => obs.disconnect()
  }, [hasMore, loadingMore, onLoadMore])

  // Keep the keyboard selection visible.
  useEffect(() => {
    const row = listRef.current?.children[selectedIndex] as HTMLElement | undefined
    row?.scrollIntoView({ block: 'nearest' })
  }, [selectedIndex])

  return (
    <ul className="conversations" role="listbox" aria-label="Conversations" ref={listRef}>
      {items.map((c, i) => (
        <li
          key={c.thread_id}
          role="option"
          aria-selected={i === selectedIndex}
          className={[
            'conversation',
            c.unread ? 'unread' : '',
            i === selectedIndex ? 'selected' : '',
            c.thread_id === openThreadId ? 'open' : '',
            checked.has(c.thread_id) ? 'checked' : '',
            checked.size > 0 ? 'selecting' : '',
          ].join(' ')}
          onClick={() => props.onOpen(i)}
          onMouseDown={() => props.onSelect(i)}
        >
          <input
            type="checkbox"
            className="conv-check"
            checked={checked.has(c.thread_id)}
            aria-label={`Select ${c.subject || 'conversation'}`}
            onClick={(e) => {
              e.stopPropagation()
              props.onCheck(i, e.shiftKey)
            }}
            onChange={() => undefined}
          />
          <div className="conv-top">
            <span className="conv-senders">
              {showRecipients
                ? `To: ${c.to.map((a) => a.name || a.email).join(', ') || '(no recipients)'}`
                : c.senders.join(', ') || '(no sender)'}
              {c.count > 1 && <span className="conv-count">{c.count}</span>}
            </span>
            <span className="conv-meta">
              {c.has_attachment && (
                <span className="conv-icon" title="Has attachments" aria-label="Has attachments">
                  📎
                </span>
              )}
              {c.flagged && (
                <span className="conv-icon flag" title="Starred" aria-label="Starred">
                  ★
                </span>
              )}
              {c.send_at ? (
                <time className="conv-later" dateTime={c.send_at} title="Scheduled to send">
                  ⏲ {whenText(new Date(c.send_at))}
                </time>
              ) : c.snoozed_until ? (
                <time className="conv-later" dateTime={c.snoozed_until} title="Snoozed until">
                  ◷ {whenText(new Date(c.snoozed_until))}
                </time>
              ) : (
                <time dateTime={c.received_at}>{shortDate(c.received_at)}</time>
              )}
            </span>
          </div>
          <div className="conv-subject">{c.subject || '(no subject)'}</div>
          <div className="conv-preview">
            {c.snippet
              ? snippetParts(c.snippet).map((part, i) =>
                  part.hit ? <mark key={i}>{part.text}</mark> : <span key={i}>{part.text}</span>,
                )
              : c.preview}
          </div>
        </li>
      ))}
      {hasMore && (
        <li ref={sentinel} className="conv-more muted">
          {loadingMore ? 'Loading…' : ''}
        </li>
      )}
    </ul>
  )
}
