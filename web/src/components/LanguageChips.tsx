/** Chosen languages as removable chips, and a list to add one. */
export function LanguageChips({
  names,
  chosen,
  onChange,
  label,
}: {
  names: Record<string, string>
  chosen: string[]
  onChange: (codes: string[]) => void
  label: string
}) {
  const langName = (c: string) => names[c] ?? c
  return (
    <div className="chips">
      {chosen.map((c) => (
        <span key={c} className="chip">
          {langName(c)}{' '}
          <button
            type="button"
            className="link small"
            aria-label={`Remove ${langName(c)}`}
            onClick={() => onChange(chosen.filter((x) => x !== c))}
          >
            ×
          </button>
        </span>
      ))}
      <select aria-label={label} value="" onChange={(e) => e.target.value && onChange([...chosen, e.target.value])}>
        <option value="">Add…</option>
        {Object.entries(names)
          .filter(([c]) => !chosen.includes(c))
          .sort((a, b) => a[1].localeCompare(b[1]))
          .map(([c, n]) => (
            <option key={c} value={c}>
              {n}
            </option>
          ))}
      </select>
    </div>
  )
}
