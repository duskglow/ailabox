import type { components } from '../api/schema'
import { groupFingerprint } from '../lib/pgp'

type Security = components['schemas']['SecurityOut']

/** One line above an OpenPGP message: encrypted or not, and who signed it. */
export function MessageSecurity({ security: s }: { security: Security }) {
  const sig = s.signature
  const signer = sig?.signer ?? (sig?.fingerprint ? groupFingerprint(sig.fingerprint.slice(-16)) : 'an unknown key')
  let signText: string | null = null
  let tone: 'ok' | 'warn' | 'bad' | 'plain' = 'plain'
  if (sig?.status === 'verified') {
    const via = s.method === 'smime' && sig.issuer ? ` (certificate from ${sig.issuer})` : ''
    signText = sig.matches_sender
      ? `Signed by ${signer}${via}`
      : `Signed by ${signer}${via}, which isn't the sender's ${s.method === 'smime' ? 'certificate' : 'key'}`
    tone = sig.matches_sender ? 'ok' : 'warn'
  } else if (sig?.status === 'bad') {
    signText = "The signature doesn't match: the message changed after it was signed"
    tone = 'bad'
  } else if (sig?.status === 'unknown') {
    signText =
      s.method === 'smime'
        ? sig.signer
          ? `Signed by ${sig.signer}, with a certificate from ${sig.issuer ?? 'an issuer'} that isn't trusted here`
          : "Signed with a certificate that isn't in the message, so it can't be checked"
        : "Signed with a key you don't have, so it can't be checked"
    tone = 'warn'
  } else if (sig?.status === 'unchecked') {
    signText = `Signed by ${signer}; Ailabox can't check this kind of signature yet`
    tone = 'warn'
  }
  if (s.error) tone = 'bad'
  return (
    <div className={`message-security ${tone}`} role="note">
      {s.encrypted && <span className="security-item">🔒 Encrypted{s.method === 'smime' ? ' (S/MIME)' : ''}</span>}
      {signText && (
        <span className="security-item" title={sig?.fingerprint ? groupFingerprint(sig.fingerprint) : undefined}>
          {tone === 'ok' ? '✓' : tone === 'bad' ? '⚠' : '?'} {signText}
        </span>
      )}
      {s.error && <span className="security-item">{s.error}</span>}
    </div>
  )
}
