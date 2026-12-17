import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useEffect, useRef, useState } from 'react'
import {
  api,
  unwrap,
  type Mailbox,
  type MessageDetail,
  type MessageSummary,
  type RuleHint,
} from '../api/client'
import { addressList, displayName, fileSize, fullDate, shortDate } from '../lib/format'
import { labelOptions, labelPath } from '../lib/labels'
import { refreshMail, useMessage, useSnooze, useThread, type ActionRequest } from '../lib/mail'
import { whenText } from '../lib/when'
import type { ContactSeed } from './ContactsDialog'
import { InvitationCard } from './InvitationCard'
import { MessageSecurity } from './MessageSecurity'
import { TranslateBar, TranslatedText, type Translation } from './TranslateBar'

interface Props {
  threadId: string
  mailboxes: Mailbox[]
  onAction: (req: ActionRequest) => void
  onCompose: (kind: 'reply' | 'replyAll' | 'forward', m: MessageSummary, d: MessageDetail) => void
  /** Show a message to the user; with a hint, offer to make a rule. */
  onNotice: (text: string, hint?: RuleHint) => void
  /** Open the snooze picker for this conversation. */
  onSnooze: () => void
  /** Open a draft in the composer (after cancelling a scheduled send). */
  onEditDraft: (draftId: string) => void
  /** Open the address book with a new contact for this sender. */
  onAddContact: (seed: ContactSeed) => void
  onClose: () => void
  /** Open another conversation (with conversations off: the whole one this message is in). */
  onOpenThread?: (threadId: string) => void
}

export function ThreadView(props: Props) {
  const thread = useThread(props.threadId)
  if (thread.isPending) return <div className="empty muted">Loading…</div>
  if (thread.isError) return <div className="empty error">{thread.error.message}</div>
  return <ThreadBody {...props} messages={thread.data} />
}

function ThreadBody({
  threadId,
  mailboxes,
  onAction,
  onCompose,
  onNotice,
  onSnooze,
  onEditDraft,
  onAddContact,
  onClose,
  onOpenThread,
  messages,
}: Props & { messages: MessageSummary[] }) {
  // Open the latest message and any unread ones, as they were when the conversation
  // was opened (reading it marks them read, which mustn't collapse them).
  const [expanded, setExpanded] = useState<Set<string>>(
    () =>
      new Set([
        ...messages.filter((m) => !m.is_seen).map((m) => m.id),
        messages[messages.length - 1].id,
      ]),
  )
  const subject = messages[messages.length - 1]?.subject || '(no subject)'
  const labels = mailboxes.filter((b) => !b.role)
  const inThread = new Set(messages.flatMap((m) => m.mailbox_ids))
  const flagged = messages.some((m) => m.is_flagged)
  const act = (action: ActionRequest['action'], mailboxId?: string) =>
    onAction({ action, threadIds: [threadId], mailboxId })
  const latest = useMessage(messages[messages.length - 1].id, false)
  const snoozedUntil = latest.data?.snoozed_until
  const snooze = useSnooze()

  return (
    <article className="thread" aria-label={subject}>
      <header className="thread-head">
        <div className="toolbar" role="toolbar" aria-label="Conversation actions">
          <button className="icon" onClick={onClose} title="Back to list (Esc)" aria-label="Back">
            ←
          </button>
          <button onClick={() => act('archive')} title="Archive (e)">
            Archive
          </button>
          <button onClick={() => act('trash')} title="Move to trash (#)">
            Trash
          </button>
          <button onClick={() => act('spam')} title="Report spam (!)">
            Spam
          </button>
          <button onClick={() => act('unread')} title="Mark unread (Shift+U)">
            Unread
          </button>
          <button onClick={() => act(flagged ? 'unflag' : 'flag')} title="Star (s)">
            {flagged ? '★ Starred' : '☆ Star'}
          </button>
          <button onClick={onSnooze} title="Snooze: hide it until a time you choose (b)">
            ◷ Snooze
          </button>
          {labels.length > 0 && (
            <select
              aria-label="Add or remove a label"
              value=""
              onChange={(e) => {
                const id = e.target.value
                if (id) act(inThread.has(id) ? 'remove_label' : 'add_label', id)
              }}
            >
              <option value="">Label…</option>
              {labelOptions(labels, mailboxes).map(({ box: l, path }) => (
                <option key={l.id} value={l.id}>
                  {inThread.has(l.id) ? `✓ ${path}` : path}
                </option>
              ))}
            </select>
          )}
        </div>
        <h2 className="thread-subject">{subject}</h2>
        {threadId.startsWith('m:') && onOpenThread && (
          <button className="link small" onClick={() => onOpenThread(messages[0].thread_id)}>
            Show the whole conversation
          </button>
        )}
        {snoozedUntil && (
          <p className="notice small">
            Snoozed until {whenText(new Date(snoozedUntil))}. It comes back to the inbox then, or
            sooner if someone replies.{' '}
            <button
              className="link"
              disabled={snooze.isPending}
              onClick={() =>
                snooze.mutate(
                  { threadIds: [threadId], until: null },
                  { onSuccess: () => onNotice('Back in the inbox') },
                )
              }
            >
              Unsnooze
            </button>
          </p>
        )}
        <div className="thread-labels">
          {mailboxes
            .filter((b) => inThread.has(b.id) && !b.role)
            .map((b) => (
              <span key={b.id} className="label-chip" title={labelPath(b, mailboxes)}>
                {b.name}
              </span>
            ))}
        </div>
      </header>
      <div className="thread-messages">
        {messages.map((m) => (
          <MessageCard
            onCompose={onCompose}
            onNotice={onNotice}
            onEditDraft={onEditDraft}
            onAddContact={onAddContact}
            key={m.id}
            summary={m}
            open={expanded.has(m.id)}
            onToggle={() =>
              setExpanded((prev) => {
                const next = new Set(prev)
                if (next.has(m.id)) next.delete(m.id)
                else next.add(m.id)
                return next
              })
            }
          />
        ))}
      </div>
    </article>
  )
}

