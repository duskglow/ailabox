import { useQuery } from '@tanstack/react-query'
import { useState } from 'react'
import { api, unwrap } from '../api/client'

// Problems that stop mail arriving or being processed; the rest wait in Mail server settings.
const SERIOUS = new Set(['blocked_internal', 'relayed_without_proxy', 'no_mail', 'sync_behind', 'ai_unreachable'])

/** A banner for administrators while the mail server has a problem. */
export function MailServerBanner({ onOpen }: { onOpen: () => void }) {
  const [dismissed, setDismissed] = useState(false)
  const status = useQuery({
    queryKey: ['mailserver-status'],
    queryFn: async () => unwrap(await api.GET('/api/v1/admin/mailserver/status')),
    refetchInterval: 5 * 60_000,
    retry: false,
  })
  const serious = status.data?.problems.filter((p) => SERIOUS.has(p.code))
  if (dismissed || !serious?.length) return null
  return (
    <div className="server-banner" role="alert">
      <span>{serious[0].message}</span>{' '}
      <button className="link" onClick={onOpen}>
        Open Mail server settings
      </button>{' '}
      <button className="link" aria-label="Dismiss" onClick={() => setDismissed(true)}>
        ×
      </button>
    </div>
  )
}
