import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useEffect, useState } from 'react'
import { api, unwrap } from '../api/client'
import { shortDate } from '../lib/format'
import { currentSubscription, disablePush, enablePush, isStandalone, pushSupported, useInstall } from '../lib/pwa'

/** Notifications for new mail on this device, other devices, and installing the app. */
export function NotificationSettings() {
  const qc = useQueryClient()
  const install = useInstall()
  const supported = pushSupported()
  const [here, setHere] = useState<string | null | undefined>(undefined) // this browser's endpoint
  useEffect(() => {
    void currentSubscription().then((s) => setHere(s?.endpoint ?? null))
  }, [])
  const devices = useQuery({
    queryKey: ['push-devices'],
    queryFn: async () => unwrap(await api.GET('/api/v1/push/subscriptions')),
  })
  const settings = useQuery({
    queryKey: ['push-settings'],
    queryFn: async () => unwrap(await api.GET('/api/v1/push/settings')),
  })
  const refresh = () => void qc.invalidateQueries({ queryKey: ['push-devices'] })
  const toggle = useMutation({
    mutationFn: async (on: boolean) => {
      if (on) await enablePush()
      else await disablePush()
    },
    onSettled: () => {
      void currentSubscription().then((s) => setHere(s?.endpoint ?? null))
      refresh()
    },
  })
  const test = useMutation({
    mutationFn: async () => unwrap(await api.POST('/api/v1/push/test')),
  })
  const remove = useMutation({
    mutationFn: async (id: string) =>
      unwrap(await api.DELETE('/api/v1/push/subscriptions/{subscription_id}', { params: { path: { subscription_id: id } } })),
    onSuccess: refresh,
  })
  const details = useMutation({
    mutationFn: async (on: boolean) => unwrap(await api.PUT('/api/v1/push/settings', { body: { details: on } })),
    onSuccess: () => void qc.invalidateQueries({ queryKey: ['push-settings'] }),
  })
  const ios = /iPhone|iPad/.test(navigator.userAgent)
  const error = toggle.error ?? test.error ?? remove.error ?? details.error

  return (
    <section className="settings-section">
      <h3>Notifications and the app</h3>
      {install && !isStandalone() && (
        <p className="small">
          <button onClick={() => void install()}>Install Neutron as an app</button>{' '}
          <span className="muted">It opens in its own window, and on phones from the home screen.</span>
        </p>
      )}
      {supported ? (
        <label className="check-row small">
          <input
            type="checkbox"
            checked={!!here}
            disabled={here === undefined || toggle.isPending}
            onChange={(e) => toggle.mutate(e.target.checked)}
          />{' '}
          Notify me about new mail on this device
        </label>
      ) : (
        <p className="muted small">
          {ios && !isStandalone()
            ? 'On iPhone and iPad, notifications work once Neutron is on your Home Screen: tap Share, then "Add to Home Screen", and open it from there.'
            : "This browser can't show notifications for Neutron. They need a secure (https) connection."}
        </p>
      )}
      {settings.data && (
        <label className="check-row small">
          <input
            type="checkbox"
            checked={settings.data.details}
            onChange={(e) => details.mutate(e.target.checked)}
          />{' '}
          Show the sender and subject (off: just "New mail", also on the lock screen)
        </label>
      )}
      <p className="muted small">
        Notifications come for new mail in your inbox after your rules have run, so mail a rule
        files away stays quiet. They pass through your browser's push service encrypted.
      </p>
      {(devices.data?.length ?? 0) > 0 && (
        <table className="key-table">
          <thead>
            <tr>
              <th>Device</th>
              <th>Added</th>
              <th>Last notified</th>
              <th />
            </tr>
          </thead>
          <tbody>
            {devices.data?.map((d) => (
              <tr key={d.id}>
                <td>{d.label}</td>
                <td className="small">{shortDate(d.created_at)}</td>
                <td className="small">{d.last_sent_at ? shortDate(d.last_sent_at) : '—'}</td>
                <td>
                  <button className="link small danger" onClick={() => remove.mutate(d.id)} disabled={remove.isPending}>
                    Remove
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      <div className="inline-fields">
        {(devices.data?.length ?? 0) > 0 && (
          <button onClick={() => test.mutate()} disabled={test.isPending}>
            Send a test notification
          </button>
        )}
        {test.data && (
          <span className="small muted">
            Sent to {test.data.sent} device{test.data.sent === 1 ? '' : 's'}
            {test.data.failed ? `; ${test.data.failed} failed` : ''}.
          </span>
        )}
        {error && <span className="error small">{error.message}</span>}
      </div>
    </section>
  )
}
