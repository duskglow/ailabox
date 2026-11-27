import { useQuery, type QueryClient } from '@tanstack/react-query'
import { api, unwrap } from '../api/client'

export type Method = 'openpgp' | 'smime'

export function usePgpKeys() {
  return useQuery({
    queryKey: ['pgp-keys'],
    staleTime: 60_000,
    queryFn: async () => unwrap(await api.GET('/api/v1/pgp/keys')),
  })
}

export function useSmimeCerts() {
  return useQuery({
    queryKey: ['smime-certs'],
    staleTime: 60_000,
    queryFn: async () => unwrap(await api.GET('/api/v1/smime/certs')),
  })
}

export function usePgpSettings() {
  return useQuery({
    queryKey: ['pgp-settings'],
    staleTime: 60_000,
    queryFn: async () => unwrap(await api.GET('/api/v1/pgp/settings')),
  })
}

/** Which methods I can sign with from this address: OpenPGP key, S/MIME certificate. */
export function useMyMethods(sender: string): { openpgp: boolean; smime: boolean; loaded: boolean } {
  const keys = usePgpKeys()
  const certs = useSmimeCerts()
  const email = sender.toLowerCase()
  return {
    openpgp: (keys.data?.own ?? []).some((k) => !k.expired && k.emails.includes(email)),
    smime: (certs.data?.own ?? []).some((c) => !c.expired && c.emails.includes(email)),
    loaded: !!keys.data && !!certs.data,
  }
}

/** The method to use unless chosen: OpenPGP if I have a key, else S/MIME if I have a certificate. */
export function useDefaultMethod(sender: string): Method {
  const mine = useMyMethods(sender)
  return mine.openpgp || !mine.smime ? 'openpgp' : 'smime'
}

export function refreshPgp(qc: QueryClient) {
  void qc.invalidateQueries({ queryKey: ['pgp-keys'] })
  void qc.invalidateQueries({ queryKey: ['smime-certs'] })
  void qc.invalidateQueries({ queryKey: ['pgp-recipients'] })
  void qc.invalidateQueries({ queryKey: ['smime-recipients'] })
  void qc.invalidateQueries({ queryKey: ['pgp-settings'] })
  void qc.invalidateQueries({ queryKey: ['message'] })
}

/** "ABCD 1234 …" groups of four, upper case, for showing fingerprints. */
export function groupFingerprint(fpr: string): string {
  return fpr.toUpperCase().replace(/(.{4})/g, '$1 ').trim()
}
