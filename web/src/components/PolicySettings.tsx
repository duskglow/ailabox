import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { api, unwrap } from '../api/client'
import type { components } from '../api/schema'

type Policy = components['schemas']['PolicyOut']

/** Administration → Policies: what each person decides, and what's decided for everyone. */
export function PolicySettings() {
  const qc = useQueryClient()
  const policies = useQuery({
    queryKey: ['policies'],
    queryFn: async () => unwrap(await api.GET('/api/v1/admin/policies')),
  })
  const save = useMutation({
    mutationFn: async ({ key, policy }: { key: string; policy: Record<string, unknown> | null }) =>
      unwrap(await api.PUT('/api/v1/admin/policies/{key}', { params: { path: { key } }, body: { policy } })),
    onSuccess: (p) => {
      qc.setQueryData(['policies'], p)
      void qc.invalidateQueries({ queryKey: ['my-settings'] })
    },
  })
  if (policies.isPending) return <p className="muted">Loading…</p>
  if (policies.isError) return <p className="error">{policies.error.message}</p>
  const set = (key: string, policy: Record<string, unknown> | null) => save.mutate({ key, policy })
  const groups = [...new Set(policies.data.map((p) => p.group))]

  return (
    <div className="ai-form">
      <p className="muted small">
        People can do anything here unless you turn it off. For a setting that's also a personal choice, either
        leave it to each person (with a default for those who haven't chosen) or set it for everyone, which they
        then can't change. Administrators are never restricted by permissions.
      </p>
      {groups.map((g) => (
        <section key={g} className="settings-section">
          <h3>{g}</h3>
          {policies.data
            .filter((p) => p.group === g)
            .map((p) => (
              <div key={p.key} className="policy-row">
                <div>
                  <strong className="small">
                    {p.kind === 'permission' && p.key !== 'security.require_2fa' ? `People may ${lower(p.label)}` : p.label}
                  </strong>
                  <p className="muted small">{p.help}</p>
                </div>
                {p.kind === 'preference' ? (
                  <PreferencePolicy p={p} busy={save.isPending} onSet={(policy) => set(p.key, policy)} />
                ) : p.type === 'domains' ? (
                  <DomainPolicy p={p} busy={save.isPending} onSet={(policy) => set(p.key, policy)} />
                ) : (
                  <PermissionPolicy p={p} busy={save.isPending} onSet={(policy) => set(p.key, policy)} />
                )}
              </div>
            ))}
        </section>
      ))}
      {save.error && <p className="error small">{save.error.message}</p>}
    </div>
  )
}

function lower(s: string): string {
  return s.charAt(0).toLowerCase() + s.slice(1)
}

type OnSet = (policy: Record<string, unknown> | null) => void

function PreferencePolicy({ p, busy, onSet }: { p: Policy; busy: boolean; onSet: OnSet }) {
  const policy = p.policy as { mode?: 'user' | 'set'; default?: unknown; value?: unknown } | null
  const mode = policy?.mode ?? 'user'
  const current = mode === 'set' ? policy?.value : (policy?.default ?? p.built_in)
  if (p.type !== 'bool') {
    // Lists (languages): each person chooses, starting from the default; set it in Settings.
    return <span className="muted small">Each person chooses</span>
  }
  return (
    <div className="policy-choice">
      <select
        aria-label={`Who decides: ${p.label}`}
        value={mode}
        disabled={busy}
        onChange={(e) =>
          onSet(e.target.value === 'set' ? { mode: 'set', value: current } : { mode: 'user', default: current })
        }
      >
        <option value="user">Each person chooses, default</option>
        <option value="set">Set for everyone</option>
      </select>
      <select
        aria-label={mode === 'set' ? `Value for everyone: ${p.label}` : `Default: ${p.label}`}
        value={current ? 'on' : 'off'}
        disabled={busy}
        onChange={(e) => {
          const v = e.target.value === 'on'
          onSet(mode === 'set' ? { mode: 'set', value: v } : { mode: 'user', default: v })
        }}
      >
        <option value="on">On</option>
        <option value="off">Off</option>
      </select>
    </div>
  )
}

function PermissionPolicy({ p, busy, onSet }: { p: Policy; busy: boolean; onSet: OnSet }) {
  const policy = p.policy as { allowed?: boolean } | null
  const on = policy?.allowed ?? Boolean(p.built_in)
  // security.require_2fa is a requirement: "allowed" means required.
  const [yes, no] = p.key === 'security.require_2fa' ? ['Required', 'Not required'] : ['Allowed', 'Not allowed']
  return (
    <div className="policy-choice">
      <select
        aria-label={p.label}
        value={on ? 'yes' : 'no'}
        disabled={busy}
        onChange={(e) => onSet({ allowed: e.target.value === 'yes' })}
      >
        <option value="yes">{yes}</option>
        <option value="no">{no}</option>
      </select>
    </div>
  )
}

function DomainPolicy({ p, busy, onSet }: { p: Policy; busy: boolean; onSet: OnSet }) {
  const domains = useQuery({
    queryKey: ['domains'],
    queryFn: async () => unwrap(await api.GET('/api/v1/admin/domains')),
  })
  const policy = p.policy as { domains?: 'all' | string[] } | null
  const chosen = policy?.domains ?? 'all'
  const names = domains.data?.domains.map((d) => d.name) ?? []
  return (
    <div className="policy-choice policy-domains">
      <select
        aria-label={p.label}
        value={chosen === 'all' ? 'all' : 'some'}
        disabled={busy}
        onChange={(e) => onSet({ domains: e.target.value === 'all' ? 'all' : [] })}
      >
        <option value="all">On every domain</option>
        <option value="some">Only on these domains</option>
      </select>
      {chosen !== 'all' && (
        <div className="policy-domain-list">
          {names.length === 0 && <span className="muted small">No domains yet.</span>}
          {names.map((n) => (
            <label key={n} className="check-row small">
              <input
                type="checkbox"
                checked={chosen.includes(n)}
                disabled={busy}
                onChange={(e) =>
                  onSet({ domains: e.target.checked ? [...chosen, n] : chosen.filter((x) => x !== n) })
                }
              />{' '}
              {n}
            </label>
          ))}
        </div>
      )}
    </div>
  )
}
