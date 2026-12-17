import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import Image from '@tiptap/extension-image'
import Placeholder from '@tiptap/extension-placeholder'
import { EditorContent, useEditor, type Editor } from '@tiptap/react'
import StarterKit from '@tiptap/starter-kit'
import { useCallback, useEffect, useRef, useState } from 'react'
import {
  api,
  unwrap,
  uploadFile,
  type ComposeBody,
  type DraftDetail,
  type Identity,
  type Recipient,
} from '../api/client'
import {
  editorToMail,
  initialState,
  newCid,
  randomId,
  type ComposeInit,
  type InitialState,
} from '../lib/compose'
import { fileSize } from '../lib/format'
import { refreshMail } from '../lib/mail'
import { sendLaterPresets } from '../lib/when'
import { RecipientField } from './RecipientField'
import { SecurityToggles } from './SecurityToggles'
import { useDefaultMethod, type Method } from '../lib/pgp'
import { WhenDialog } from './WhenDialog'

/** Images keep their cid so they can be sent inline. */
const InlineImage = Image.extend({
  addAttributes() {
    return {
      ...this.parent?.(),
      cid: {
        default: null,
        parseHTML: (el) => el.getAttribute('data-cid'),
        renderHTML: (attrs) => (attrs.cid ? { 'data-cid': attrs.cid } : {}),
      },
    }
  },
})

interface Attachment {
  key: string
  blob_id: string | null // null while uploading
  name: string
  type: string
  size: number
  cid: string | null
  error?: string
}

export interface SentInfo {
  submissionId: string
  subject: string
  /** Set when the message was scheduled to send later. */
  sendAt: Date | null
  undoSeconds: number
}

interface Props {
  init: ComposeInit
  /** How long a sent message is held so it can be undone. */
  undoSeconds: number
  onClose: (message?: string) => void
  onSent: (info: SentInfo) => void
}

const SEND_LATER_LIMIT_MS = 30 * 24 * 3600 * 1000 - 3600 * 1000
const NEW_ADDRESS = '__new_address__'

export function Composer(props: Props) {
  const identities = useQuery({
    queryKey: ['identities'],
    queryFn: async () => unwrap(await api.GET('/api/v1/identities')),
  })
  const draft = useQuery({
    queryKey: ['draft', props.init.kind === 'draft' ? props.init.draftId : null],
    enabled: props.init.kind === 'draft',
    gcTime: 0,
    queryFn: async () => {
      const id = (props.init as { draftId: string }).draftId
      return unwrap(await api.GET('/api/v1/drafts/{draft_id}', { params: { path: { draft_id: id } } }))
    },
  })

  if (identities.isError || draft.isError) {
    return (
      <ComposerFrame title="New message" onClose={() => props.onClose()}>
        <p className="error">{(identities.error ?? draft.error)?.message}</p>
      </ComposerFrame>
    )
  }
  if (!identities.data || (props.init.kind === 'draft' && !draft.data)) {
    return (
      <ComposerFrame title="New message" onClose={() => props.onClose()}>
        <p className="muted">Loading…</p>
      </ComposerFrame>
    )
  }
  return <ComposerForm {...props} identities={identities.data} draft={draft.data ?? null} />
}

function ComposerFrame(props: { title: string; onClose: () => void; children: React.ReactNode }) {
  return (
    <section className="composer" role="dialog" aria-label={props.title}>
      <header className="composer-head">
        <h2>{props.title}</h2>
        <button className="icon" onClick={props.onClose} aria-label="Close" title="Close (saves a draft)">
          ×
        </button>
      </header>
      {props.children}
    </section>
  )
}

function fromDraft(d: DraftDetail): InitialState {
  return {
    identityId: d.identity_id ?? null,
    to: d.to.map((a) => ({ email: a.email, name: a.name })),
    cc: d.cc.map((a) => ({ email: a.email, name: a.name })),
    bcc: d.bcc.map((a) => ({ email: a.email, name: a.name })),
    subject: d.subject,
    html: d.html,
    replyToMessageId: d.reply_to_message_id ?? null,
    forwardAttachments: [],
  }
}

