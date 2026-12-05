import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { api, unwrap } from '../api/client'
import type { components } from '../api/schema'

export type MySettings = components['schemas']['MySettingsOut']
export type ManagedSetting = MySettings['settings'][number]

/** Your managed settings (each with whether it's locked) and what you're allowed to do. */
export function useMySettings() {
  return useQuery({
    queryKey: ['my-settings'],
    queryFn: async () => unwrap(await api.GET('/api/v1/me/settings')),
    staleTime: 30_000,
  })
}

/** Make your own choices; null goes back to the default. */
export function useChoose() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (choices: Record<string, unknown>) =>
      unwrap(await api.PATCH('/api/v1/me/settings', { body: { choices } })),
    onSuccess: (s) => {
      qc.setQueryData(['my-settings'], s)
      // Today, Senders and translation offers depend on these.
      void qc.invalidateQueries({ queryKey: ['today'] })
      void qc.invalidateQueries({ queryKey: ['message'] })
    },
  })
}
