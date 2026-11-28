import createClient, { type Middleware } from 'openapi-fetch'
import type { components, paths } from './schema'

export type User = components['schemas']['UserOut']
export type ApiToken = components['schemas']['TokenOut']
export type MailboxLink = components['schemas']['MailboxLink']
export type Mailbox = components['schemas']['MailboxOut']
export type Conversation = components['schemas']['ConversationOut']
export type MessageSummary = components['schemas']['MessageSummary']
export type MessageDetail = components['schemas']['MessageDetail']
export type Address = components['schemas']['Address']
export type MailAction = components['schemas']['ActionIn']['action']
export type Identity = components['schemas']['IdentityOut']
export type ComposeBody = components['schemas']['SendIn']
export type Recipient = components['schemas']['RecipientIn']
export type OutgoingAttachment = components['schemas']['AttachmentIn']
export type DraftDetail = components['schemas']['DraftDetail']
export type SearchHit = components['schemas']['SearchHit']
export type SearchChip = components['schemas']['ChipOut']
export type AskAnswer = components['schemas']['AskOut']
export type SavedView = components['schemas']['ViewOut']
export type Rule = components['schemas']['RuleOut']
export type RuleAction = components['schemas']['RuleAction']
export type RuleHint = components['schemas']['RuleHint']
export type SuggestionBrief = components['schemas']['SuggestionBrief']
export type AddressBook = components['schemas']['AddressBook']
export type AddressInfo = components['schemas']['AddressOut']
export type DomainInfo = components['schemas']['DomainOut']
export type DomainsInfo = components['schemas']['DomainsOut']
export type DnsRecord = components['schemas']['DnsRecordOut']
export type Preferences = components['schemas']['Preferences']

const UNSAFE = new Set(['POST', 'PUT', 'PATCH', 'DELETE'])

export function readCookie(name: string): string {
  const prefix = `${name}=`
  for (const part of document.cookie.split('; ')) {
    if (part.startsWith(prefix)) return decodeURIComponent(part.slice(prefix.length))
  }
  return ''
}

/** Sends the CSRF token the API set as a cookie on every unsafe request. */
const csrf: Middleware = {
  onRequest({ request }) {
    if (UNSAFE.has(request.method)) {
      request.headers.set('X-CSRF-Token', readCookie('ailabox_csrf'))
    }
    return request
  },
}

export const api = createClient<paths>({ baseUrl: '/', credentials: 'same-origin' })
api.use(csrf)

/** POST one file as multipart form data. */
export function postFile<T>(path: string, file: Blob, name: string): Promise<T> {
  return postForm<T>(path, { file: new File([file], name, { type: file.type }) })
}

/** POST fields (files and text) as multipart form data. Plain fetch, because the body
 * is multipart. */
export async function postForm<T>(path: string, fields: Record<string, Blob | string>): Promise<T> {
  const form = new FormData()
  for (const [key, value] of Object.entries(fields)) form.append(key, value)
  const response = await fetch(path, {
    method: 'POST',
    body: form,
    credentials: 'same-origin',
    headers: { 'X-CSRF-Token': readCookie('ailabox_csrf') },
  })
  const data: unknown = await response.json().catch(() => undefined)
  if (!response.ok) throw new ApiError(response.status, errorMessage(data))
  return data as T
}

/** Upload a file for attaching. */
export function uploadFile(
  file: Blob,
  name: string,
): Promise<{ blob_id: string; name: string; type: string; size: number }> {
  return postFile('/api/v1/uploads', file, name)
}

export class ApiError extends Error {
  status: number
  constructor(status: number, message: string) {
    super(message)
    this.status = status
  }
}

/** Turns an openapi-fetch result into data or a thrown ApiError with a readable message. */
export function unwrap<T>(result: { data?: T; error?: unknown; response: Response }): T {
  if (result.error !== undefined || !result.response.ok) {
    throw new ApiError(result.response.status, errorMessage(result.error))
  }
  return result.data as T
}

function errorMessage(error: unknown): string {
  if (error && typeof error === 'object' && 'detail' in error) {
    const detail = (error as { detail: unknown }).detail
    if (typeof detail === 'string') return detail
    if (Array.isArray(detail) && detail.length > 0) {
      const first = detail[0] as { msg?: string; loc?: unknown[] }
      const field = first.loc?.[first.loc.length - 1]
      return field ? `${String(field)}: ${first.msg ?? 'invalid'}` : (first.msg ?? 'Invalid input')
    }
  }
  return 'Something went wrong. Please try again.'
}
