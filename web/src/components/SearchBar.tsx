import { useMutation } from '@tanstack/react-query'
import { forwardRef, useState } from 'react'
import { api, unwrap } from '../api/client'
import { SEARCH_HELP } from '../lib/search'

interface Props {
  initial: string
  canInterpret: boolean
  onSearch: (q: string) => void
  onAsk: (question: string) => void
  onClear: () => void
}

/** Search box with optional "describe it" and Ask modes when a language model is set up. */
export const SearchBar = forwardRef<HTMLInputElement, Props>(function SearchBar(props, ref) {
  const [text, setText] = useState(props.initial)
  const [mode, setMode] = useState<'search' | 'ask'>('search')
  const [help, setHelp] = useState(false)
  const [explanation, setExplanation] = useState('')

  const interpret = useMutation({
    mutationFn: async (description: string) =>
      unwrap(await api.POST('/api/v1/search/interpret', { body: { text: description } })),
    onSuccess: (r) => {
      setText(r.query)
      setExplanation(r.explanation)
      props.onSearch(r.query)
    },
  })

  const submit = () => {
    const value = text.trim()
    if (!value) return props.onClear()
    setExplanation('')
    if (mode === 'ask') props.onAsk(value)
    else props.onSearch(value)
  }

  return (
    <div className="search-bar">
      <form
        className="search-row"
        onSubmit={(e) => {
          e.preventDefault()
          submit()
        }}
      >
        {props.canInterpret && (
          <div className="search-mode" role="tablist" aria-label="Search mode">
            <button
              type="button"
              role="tab"
              aria-selected={mode === 'search'}
              className={mode === 'search' ? 'active' : undefined}
              onClick={() => setMode('search')}
            >
              Search
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={mode === 'ask'}
              className={mode === 'ask' ? 'active' : undefined}
              onClick={() => setMode('ask')}
              title="Ask a question about your mail"
            >
              Ask
            </button>
          </div>
        )}
        <input
          ref={ref}
          type="search"
          value={text}
          onChange={(e) => setText(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === 'Escape') {
              e.preventDefault()
              setText('')
              setExplanation('')
              props.onClear()
              e.currentTarget.blur()
            }
          }}
          placeholder={mode === 'ask' ? 'Ask about your mail…' : 'Search mail'}
          aria-label={mode === 'ask' ? 'Question' : 'Search'}
        />
        {mode === 'search' && props.canInterpret && (
          <button
            type="button"
            className="link small"
            disabled={!text.trim() || interpret.isPending}
            onClick={() => interpret.mutate(text.trim())}
            title="Turn a plain-language description into a search"
          >
            {interpret.isPending ? 'Thinking…' : 'Describe it'}
          </button>
        )}
        <button
          type="button"
          className="link small"
          onClick={() => setHelp((v) => !v)}
          aria-expanded={help}
          title="Search syntax"
        >
          ?
        </button>
      </form>
      {explanation && <p className="muted small search-explain">{explanation}</p>}
      {interpret.error && <p className="error small">{interpret.error.message}</p>}
      {help && (
        <dl className="search-help small">
          {SEARCH_HELP.map(([example, meaning]) => (
            <div key={example}>
              <dt>
                <code>{example}</code>
              </dt>
              <dd className="muted">{meaning}</dd>
            </div>
          ))}
        </dl>
      )}
    </div>
  )
})
