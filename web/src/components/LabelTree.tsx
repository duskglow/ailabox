import { useMemo, useState, type CSSProperties } from 'react'
import type { Mailbox } from '../api/client'
import { labelPath, labelTree } from '../lib/labels'

const KEY = 'ailabox.labels.collapsed'

function loadCollapsed(): Set<string> {
  try {
    const raw = window.localStorage.getItem(KEY)
    return new Set(raw ? (JSON.parse(raw) as string[]) : [])
  } catch {
    return new Set()
  }
}

function saveCollapsed(ids: Set<string>) {
  try {
    window.localStorage.setItem(KEY, JSON.stringify([...ids]))
  } catch {
    // Private windows and blocked storage: it just isn't remembered.
  }
}

/** The sidebar's labels as a tree: labels inside others are indented under them, and a
 * label with labels inside can be collapsed (remembered in this browser). */
export function LabelTree(props: {
  labels: Mailbox[]
  all: Mailbox[]
  activeId: string | null
  onSelect: (id: string) => void
}) {
  const rows = useMemo(() => labelTree(props.labels), [props.labels])
  const [collapsed, setCollapsed] = useState(loadCollapsed)
  const parentOf = useMemo(() => new Map(props.labels.map((b) => [b.id, b.parent_id])), [props.labels])

  const hidden = (b: Mailbox) => {
    let p = b.parent_id
    for (let i = 0; p && i < 10; i++) {
      if (collapsed.has(p)) return true
      p = parentOf.get(p) ?? null
    }
    return false
  }
  const toggle = (id: string) => {
    const next = new Set(collapsed)
    if (next.has(id)) next.delete(id)
    else next.add(id)
    setCollapsed(next)
    saveCollapsed(next)
  }

  return (
    <ul className="views label-tree">
      {rows
        .filter((r) => !hidden(r.box))
        .map(({ box: b, depth, hasChildren }) => {
          const active = b.id === props.activeId
          const open = !collapsed.has(b.id)
          return (
            <li key={b.id} className="label-row" style={{ '--depth': depth } as CSSProperties}>
              {hasChildren ? (
                <button
                  className={open ? 'label-toggle open' : 'label-toggle'}
                  aria-expanded={open}
                  aria-label={`${open ? 'Collapse' : 'Expand'} ${b.name}`}
                  onClick={() => toggle(b.id)}
                >
                  ›
                </button>
              ) : (
                <span className="label-toggle" aria-hidden="true" />
              )}
              <button
                className={active ? 'view active' : 'view'}
                aria-current={active ? 'page' : undefined}
                title={labelPath(b, props.all)}
                onClick={() => props.onSelect(b.id)}
              >
                <span className="view-icon" aria-hidden="true">
                  #
                </span>
                <span className="view-name">{b.name}</span>
                {b.unread > 0 && <span className="view-count">{b.unread}</span>}
              </button>
            </li>
          )
        })}
    </ul>
  )
}
