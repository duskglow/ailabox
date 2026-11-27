import type { QueryClient } from '@tanstack/react-query'

/** Refetch everything that shows contacts, after one changes. */
export function refreshContacts(qc: QueryClient) {
  void qc.invalidateQueries({ queryKey: ['contacts'] })
  void qc.invalidateQueries({ queryKey: ['contact'] })
  void qc.invalidateQueries({ queryKey: ['contact-lookup'] })
  void qc.invalidateQueries({ queryKey: ['suggest'] })
}