function MessageCard(props: {
  summary: MessageSummary
  open: boolean
  onToggle: () => void
  onCompose: Props['onCompose']
  onNotice: Props['onNotice']
  onEditDraft: Props['onEditDraft']
  onAddContact: Props['onAddContact']
}) {
  const { summary: m, open } = props
  const sender = m.from[0]
  return (
    <section className={open ? 'message open' : 'message'}>
      <button className="message-head" onClick={props.onToggle} aria-expanded={open}>
        <span className="message-from">
          <strong>{displayName(sender)}</strong>
          {open && sender?.name && <span className="muted"> &lt;{sender.email}&gt;</span>}
        </span>
        <time className="muted small" dateTime={m.received_at} title={fullDate(m.received_at)}>
          {shortDate(m.received_at)}
        </time>
        {!open && <span className="message-preview muted">{m.preview}</span>}
      </button>
      {open && (
        <MessageBody
          summary={m}
          onCompose={props.onCompose}
          onNotice={props.onNotice}
          onEditDraft={props.onEditDraft}
          onAddContact={props.onAddContact}
        />
      )}
    </section>
  )
}

function MessageBody({
  summary: m,
  onCompose,
  onNotice,
  onEditDraft,
  onAddContact,
}: {
  summary: MessageSummary
  onCompose: Props['onCompose']
  onNotice: Props['onNotice']
  onEditDraft: Props['onEditDraft']
  onAddContact: Props['onAddContact']
}) {
  const [images, setImages] = useState(false)
  const [translation, setTranslation] = useState<Translation | null>(null)
  const detail = useMessage(m.id, images)
  const rules = useQuery({
    queryKey: ['rulelog', m.id],
    staleTime: 60_000,
    queryFn: async () =>
      unwrap(await api.GET('/api/v1/messages/{message_id}/rules', { params: { path: { message_id: m.id } } })),
  })

  return (
    <div className="message-body">
      <dl className="message-recipients small">
        {m.from.length > 0 && (
          <>
            <dt>From</dt>
            <dd>
              {addressList(m.from)}
              <AddContact address={m.from[0]} onAdd={onAddContact} />
            </dd>
          </>
        )}
        {m.to.length > 0 && (
          <>
            <dt>To</dt>
            <dd>{addressList(m.to)}</dd>
          </>
        )}
        {m.cc.length > 0 && (
          <>
            <dt>Cc</dt>
            <dd>{addressList(m.cc)}</dd>
          </>
        )}
      </dl>
      {detail.isPending && <p className="muted">Loading…</p>}
      {detail.isError && <p className="error">{detail.error.message}</p>}
      {detail.data && (
        <>
          {detail.data.risk && detail.data.risk.level !== 'ok' && (
            <div className={`risk-warning ${detail.data.risk.level}`} role="alert">
              <strong>
                {detail.data.risk.level === 'scam'
                  ? 'This looks like a scam.'
                  : 'Be careful with this message.'}
              </strong>{' '}
              Don't click its links, call its numbers or open its attachments unless you're sure it's genuine.
              <ul>
                {detail.data.risk.reasons.map((r) => (
                  <li key={r}>{r}</li>
                ))}
              </ul>
              <ScamVerdict messageId={m.id} verdict={detail.data.risk.verdict ?? null} onNotice={onNotice} />
            </div>
          )}
          {detail.data.risk?.verdict === 'ok' && (
            <p className="small muted risk-verdict">
              You said this isn't a scam.{' '}
              <ScamVerdict messageId={m.id} verdict="ok" onNotice={onNotice} />
            </p>
          )}
          {detail.data.security && <MessageSecurity security={detail.data.security} />}
          {detail.data.has_invitation && <InvitationCard messageId={m.id} />}
          {detail.data.scheduled && (
            <ScheduledBar
              submissionId={detail.data.scheduled.submission_id}
              sendAt={detail.data.scheduled.send_at}
              onNotice={onNotice}
              onEditDraft={onEditDraft}
            />
          )}
          <AiBar detail={detail.data} onNotice={onNotice} />
          {detail.data.translation && (
            <TranslateBar
              messageId={m.id}
              offer={detail.data.translation}
              translation={translation}
              onTranslation={setTranslation}
              onNotice={(text) => onNotice(text)}
            />
          )}
          {detail.data.remote_images > 0 && !detail.data.remote_images_loaded && (
            <div className="notice small">
              Remote images are hidden to protect your privacy.{' '}
              <button className="link" onClick={() => setImages(true)}>
                Show images
              </button>
            </div>
          )}
          {translation ? (
            <TranslatedText text={translation.text} lang={translation.target} />
          ) : (
            (detail.data.html || !detail.data.security?.error) && <MessageFrame html={detail.data.html} />
          )}
          {detail.data.attachments.length > 0 && (
            <ul className="attachments">
              {detail.data.attachments.map((a) => (
                <li key={a.url}>
                  <a href={a.download_url} className="attachment" download={a.name}>
                    <span className="attachment-name">{a.name}</span>
                    <span className="muted small">{fileSize(a.size)}</span>
                  </a>
                </li>
              ))}
            </ul>
          )}
          {detail.data.list_unsubscribe && (
            <Unsubscribe
              messageId={m.id}
              header={detail.data.list_unsubscribe}
              oneClick={detail.data.one_click_unsubscribe}
              onNotice={onNotice}
            />
          )}
          {rules.data && rules.data.length > 0 && (
            <p className="small muted rule-note">
              Filed by {rules.data.map((r) => (r.rule_name ? `the rule "${r.rule_name}"` : 'a deleted rule')).join(', ')}.
            </p>
          )}
          <div className="reply-bar">
            <button onClick={() => onCompose('reply', m, detail.data)} title="Reply (r)">
              ↩ Reply
            </button>
            <button onClick={() => onCompose('replyAll', m, detail.data)} title="Reply all (a)">
              ↩ Reply all
            </button>
            <button onClick={() => onCompose('forward', m, detail.data)} title="Forward (f)">
              ↪ Forward
            </button>
            {!detail.data.risk && !m.is_draft && (
              <ScamVerdict messageId={m.id} verdict={null} onNotice={onNotice} quiet />
            )}
          </div>
        </>
      )}
    </div>
  )
}

