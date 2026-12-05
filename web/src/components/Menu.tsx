import { useEffect, useId, useRef, useState, type ReactNode } from 'react'

export type MenuEntry =
  | { kind: 'item'; label: string; hint?: string; onSelect: () => void }
  | { kind: 'link'; label: string; href: string }
  | { kind: 'heading'; label: ReactNode }
  | { kind: 'separator' }

/** A button that opens a list of actions: arrow keys move, Escape closes, focus returns. */
export function Menu({
  label,
  icon,
  entries,
  dot = false,
}: {
  label: string
  icon: ReactNode
  entries: MenuEntry[]
  /** A small mark on the button: something in the menu needs attention. */
  dot?: boolean
}) {
  const [open, setOpen] = useState(false)
  const root = useRef<HTMLDivElement>(null)
  const button = useRef<HTMLButtonElement>(null)
  const list = useRef<HTMLDivElement>(null)
  const id = useId()

  useEffect(() => {
    if (!open) return
    list.current?.querySelector<HTMLElement>('[role="menuitem"]')?.focus()
    const away = (e: PointerEvent) => {
      if (!root.current?.contains(e.target as Node)) setOpen(false)
    }
    document.addEventListener('pointerdown', away)
    return () => document.removeEventListener('pointerdown', away)
  }, [open])

  const close = (refocus = true) => {
    setOpen(false)
    if (refocus) button.current?.focus()
  }

  const onKeyDown = (e: React.KeyboardEvent) => {
    // The mail list's single-key shortcuts mustn't fire while a menu has the keyboard.
    e.stopPropagation()
    const items = Array.from(list.current?.querySelectorAll<HTMLElement>('[role="menuitem"]') ?? [])
    const at = items.indexOf(document.activeElement as HTMLElement)
    const move = (i: number) => {
      e.preventDefault()
      items[(i + items.length) % items.length]?.focus()
    }
    if (e.key === 'Escape') {
      e.preventDefault()
      close()
    } else if (e.key === 'ArrowDown') move(at + 1)
    else if (e.key === 'ArrowUp') move(at - 1)
    else if (e.key === 'Home') move(0)
    else if (e.key === 'End') move(items.length - 1)
    else if (e.key === 'Tab') close(false)
  }

  return (
    <div className="menu" ref={root} onKeyDown={open ? onKeyDown : undefined}>
      <button
        ref={button}
        className="bar-button"
        aria-haspopup="menu"
        aria-expanded={open}
        aria-controls={open ? id : undefined}
        aria-label={label}
        title={label}
        onClick={() => setOpen((v) => !v)}
        onKeyDown={(e) => {
          if (e.key === 'ArrowDown' && !open) {
            e.preventDefault()
            setOpen(true)
          }
        }}
      >
        {icon}
        {dot && <span className="icon-dot" aria-hidden="true" />}
      </button>
      {open && (
        <div className="menu-list" role="menu" id={id} aria-label={label} ref={list}>
          {entries.map((x, i) => {
            if (x.kind === 'separator') return <hr key={i} className="menu-sep" />
            if (x.kind === 'heading')
              return (
                <div key={i} className="menu-heading" role="presentation">
                  {x.label}
                </div>
              )
            if (x.kind === 'link')
              return (
                <a
                  key={i}
                  role="menuitem"
                  tabIndex={-1}
                  className="menu-item"
                  href={x.href}
                  target="_blank"
                  rel="noopener noreferrer"
                  onClick={() => close(false)}
                >
                  <span>{x.label}</span>
                  <span className="menu-hint" aria-hidden="true">
                    ↗
                  </span>
                </a>
              )
            return (
              <button
                key={i}
                role="menuitem"
                tabIndex={-1}
                className="menu-item"
                onClick={() => {
                  close(false)
                  x.onSelect()
                }}
              >
                <span>{x.label}</span>
                {x.hint && <kbd className="menu-hint">{x.hint}</kbd>}
              </button>
            )
          })}
        </div>
      )}
    </div>
  )
}
