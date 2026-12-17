import type { Address, Identity, MessageDetail, MessageSummary, Recipient } from '../api/client'
import { fullDate } from './format'

/** How the composer was opened. */
export type ComposeInit =
  | { kind: 'new'; to?: Recipient[] }
  | { kind: 'draft'; draftId: string }
  | { kind: 'reply' | 'replyAll' | 'forward'; original: MessageSummary; detail: MessageDetail }

const ADDRESS_RE = /^[^\s@<>]+@[^\s@<>]+\.[^\s@<>]+$/

export function isAddress(s: string): boolean {
  return ADDRESS_RE.test(s.trim())
}

/** Parse pasted text like `Ann <ann@x.example>, bob@y.example; "C, D" <c@z.example>`. */
export function parseAddresses(text: string): Recipient[] {
  const out: Recipient[] = []
  const re = /(?:"?([^"<,;]*?)"?\s*<([^>]+)>)|([^\s,;<>]+@[^\s,;<>]+)/g
  for (const m of text.matchAll(re)) {
    const email = (m[2] ?? m[3] ?? '').trim()
    if (isAddress(email)) out.push({ email, name: (m[1] ?? '').trim() })
  }
  return out
}

function prefixed(subject: string, prefix: 'Re' | 'Fwd'): string {
  const re = prefix === 'Re' ? /^(re|aw|sv):\s*/i : /^(fwd?|wg):\s*/i
  return re.test(subject) ? subject : `${prefix}: ${subject}`
}

function toRecipient(a: Address): Recipient {
  return { email: a.email, name: a.name }
}

function escapeHtml(s: string): string {
  return s.replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' })[c]!)
}

/** The original message as quoted HTML. Images are dropped: their links only work here. */
function quoted(detail: MessageDetail, original: MessageSummary): string {
  const doc = new DOMParser().parseFromString(detail.html, 'text/html')
  doc.querySelectorAll('img, style').forEach((el) => el.remove())
  const sender = original.from[0]
  const who = sender ? escapeHtml(sender.name ? `${sender.name} <${sender.email}>` : sender.email) : 'someone'
  return `<p>On ${escapeHtml(fullDate(original.received_at))}, ${who} wrote:</p><blockquote>${doc.body.innerHTML}</blockquote>`
}

function forwardHeader(original: MessageSummary): string {
  const list = (xs: Address[]) => escapeHtml(xs.map((a) => (a.name ? `${a.name} <${a.email}>` : a.email)).join(', '))
  return (
    '<p>---------- Forwarded message ----------<br>' +
    `From: ${list(original.from)}<br>` +
    `Date: ${escapeHtml(fullDate(original.received_at))}<br>` +
    `Subject: ${escapeHtml(original.subject)}<br>` +
    `To: ${list(original.to)}</p>`
  )
}

export interface InitialState {
  identityId: string | null
  to: Recipient[]
  cc: Recipient[]
  bcc: Recipient[]
  subject: string
  html: string
  replyToMessageId: string | null
  forwardAttachments: { blob_id: string; name: string; type: string; size: number }[]
}

/** Work out the starting fields for a reply, reply-all or forward. */
export function initialState(init: ComposeInit, identities: Identity[]): InitialState {
  const empty: InitialState = {
    identityId: identities[0]?.id ?? null,
    to: [],
    cc: [],
    bcc: [],
    subject: '',
    html: '',
    replyToMessageId: null,
    forwardAttachments: [],
  }
  if (init.kind === 'new') return { ...empty, to: init.to ?? [] }
  if (init.kind === 'draft') return empty

  const { original, detail } = init
  const mine = new Set(identities.map((i) => i.email.toLowerCase()))
  // Reply from the address the message was sent to.
  const addressed = [...original.to, ...original.cc].find((a) => mine.has(a.email.toLowerCase()))
  const identity =
    identities.find((i) => i.email.toLowerCase() === addressed?.email.toLowerCase()) ?? identities[0]
  const signature = identity?.html_signature ? `<p></p>${identity.html_signature}` : ''

  if (init.kind === 'forward') {
    return {
      ...empty,
      identityId: identity?.id ?? null,
      subject: prefixed(original.subject, 'Fwd'),
      html: `<p></p>${signature}${forwardHeader(original)}${detail.html.replace(/<img[^>]*>/gi, '')}`,
      forwardAttachments: detail.attachments.map((a) => ({
        blob_id: a.blob_id,
        name: a.name,
        type: a.type,
        size: a.size,
      })),
    }
  }

  const sentByMe = original.from.some((a) => mine.has(a.email.toLowerCase()))
  const replyTargets = sentByMe ? original.to : original.reply_to.length ? original.reply_to : original.from
  const to = replyTargets.map(toRecipient)
  let cc: Recipient[] = []
  if (init.kind === 'replyAll') {
    const seen = new Set([...to.map((r) => r.email.toLowerCase()), ...mine])
    cc = [...original.to, ...original.cc]
      .filter((a) => {
        const key = a.email.toLowerCase()
        if (seen.has(key)) return false
        seen.add(key)
        return true
      })
      .map(toRecipient)
  }
  return {
    ...empty,
    identityId: identity?.id ?? null,
    to,
    cc,
    subject: prefixed(original.subject, 'Re'),
    html: `<p></p>${signature}${quoted(detail, original)}`,
    replyToMessageId: original.id,
  }
}

/** Turn editor HTML back into mail HTML: inline images point at their cid. */
export function editorToMail(html: string): { html: string; cids: Set<string> } {
  const doc = new DOMParser().parseFromString(html, 'text/html')
  const cids = new Set<string>()
  doc.querySelectorAll('img[data-cid]').forEach((img) => {
    const cid = img.getAttribute('data-cid')!
    cids.add(cid)
    img.setAttribute('src', `cid:${cid}`)
    img.removeAttribute('data-cid')
  })
  return { html: doc.body.innerHTML, cids }
}

/** A random id. `crypto.randomUUID` exists only on HTTPS and localhost pages, and
 * Ailabox can be served over plain HTTP behind another proxy, so this uses
 * `getRandomValues`, which works everywhere. */
export function randomId(): string {
  const bytes = crypto.getRandomValues(new Uint8Array(16))
  return Array.from(bytes, (b) => b.toString(16).padStart(2, '0')).join('')
}

export function newCid(): string {
  return `${randomId()}@ailabox`
}