/** Your say on whether a message is a scam: it decides the warning, goes into the checks'
 * report, and a scam goes to Junk. `quiet`: just a "Report scam" link, for mail the
 * checks didn't flag. */
function ScamVerdict(props: {
  messageId: string
  verdict: 'scam' | 'ok' | null
  onNotice: Props['onNotice']
  quiet?: boolean
}) {
  const qc = useQueryClient()
  const save = useMutation({
    mutationFn: async (verdict: 'scam' | 'ok' | null) =>
      unwrap(
        await api.POST('/api/v1/messages/{message_id}/verdict', {
          params: { path: { message_id: props.messageId } },
          body: { verdict },
        }),
      ),
    onSuccess: (r, verdict) => {
      refreshMail(qc)
      void qc.invalidateQueries({ queryKey: ['message'] })
      props.onNotice(
        verdict === 'scam'
          ? r.moved_to_junk
            ? 'Reported as a scam and moved to Junk'
            : 'Reported as a scam'
          : verdict === 'ok'
            ? 'Marked as not a scam'
            : 'Your verdict is withdrawn',
      )
    },
    onError: (e) => props.onNotice(e.message),
  })
  const busy = save.isPending
  if (props.verdict !== null) {
    return (
      <span className="risk-verdict small">
        {props.verdict === 'scam' && 'You reported this as a scam. '}
        <button className="link small" disabled={busy} onClick={() => save.mutate(null)}>
          Undo
        </button>
      </span>
    )
  }
  if (props.quiet) {
    return (
      <button
        className="link small risk-report"
        disabled={busy}
        title="Report this message as a scam; it goes to Junk"
        onClick={() => save.mutate('scam')}
      >
        Report scam
      </button>
    )
  }
  return (
    <p className="risk-verdict small">
      <button disabled={busy} onClick={() => save.mutate('scam')} title="It goes to Junk">
        It's a scam
      </button>{' '}
      <button disabled={busy} onClick={() => save.mutate('ok')}>
        It's not a scam
      </button>
    </p>
  )
}

