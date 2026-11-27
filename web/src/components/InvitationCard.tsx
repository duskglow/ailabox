import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { api, unwrap } from '../api/client'
import { STATUS_TEXT, TZ, refreshCalendar, whenText, type Rsvp } from '../lib/calendar'

/** A calendar invitation, reply or cancellation in a message, with the answer buttons. */
export function InvitationCard({ messageId }: { messageId: string }) {
  const qc = useQueryClient()
  const inv = useQuery({
    queryKey: ['invitation', messageId],
    queryFn: async () =>
      unwrap(await api.GET('/api/v1/messages/{message_id}/invitation', { params: { path: { message_id: messageId } } })),
    retry: false,
  })
  const add = useMutation({
    mutationFn: async () =>
      unwrap(await api.POST('/api/v1/messages/{message_id}/invitation/add', { params: { path: { message_id: messageId } } })),
    onSuccess: () => refreshCalendar(qc),
  })
  const rsvp = useMutation({
    mutationFn: async ({ eventId, status }: { eventId: string; status: Rsvp }) =>
      unwrap(
        await api.POST('/api/v1/calendar/events/{event_id}/rsvp', {
          params: { path: { event_id: eventId }, query: { tz: TZ } },
          body: { status },
        }),
      ),
    onSuccess: () => refreshCalendar(qc),
  })
  const remove = useMutation({
    mutationFn: async (eventId: string) =>
      unwrap(await api.DELETE('/api/v1/calendar/events/{event_id}', { params: { path: { event_id: eventId } } })),
    onSuccess: () => refreshCalendar(qc),
  })
  if (inv.isPending || inv.isError) return null
  const i = inv.data
  const error = add.error ?? rsvp.error ?? remove.error
  const organizer = i.organizer_name || i.organizer

  return (
    <div className={`invitation${i.method === 'cancel' ? ' cancelled' : ''}`} role="group" aria-label="Calendar invitation">
      <div className="invitation-icon" aria-hidden="true">
        📅
      </div>
      <div className="invitation-body">
        <strong>{i.title || '(no title)'}</strong>
        {i.method === 'cancel' && <span className="badge rsvp declined">Cancelled</span>}
        <div className="small">
          {whenText(i)}
          {i.recurring && ', repeating'}
        </div>
        {i.location && <div className="small muted">📍 {i.location}</div>}
        {organizer && i.method !== 'reply' && <div className="small muted">From {organizer}</div>}
        {i.method === 'reply' &&
          i.replies.map((g) => (
            <div key={g.email} className="small">
              {g.name || g.email}: <strong>{STATUS_TEXT[g.status] ?? g.status}</strong>
            </div>
          ))}
        <div className="inline-fields invitation-actions">
          {i.method === 'request' && i.can_respond && i.event_id && (
            <>
              <span className="small">Going?</span>
              {(['accepted', 'tentative', 'declined'] as const).map((s) => (
                <button
                  key={s}
                  className={i.my_status === s ? 'primary' : undefined}
                  aria-pressed={i.my_status === s}
                  disabled={rsvp.isPending}
                  onClick={() => rsvp.mutate({ eventId: i.event_id!, status: s })}
                >
                  {s === 'accepted' ? 'Yes' : s === 'tentative' ? 'Maybe' : 'No'}
                </button>
              ))}
            </>
          )}
          {(i.method === 'request' || i.method === 'publish') && !i.event_id && (
            <button disabled={add.isPending} onClick={() => add.mutate()}>
              Add to calendar
            </button>
          )}
          {i.method === 'request' && i.event_id && !i.can_respond && <span className="small muted">In your calendar</span>}
          {i.method === 'cancel' && i.event_id && (
            <button className="danger" disabled={remove.isPending} onClick={() => remove.mutate(i.event_id!)}>
              Remove from calendar
            </button>
          )}
          {error && <span className="error small">{error.message}</span>}
        </div>
      </div>
    </div>
  )
}