function ComposerForm({
  init,
  identities,
  draft,
  undoSeconds,
  onClose,
  onSent,
}: Props & { identities: Identity[]; draft: DraftDetail | null }) {
  const qc = useQueryClient()
  const [start] = useState(() => (draft ? fromDraft(draft) : initialState(init, identities)))
  const [identityId, setIdentityId] = useState(start.identityId ?? identities[0]?.id ?? '')
  const [to, setTo] = useState<Recipient[]>(start.to)
  const [cc, setCc] = useState<Recipient[]>(start.cc)
  const [bcc, setBcc] = useState<Recipient[]>(start.bcc)
  const [showCc, setShowCc] = useState(start.cc.length > 0 || start.bcc.length > 0)
  const [subject, setSubject] = useState(start.subject)
  const [attachments, setAttachments] = useState<Attachment[]>(() => [
    ...(draft?.attachments ?? []).map((a) => ({ ...a, key: a.blob_id, size: 0, cid: a.cid ?? null })),
    ...start.forwardAttachments.map((a) => ({ ...a, key: a.blob_id, cid: null })),
  ])
  const [draftId, setDraftId] = useState<string | null>(draft?.draft_id ?? null)
  // OpenPGP: sign follows the account default until switched; replies to encrypted mail
  // start encrypted.
  const [sign, setSign] = useState<boolean | null>(null)
  const [chosenMethod, setMethod] = useState<Method | null>(() =>
    !draft && init.kind !== 'new' && init.kind !== 'draft' && init.detail.security?.encrypted
      ? init.detail.security.method
      : null,
  )
  const [encrypt, setEncrypt] = useState(
    () => !draft && init.kind !== 'new' && init.kind !== 'draft' && !!init.detail.security?.encrypted,
  )
  const [dirty, setDirty] = useState(false)
  const [status, setStatus] = useState('')
  const [error, setError] = useState('')
  const fileInput = useRef<HTMLInputElement>(null)
  const saving = useRef<Promise<string | null> | null>(null)
  const draftIdRef = useRef<string | null>(draftId)
  const editorRef = useRef<Editor | null>(null)

  const touch = () => setDirty(true)

  const addFiles = useCallback(async (files: File[], editor: Editor | null, inline: boolean) => {
    for (const file of files) {
      const key = randomId()
      const isImage = /^image\/(png|jpeg|gif|webp)$/.test(file.type)
      const cid = inline && isImage ? newCid() : null
      setAttachments((xs) => [
        ...xs,
        { key, blob_id: null, name: file.name || 'image.png', type: file.type, size: file.size, cid },
      ])
      if (cid && editor) {
        editor
          .chain()
          .focus()
          .insertContent({ type: 'image', attrs: { src: URL.createObjectURL(file), cid } })
          .run()
      }
      try {
        const up = await uploadFile(file, file.name || 'image.png')
        setAttachments((xs) => xs.map((a) => (a.key === key ? { ...a, blob_id: up.blob_id, type: up.type } : a)))
        setDirty(true)
      } catch (e) {
        setAttachments((xs) =>
          xs.map((a) => (a.key === key ? { ...a, error: (e as Error).message } : a)),
        )
      }
    }
  }, [])

  const editor = useEditor({
    extensions: [
      StarterKit.configure({ link: { openOnClick: false, autolink: true } }),
      InlineImage.configure({ inline: true, allowBase64: false }),
      Placeholder.configure({ placeholder: 'Write your message…' }),
    ],
    content: start.html,
    onUpdate: () => setDirty(true),
    editorProps: {
      handlePaste: (_view, event) => {
        const files = Array.from(event.clipboardData?.files ?? []).filter((f) => f.type.startsWith('image/'))
        if (!files.length) return false
        void addFiles(files, editorRef.current, true)
        return true
      },
      handleDrop: (_view, event) => {
        const files = Array.from((event as DragEvent).dataTransfer?.files ?? [])
        if (!files.length) return false
        const images = files.filter((f) => f.type.startsWith('image/'))
        const others = files.filter((f) => !f.type.startsWith('image/'))
        void addFiles(images, editorRef.current, true)
        void addFiles(others, null, false)
        return true
      },
    },
  })
  useEffect(() => {
    editorRef.current = editor
  }, [editor])

  // Focus the body for replies, the To field for new messages.
  useEffect(() => {
    if (init.kind !== 'new' && editor) editor.commands.focus('start')
  }, [editor, init.kind])

  const body = useCallback((): ComposeBody | null => {
    if (!editor) return null
    const { html, cids } = editorToMail(editor.getHTML())
    return {
      identity_id: identityId,
      to,
      cc,
      bcc,
      subject,
      html,
      attachments: attachments
        .filter((a) => a.blob_id && (!a.cid || cids.has(a.cid)))
        .map((a) => ({ blob_id: a.blob_id!, name: a.name, type: a.type, cid: a.cid })),
      reply_to_message_id: start.replyToMessageId,
      draft_id: draftId,
      delay_seconds: 0,
      encrypt: false,
      method: "openpgp",
    }
  }, [editor, identityId, to, cc, bcc, subject, attachments, start.replyToMessageId, draftId])

  const saveDraft = useCallback(async (): Promise<string | null> => {
    const b = body()
    if (!b) return null
    if (saving.current) await saving.current
    const run = (async () => {
      setStatus('Saving…')
      const r = await api.POST('/api/v1/drafts', { body: { ...b, draft_id: draftIdRef.current } })
      if (!r.data) {
        setStatus('Draft not saved')
        return null
      }
      draftIdRef.current = r.data.draft_id
      setDraftId(r.data.draft_id)
      setStatus('Draft saved')
      void refreshMail(qc)
      return r.data.draft_id
    })()
    saving.current = run
    try {
      return await run
    } finally {
      saving.current = null
    }
  }, [body, qc])

  // Autosave a couple of seconds after typing stops.
  useEffect(() => {
    if (!dirty) return
    const t = setTimeout(() => {
      setDirty(false)
      void saveDraft()
    }, 2500)
    return () => clearTimeout(t)
  }, [dirty, saveDraft, to, cc, bcc, subject, identityId, attachments])

  /** Make a random alias on the current address's domain and send from it. */
  const newAddress = async () => {
    const current = identities.find((i) => i.id === identityId) ?? identities[0]
    const domain = current?.email.split('@')[1]
    if (!domain) return
    const site = window.prompt(`New address at ${domain}. Who is it for? (optional, e.g. shop.example)`, '')
    if (site === null) return
    try {
      const made = unwrap(await api.POST('/api/v1/addresses', { body: { domain, site: site || null } }))
      const list = await qc.fetchQuery({
        queryKey: ['identities'],
        queryFn: async () => unwrap(await api.GET('/api/v1/identities')),
        staleTime: 0,
      })
      const ident = list.find((i) => i.email === made.address)
      if (ident) {
        setIdentityId(ident.id)
        touch()
      }
      void qc.invalidateQueries({ queryKey: ['addresses'] })
    } catch (e) {
      setError((e as Error).message)
    }
  }

  const [laterOpen, setLaterOpen] = useState(false)
  const sender = identities.find((i) => i.id === identityId)?.email ?? ''
  const defaultMethod = useDefaultMethod(sender)
  const method = chosenMethod ?? defaultMethod
  const pgpOptions = { encrypt, method, ...(sign === null ? {} : { sign }) }
  const send = useMutation({
    mutationFn: async (at?: Date) => {
      if (saving.current) await saving.current
      const b = body()
      if (!b) throw new Error('Editor not ready')
      if (!b.to?.length && !b.cc?.length && !b.bcc?.length) throw new Error('Add at least one recipient.')
      if (attachments.some((a) => !a.blob_id && !a.error)) throw new Error('Wait for attachments to finish uploading.')
      return unwrap(
        await api.POST('/api/v1/send', {
          body: at
            ? { ...b, ...pgpOptions, draft_id: draftIdRef.current, send_at: at.toISOString() }
            : { ...b, ...pgpOptions, draft_id: draftIdRef.current, delay_seconds: undoSeconds },
        }),
      )
    },
    onSuccess: (r, at) => {
      setDirty(false)
      onSent({
        submissionId: r.submission_id,
        subject,
        sendAt: at ? new Date(r.send_at ?? at) : null,
        undoSeconds: undoSeconds,
      })
    },
    onError: (e) => setError(e.message),
  })

  const discard = async () => {
    setDirty(false)
    if (saving.current) await saving.current
    const id = draftIdRef.current
    if (id) {
      await api.DELETE('/api/v1/drafts/{draft_id}', { params: { path: { draft_id: id } } })
      void refreshMail(qc)
    }
    onClose(id ? 'Draft discarded' : undefined)
  }

  const close = async () => {
    const hasContent = to.length || subject || (editor && !editor.isEmpty)
    if (dirty && hasContent) {
      setDirty(false)
      await saveDraft()
      onClose('Draft saved')
    } else {
      onClose(draftIdRef.current ? 'Draft saved' : undefined)
    }
  }

  const onKeyDown = (e: React.KeyboardEvent) => {
    if ((e.ctrlKey || e.metaKey) && e.key === 'Enter') {
      e.preventDefault()
      send.mutate(undefined)
    } else if (e.key === 'Escape') {
      e.preventDefault()
      void close()
    }
  }

  const title = init.kind === 'new' || init.kind === 'draft' ? subject || 'New message' : subject

  return (
    <section className="composer" role="dialog" aria-label={title} onKeyDown={onKeyDown}>
      <header className="composer-head">
        <h2>{title}</h2>
        <button className="icon" onClick={() => void close()} aria-label="Close" title="Close (saves a draft)">
          ×
        </button>
      </header>
      <div className="composer-fields">
        {identities.length > 1 ? (
          <div className="recipient-field">
            <label className="recipient-label" htmlFor="compose-from">
              From
            </label>
            <select
              id="compose-from"
              value={identityId}
              onChange={(e) => {
                if (e.target.value === NEW_ADDRESS) {
                  void newAddress()
                  return
                }
                setIdentityId(e.target.value)
                touch()
              }}
            >
              {identities.map((i) => (
                <option key={i.id} value={i.id}>
                  {i.name ? `${i.name} <${i.email}>` : i.email}
                </option>
              ))}
              <option value={NEW_ADDRESS}>+ New address…</option>
            </select>
          </div>
        ) : null}
        <div className="recipient-row">
          <RecipientField
            label="To"
            value={to}
            onChange={(v) => {
              setTo(v)
              touch()
            }}
            autoFocus={init.kind === 'new'}
          />
          {!showCc && (
            <button type="button" className="link small" onClick={() => setShowCc(true)}>
              Cc Bcc
            </button>
          )}
        </div>
        {showCc && (
          <>
            <RecipientField label="Cc" value={cc} onChange={(v) => (setCc(v), touch())} />
            <RecipientField label="Bcc" value={bcc} onChange={(v) => (setBcc(v), touch())} />
          </>
        )}
        <input
          className="composer-subject"
          placeholder="Subject"
          aria-label="Subject"
          value={subject}
          onChange={(e) => {
            setSubject(e.target.value)
            touch()
          }}
          onKeyDown={(e) => {
            // Tab or Enter goes straight to the message body.
            if ((e.key === 'Tab' && !e.shiftKey) || e.key === 'Enter') {
              e.preventDefault()
              editor?.commands.focus('start')
            }
          }}
        />
      </div>
      <FormatBar editor={editor} onAttach={() => fileInput.current?.click()} />
      <div
        className="composer-body"
        onMouseDown={(e) => {
          // Clicking the empty space below the text puts the cursor at the end.
          if (e.target === e.currentTarget && editor) {
            e.preventDefault()
            editor.commands.focus('end')
          }
        }}
      >
        <EditorContent editor={editor} className="composer-editor" />
      </div>
      {attachments.filter((a) => !a.cid).length > 0 && (
        <ul className="composer-attachments">
          {attachments
            .filter((a) => !a.cid)
            .map((a) => (
              <li key={a.key} className={a.error ? 'error' : undefined}>
                <span className="attachment-name">{a.name}</span>
                <span className="muted small">
                  {a.error ? a.error : a.blob_id ? (a.size ? fileSize(a.size) : '') : 'Uploading…'}
                </span>
                <button
                  type="button"
                  className="chip-remove"
                  aria-label={`Remove ${a.name}`}
                  onClick={() => {
                    setAttachments((xs) => xs.filter((x) => x.key !== a.key))
                    touch()
                  }}
                >
                  ×
                </button>
              </li>
            ))}
        </ul>
      )}
      <input
        ref={fileInput}
        type="file"
        multiple
        hidden
        onChange={(e) => {
          void addFiles(Array.from(e.target.files ?? []), null, false)
          e.target.value = ''
        }}
      />
      <SecurityToggles
        sender={sender}
        recipients={[...to, ...cc, ...bcc].map((r) => r.email)}
        sign={sign}
        onSign={setSign}
        encrypt={encrypt}
        onEncrypt={setEncrypt}
        method={method}
        onMethod={setMethod}
      />
      <footer className="composer-foot">
        <button className="primary" onClick={() => send.mutate(undefined)} disabled={send.isPending} title="Send (Ctrl+Enter)">
          {send.isPending ? 'Sending…' : 'Send'}
        </button>
        <button onClick={() => setLaterOpen(true)} disabled={send.isPending} title="Choose when it's sent">
          Send later…
        </button>
        {laterOpen && (
          <WhenDialog
            title="Send later"
            presets={sendLaterPresets()}
            max={new Date(Date.now() + SEND_LATER_LIMIT_MS)}
            onClose={() => setLaterOpen(false)}
            onPick={(at) => {
              setLaterOpen(false)
              send.mutate(at)
            }}
          />
        )}
        <span className="muted small composer-status" role="status">
          {error ? <span className="error">{error}</span> : status}
        </span>
        <button className="link danger" onClick={() => void discard()}>
          Discard
        </button>
      </footer>
    </section>
  )
}

