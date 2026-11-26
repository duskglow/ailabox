import { useQuery } from '@tanstack/react-query'
import { Fragment } from 'react'
import { api, unwrap } from '../api/client'
import { shortDate } from '../lib/format'

/** Answer to a question about the user's mail, with the messages it cites. */
export function AskPanel(props: { question: string; onOpen: (threadId: string) => void; onClose: () => void }) {
  const answer = useQuery({
    queryKey: ['ask', props.question],
    staleTime: Infinity,
    retry: false,
    queryFn: async () => unwrap(await api.POST('/api/v1/ask', { body: { question: props.question } })),
  })

  return (
    <article className="ask" aria-label="Answer">
      <header className="thread-head">
        <div className="toolbar">
          <button className="icon" onClick={props.onClose} aria-label="Close answer">
            ←
          </button>
        </div>
        <h2 className="thread-subject">{props.question}</h2>
      </header>
      {answer.isPending && <p className="muted">Reading your mail…</p>}
      {answer.isError && <p className="error">{answer.error.message}</p>}
      {answer.data && (
        <>
          <div className={answer.data.found ? 'ask-answer' : 'ask-answer muted'}>
            <Cited text={answer.data.answer} sources={answer.data.sources} onOpen={props.onOpen} />
          </div>
          {answer.data.sources.length > 0 && (
            <ol className="ask-sources">
              {answer.data.sources.map((s) => (
                <li key={s.number} value={s.number}>
                  <button className="link" onClick={() => props.onOpen(s.thread_id)}>
                    {s.subject || '(no subject)'}
                  </button>
                  <span className="muted small">
                    {' '}
                    {s.sender} · {shortDate(s.received_at)}
                  </span>
                </li>
              ))}
            </ol>
          )}
          <p className="muted small">
            Answered by {answer.data.model} from {answer.data.considered} messages.
            {answer.data.sent_to_cloud && ' Excerpts from those messages were sent to the provider.'}{' '}
            Answers can be wrong; check the sources.
          </p>
        </>
      )}
    </article>
  )
}

/** Turn "[2]" citations into links to the cited conversation. */
function Cited(props: {
  text: string
  sources: { number: number; thread_id: string }[]
  onOpen: (threadId: string) => void
}) {
  const byNumber = new Map(props.sources.map((s) => [s.number, s.thread_id]))
  const parts = props.text.split(/(\[\d+\])/g)
  return (
    <p>
      {parts.map((part, i) => {
        const m = part.match(/^\[(\d+)\]$/)
        const thread = m ? byNumber.get(Number(m[1])) : undefined
        if (!thread) return <Fragment key={i}>{part}</Fragment>
        return (
          <button key={i} className="cite" onClick={() => props.onOpen(thread)} title="Open the source">
            {m![1]}
          </button>
        )
      })}
    </p>
  )
}
