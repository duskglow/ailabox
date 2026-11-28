/** An inbox tray with a label dropping in: mail that sorts itself. */
export function Logo({ compact = false }: { compact?: boolean }) {
  return (
    <div className={compact ? 'logo compact' : 'logo'} aria-label="Ailabox">
      <svg viewBox="80 90 352 320" width="26" height="24" aria-hidden="true">
        <mask id="logo-tag-hole">
          <rect x="-80" y="-40" width="160" height="80" fill="#fff" />
          <circle cx="-30" cy="0" r="9" fill="#000" />
        </mask>
        <g fill="none" stroke="currentColor" strokeWidth="30" strokeLinejoin="round" strokeLinecap="round">
          <path d="M292 168 H152 L110 262 V354 Q110 386 142 386 H370 Q402 386 402 354 V262 L374 200" />
          <path d="M110 262 H196 L220 304 H292 L316 262 H402" />
        </g>
        <path
          transform="translate(322 148) rotate(28) scale(1.35)"
          d="M-34 -28 H50 Q62 -28 62 -16 V16 Q62 28 50 28 H-34 L-62 0 Z"
          fill="currentColor"
          mask="url(#logo-tag-hole)"
        />
      </svg>
      {!compact && <span>Ailabox</span>}
    </div>
  )
}
