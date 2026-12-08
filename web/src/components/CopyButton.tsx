import { useEffect, useRef, useState } from 'react'
import { copyText } from '../lib/clipboard'

/** A small icon button that copies `text`, and says "Copied" for a moment. */
export function CopyButton({ text, label }: { text: string; label: string }) {
  const [state, setState] = useState<'idle' | 'copied' | 'failed'>('idle')
  const timer = useRef<number | undefined>(undefined)
  useEffect(() => () => window.clearTimeout(timer.current), [])

  const copy = async () => {
    const ok = await copyText(text)
    setState(ok ? 'copied' : 'failed')
    window.clearTimeout(timer.current)
    timer.current = window.setTimeout(() => setState('idle'), 1500)
  }

  return (
    <span className="copy-button">
      <button type="button" className="icon copy" onClick={() => void copy()} aria-label={label} title={label}>
        {state === 'copied' ? <CheckIcon /> : <CopyIcon />}
      </button>
      <span className="copy-note small" role="status">
        {state === 'copied' ? 'Copied' : state === 'failed' ? 'Couldn’t copy: select and copy it' : ''}
      </span>
    </span>
  )
}

const ICON = {
  width: 16,
  height: 16,
  viewBox: '0 0 24 24',
  fill: 'none',
  stroke: 'currentColor',
  strokeWidth: 1.8,
  strokeLinecap: 'round' as const,
  strokeLinejoin: 'round' as const,
  'aria-hidden': true,
}

function CopyIcon() {
  return (
    <svg {...ICON}>
      <rect x="8.5" y="8.5" width="11" height="11" rx="2" />
      <path d="M15.5 8.5V6.5a2 2 0 0 0-2-2h-7a2 2 0 0 0-2 2v7a2 2 0 0 0 2 2h2" />
    </svg>
  )
}

function CheckIcon() {
  return (
    <svg {...ICON}>
      <path d="M5 12.5l4.5 4.5L19 7.5" />
    </svg>
  )
}
