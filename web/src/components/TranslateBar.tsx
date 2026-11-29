import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import { api, unwrap, type User } from '../api/client'
import type { components } from '../api/schema'

type Offer = components['schemas']['Offer']
export type Translation = components['schemas']['TranslationOut']

interface Props {
  messageId: string
  offer: Offer
  translation: Translation | null
  onTranslation: (t: Translation | null) => void
  onNotice: (text: string) => void
}

/** Offers a translation of a message in a language you don't read. The original stays
 * on screen until you ask; the translation is plain text. */
export function TranslateBar({ messageId, offer, translation, onTranslation, onNotice }: Props) {
  const qc = useQueryClient()
  const me = qc.getQueryData<User>(['me'])
  const [installing, setInstalling] = useState(false)

  const translate = useMutation({
    mutationFn: async () =>
      unwrap(
        await api.POST('/api/v1/messages/{message_id}/translate', {
          params: { path: { message_id: messageId } },
        }),
      ),
    onSuccess: (t) => onTranslation(t),
    onError: (e) => onNotice(e.message),
  })

  // While a language pack downloads, watch its progress; refresh the message when done.
  const progress = useQuery({
    queryKey: ['translation-config'],
    enabled: installing,
    refetchInterval: 2000,
    queryFn: async () => {
      const c = unwrap(await api.GET('/api/v1/admin/translation'))
      const busy = c.installed.filter((p) => p.installing)
      const failed = c.installed.find((p) => p.error)
      if (failed) {
        setInstalling(false)
        onNotice(`Installing ${failed.source_name} failed: ${failed.error}`)
      } else if (!busy.length) {
        setInstalling(false)
        void qc.invalidateQueries({ queryKey: ['message', messageId] })
      }
      return c
    },
  })
  const install = useMutation({
    mutationFn: async () =>
      unwrap(await api.POST('/api/v1/admin/translation/install', { body: { lang: offer.lang } })),
    onSuccess: (r) => {
      if (r.packs.length) setInstalling(true)
      else void qc.invalidateQueries({ queryKey: ['message', messageId] })
    },
    onError: (e) => onNotice(e.message),
  })

  const busy = progress.data?.installed.filter((p) => p.installing) ?? []
  const done = busy.reduce((n, p) => n + p.downloaded, 0)
  const size = busy.reduce((n, p) => n + p.size, 0)

  if (translation) {
    return (
      <div className="translate-bar small">
        {translation.engine === 'llm'
          ? `Translated from ${translation.source_name} by the language model. It can get things wrong, leave things out or add things that aren't there; check the original for anything that matters.`
          : `Translated by Ailabox from ${translation.source_name}. Machine translation can be wrong.`}{' '}
        <button className="link small" onClick={() => onTranslation(null)}>
          Show original
        </button>
      </div>
    )
  }
  return (
    <div className="translate-bar small">
      Written in {offer.lang_name}.{' '}
      {offer.status === 'ready' ? (
        <button className="link small" onClick={() => translate.mutate()} disabled={translate.isPending}>
          {translate.isPending
            ? offer.engine === 'llm'
              ? 'Translating with the language model (this can take a minute)…'
              : 'Translating…'
            : `Translate to ${offer.target_name}`}
        </button>
      ) : offer.status === 'unsupported' ? (
        <span className="muted">Translating it isn't available.</span>
      ) : installing || install.isPending ? (
        <span className="muted">
          Installing {offer.lang_name}
          {size > 0 ? `: ${Math.round((100 * done) / size)}%` : '…'}
        </span>
      ) : me?.is_admin ? (
        <button className="link small" onClick={() => install.mutate()}>
          Install {offer.lang_name} translation (about 100–150 MB)
        </button>
      ) : (
        <span className="muted">Translation from {offer.lang_name} isn't installed; an administrator can add it.</span>
      )}
    </div>
  )
}

/** A translation, shown as plain text: nothing in it is a link. */
export function TranslatedText({ text, lang }: { text: string; lang: string }) {
  return (
    <div className="translated-text" lang={lang}>
      {text.split(/\n{2,}/).map((para, i) => (
        <p key={i}>
          {para.split('\n').map((line, j) => (
            <span key={j}>
              {j > 0 && <br />}
              {line}
            </span>
          ))}
        </p>
      ))}
    </div>
  )
}