function Unsubscribe(props: {
  messageId: string
  header: string
  oneClick: boolean
  onNotice: Props['onNotice']
}) {
  const https = props.header.match(/<(https:[^>]+)>/)?.[1]
  const mailto = props.header.match(/<(mailto:[^>]+)>/)?.[1]
  const href = https ?? mailto
  const run = useMutation({
    mutationFn: async () =>
      unwrap(
        await api.POST('/api/v1/messages/{message_id}/unsubscribe', {
          params: { path: { message_id: props.messageId } },
        }),
      ),
    onSuccess: (r) =>
      props.onNotice(
        r.done
          ? 'Unsubscribed. The sender may take a few days to stop.'
          : `The sender answered with an error (${r.status}); try their link instead.`,
      ),
    onError: (e) => props.onNotice(e.message),
  })
  if (!href) return null
  return (
    <p className="small muted unsubscribe">
      This is a mailing list.{' '}
      {props.oneClick ? (
        <button
          className="link small"
          disabled={run.isPending || run.isSuccess}
          onClick={() => window.confirm('Unsubscribe from this list?') && run.mutate()}
        >
          {run.isSuccess ? 'Unsubscribed' : 'Unsubscribe'}
        </button>
      ) : (
        <a href={href} target="_blank" rel="noopener noreferrer nofollow">
          Unsubscribe
        </a>
      )}
    </p>
  )
}

/** A message waiting to be sent later: when, and a way to stop it. */
function ScheduledBar(props: {
  submissionId: string
  sendAt: string
  onNotice: Props['onNotice']
  onEditDraft: Props['onEditDraft']
}) {
  const qc = useQueryClient()
  const cancel = useMutation({
    mutationFn: async () =>
      unwrap(
        await api.POST('/api/v1/send/{submission_id}/cancel', {
          params: { path: { submission_id: props.submissionId } },
        }),
      ),
    onSuccess: (r) => {
      refreshMail(qc)
      void qc.invalidateQueries({ queryKey: ['message'] })
      props.onEditDraft(r.draft_id)
    },
    onError: (e) => props.onNotice(e.message),
  })
  return (
    <div className="notice small scheduled-bar">
      Scheduled to send {whenText(new Date(props.sendAt))}.{' '}
      <button className="link" disabled={cancel.isPending} onClick={() => cancel.mutate()}>
        Cancel and edit
      </button>
    </div>
  )
}