function FormatBar({ editor, onAttach }: { editor: Editor | null; onAttach: () => void }) {
  if (!editor) return null
  const btn = (label: string, title: string, active: boolean, run: () => void) => (
    <button
      type="button"
      className={active ? 'fmt active' : 'fmt'}
      title={title}
      aria-label={title}
      aria-pressed={active}
      onMouseDown={(e) => {
        e.preventDefault()
        run()
      }}
    >
      {label}
    </button>
  )
  return (
    <div className="format-bar" role="toolbar" aria-label="Formatting">
      {btn('B', 'Bold (Ctrl+B)', editor.isActive('bold'), () => editor.chain().focus().toggleBold().run())}
      {btn('I', 'Italic (Ctrl+I)', editor.isActive('italic'), () => editor.chain().focus().toggleItalic().run())}
      {btn('•', 'Bulleted list', editor.isActive('bulletList'), () =>
        editor.chain().focus().toggleBulletList().run(),
      )}
      {btn('1.', 'Numbered list', editor.isActive('orderedList'), () =>
        editor.chain().focus().toggleOrderedList().run(),
      )}
      {btn('❝', 'Quote', editor.isActive('blockquote'), () => editor.chain().focus().toggleBlockquote().run())}
      {btn('🔗', 'Link', editor.isActive('link'), () => {
        const prev = editor.getAttributes('link').href as string | undefined
        const url = window.prompt('Link address', prev ?? 'https://')
        if (url === null) return
        if (url === '' || url === 'https://') editor.chain().focus().unsetLink().run()
        else editor.chain().focus().extendMarkRange('link').setLink({ href: url }).run()
      })}
      <span className="format-gap" />
      <button type="button" className="fmt" onClick={onAttach} title="Attach files">
        📎 Attach
      </button>
    </div>
  )
}
