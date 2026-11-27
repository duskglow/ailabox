import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { api, unwrap } from '../api/client'
import { refreshPgp, useMyMethods, usePgpSettings, type Method } from '../lib/pgp'

interface RecipientStatus {
  email: string
  fingerprint?: string | null
  prefer_encrypt?: boolean
}

/** Sign and Encrypt switches for the composer (OpenPGP or S/MIME), with which recipients
 * lack a key or certificate. */
export function SecurityToggles({ sender, recipients, sign, onSign, encrypt, onEncrypt, method, onMethod }: {
  sender: string
  recipients: string[]
  sign: boolean | null
  onSign: (v: boolean) => void
  encrypt: boolean
  onEncrypt: (v: boolean) => void
  method: Method
  onMethod: (m: Method) => void
}) {
  const qc = useQueryClient()
  const mine = useMyMethods(sender)
  const settings = usePgpSettings()
  const usable = method === 'smime' ? mine.smime : mine.openpgp
  const unique = [...new Set(recipients.map((r) => r.toLowerCase()))].sort()
  const status = useQuery({
    queryKey: [method === 'smime' ? 'smime-recipients' : 'pgp-recipients', unique.join(',')],
    enabled: encrypt && unique.length > 0,
    queryFn: async (): Promise<RecipientStatus[]> =>
      method === 'smime'
        ? unwrap(await api.GET('/api/v1/smime/recipients', { params: { query: { email: unique } } }))
        : unwrap(await api.GET('/api/v1/pgp/recipients', { params: { query: { email: unique } } })),
  })
  const lookup = useMutation({
    mutationFn: async (email: string) => unwrap(await api.POST('/api/v1/pgp/keys/lookup', { body: { email } })),
    onSettled: () => refreshPgp(qc),
  })
  if (!mine.loaded || (!mine.openpgp && !mine.smime && !encrypt)) return null
  const what = method === 'smime' ? 'certificate' : 'key'
  const signing = sign ?? (settings.data?.sign_by_default ?? false)
  const missing = (status.data ?? []).filter((r) => !r.fingerprint).map((r) => r.email)
  const allEncryptable = unique.length > 0 && !!status.data && missing.length === 0
  const asked = method === 'openpgp' && (status.data ?? []).some((r) => r.prefer_encrypt)

  return (
    <div className="security-toggles">
      {mine.openpgp && mine.smime && (
        <div className="segmented small" role="radiogroup" aria-label="Encryption method">
          {(['openpgp', 'smime'] as const).map((m) => (
            <button
              key={m}
              type="button"
              role="radio"
              aria-checked={method === m}
              className={method === m ? 'active' : undefined}
              onClick={() => onMethod(m)}
            >
              {m === 'openpgp' ? 'OpenPGP' : 'S/MIME'}
            </button>
          ))}
        </div>
      )}
      <button
        type="button"
        className={encrypt ? 'toggle on' : 'toggle'}
        aria-pressed={encrypt}
        onClick={() => onEncrypt(!encrypt)}
        disabled={!usable}
        title={usable ? `Encrypt with ${method === 'smime' ? 'S/MIME' : 'OpenPGP'}` : `Add a ${what} for ${sender} first (Settings → Encryption)`}
      >
        🔒 Encrypt
      </button>
      <button
        type="button"
        className={signing ? 'toggle on' : 'toggle'}
        aria-pressed={signing}
        onClick={() => onSign(!signing)}
        disabled={!usable}
        title={`Sign with your ${method === 'smime' ? 'certificate' : 'OpenPGP key'}`}
      >
        ✍ Sign
      </button>
      {encrypt && missing.length > 0 && (
        <span className="small error security-missing">
          No {what} for{' '}
          {missing.map((email, i) => (
            <span key={email}>
              {i > 0 && ', '}
              {email}
              {method === 'openpgp' && (
                <>
                  {' '}
                  <button
                    type="button"
                    className="link small"
                    disabled={lookup.isPending}
                    onClick={() => lookup.mutate(email)}
                    title="Ask their domain's Web Key Directory"
                  >
                    find key
                  </button>
                </>
              )}
            </span>
          ))}
          {method === 'smime' && <span> — they need to send you a signed message first.</span>}
          {lookup.isSuccess && lookup.data === null && <span> — none published.</span>}
        </span>
      )}
      {encrypt && allEncryptable && <span className="small muted">Encrypted for everyone.</span>}
      {!encrypt && asked && usable && <span className="small muted">A recipient asked for encrypted mail.</span>}
    </div>
  )
}