/** Suggested labels, AI tags and sender notes for one message. */
function AiBar({ detail, onNotice }: { detail: MessageDetail; onNotice: Props['onNotice'] }) {
  const qc = useQueryClient()
  const decide = useMutation({
    mutationFn: async ({ id, accept }: { id: string; accept: boolean }) =>
      unwrap(
        accept
          ? await api.POST('/api/v1/suggestions/{suggestion_id}/accept', {
              params: { path: { suggestion_id: id } },
            })
          : await api.POST('/api/v1/suggestions/{suggestion_id}/reject', {
              params: { path: { suggestion_id: id } },
            }),
      ),
    onSuccess: (r) => {
      refreshMail(qc)
      void qc.invalidateQueries({ queryKey: ['message', detail.id] })
      if (r.rule_hint) {
        onNotice(
          `You've filed ${r.rule_hint.accepted} messages from ${r.rule_hint.query.slice(5)} under ${r.rule_hint.label}.`,
          r.rule_hint,
        )
      }
    },
    onError: (e) => onNotice(e.message),
  })
  const tags = detail.ai_tags ?? []
  if (!detail.suggestions.length && !tags.length && !detail.first_time_sender) return null
  return (
    <div className="ai-bar">
      {detail.first_time_sender && (
        <span className="ai-note small" title="Nothing earlier from this address in your mail">
          First message from this address
        </span>
      )}
      {tags.includes('needs-reply') && (
        <span className="badge ai-tag" title={detail.ai_note ?? undefined}>
          Needs reply
        </span>
      )}
      {tags.includes('needs-action') && (
        <span className="badge ai-tag" title={detail.ai_note ?? undefined}>
          Needs action
        </span>
      )}
      {detail.suggestions.map((s) => (
        <span key={s.id} className="suggestion" title={s.reason}>
          <span>
            Label as <strong>{s.label}</strong>?
          </span>
          <span className="muted small">{Math.round(s.confidence * 100)}%</span>
          <button className="link small" disabled={decide.isPending} onClick={() => decide.mutate({ id: s.id, accept: true })}>
            Add
          </button>
          <button className="link small" disabled={decide.isPending} onClick={() => decide.mutate({ id: s.id, accept: false })}>
            No
          </button>
        </span>
      ))}
    </div>
  )
}

const FRAME_STYLE = `
  html { color-scheme: light; }
  body { margin: 0; padding: 16px; font: 15px/1.5 system-ui, -apple-system, 'Segoe UI', Roboto, sans-serif;
         color: #1d1d1b; background: #fff; overflow-wrap: anywhere; }
  img { max-width: 100%; height: auto; }
  table { max-width: 100%; }
  pre.ailabox-text { white-space: pre-wrap; font: inherit; margin: 0; }
  pre.ailabox-text .q { color: #777; }
  blockquote { margin: 0 0 0 0.8em; padding-left: 0.8em; border-left: 2px solid #ccc; color: #555; }
`

/**
 * Renders already-sanitised HTML in a sandboxed iframe: no scripts, no forms, no
 * top navigation. Links open in a new tab. Same-origin is allowed only so the frame
 * can be sized to its content; without allow-scripts, nothing inside can use it.
 */
function MessageFrame({ html }: { html: string }) {
  const ref = useRef<HTMLIFrameElement>(null)
  const [height, setHeight] = useState(120)

  useEffect(() => {
    const frame = ref.current
    if (!frame) return
    let observer: ResizeObserver | undefined
    const measure = () => {
      const doc = frame.contentDocument
      if (!doc?.documentElement) return
      setHeight(Math.min(doc.documentElement.scrollHeight + 2, 20000))
      observer?.disconnect()
      observer = new ResizeObserver(() =>
        setHeight(Math.min(doc.documentElement.scrollHeight + 2, 20000)),
      )
      observer.observe(doc.documentElement)
    }
    frame.addEventListener('load', measure)
    return () => {
      frame.removeEventListener('load', measure)
      observer?.disconnect()
    }
  }, [html])

  const doc = `<!doctype html><html><head><meta charset="utf-8"><base target="_blank"><style>${FRAME_STYLE}</style></head><body>${html}</body></html>`
  return (
    <iframe
      ref={ref}
      className="message-frame"
      title="Message content"
      sandbox="allow-same-origin allow-popups allow-popups-to-escape-sandbox"
      srcDoc={doc}
      style={{ height }}
    />
  )
}

/** "Add to contacts" after a sender who isn't in your contacts (or one of your addresses). */
function AddContact({ address, onAdd }: { address: { name: string; email: string }; onAdd: Props['onAddContact'] }) {
  const email = address.email.toLowerCase()
  const known = useQuery({
    queryKey: ['contact-lookup', email],
    staleTime: 60_000,
    enabled: !!email,
    queryFn: async () => unwrap(await api.GET('/api/v1/contacts/lookup', { params: { query: { email } } })),
  })
  const identities = useQuery({
    queryKey: ['identities'],
    staleTime: 300_000,
    queryFn: async () => unwrap(await api.GET('/api/v1/identities')),
  })
  const mine = identities.data?.some((i) => i.email.toLowerCase() === email)
  if (!email || known.data !== null || mine !== false) return null
  return (
    <>
      {' '}
      <button className="link small" onClick={() => onAdd({ name: address.name, email: address.email })}>
        Add to contacts
      </button>
    </>
  )
}
