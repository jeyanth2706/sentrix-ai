'use client';

import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import { api, formatIndian, gradeColour } from '@/lib/api';

/**
 * DPDP readiness. Full substantive compliance is due 13 May 2027 with
 * penalties to Rs 250 crore. Most Indian businesses running CCTV do not yet
 * know they are Data Fiduciaries — this screen turns that legal obligation
 * into a visible, fixable checklist.
 */
export default function CompliancePage() {
  const qc = useQueryClient();
  const posture = useQuery({ queryKey: ['posture'], queryFn: api.compliance.posture });
  const sites = useQuery({ queryKey: ['sites'], queryFn: api.sites.list });

  const verify = useMutation({ mutationFn: api.compliance.verifyAudit });
  const signage = useMutation({
    mutationFn: (siteId: string) => api.compliance.signage(siteId, ['ta', 'hi', 'en']),
    onSuccess: () => qc.invalidateQueries({ queryKey: ['posture'] }),
  });

  const p = posture.data;

  return (
    <main className="mx-auto max-w-5xl space-y-6 p-6">
      <header>
        <h1 className="text-2xl font-semibold">DPDP Compliance</h1>
        <p className="text-sm text-fg-muted">
          Digital Personal Data Protection Act, 2023 · full compliance due 13 May 2027
        </p>
      </header>

      {p && (
        <>
          <section className="card p-6">
            <div className="flex items-baseline justify-between">
              <div>
                <p className="text-sm text-fg-muted">Readiness score</p>
                <p className={`text-5xl font-semibold tabular-nums ${gradeColour(p.grade)}`}>
                  {p.score}<span className="text-2xl text-fg-muted">/100</span>
                </p>
              </div>
              <div className="text-right text-sm">
                <p className="text-fg-muted">Days remaining</p>
                <p className="text-2xl font-medium tabular-nums">
                  {formatIndian(p.days_to_deadline)}
                </p>
              </div>
            </div>

            <dl className="mt-6 grid grid-cols-2 gap-4 text-sm sm:grid-cols-4">
              <Item label="Notices published" value={`${p.sites_with_notice}/${p.sites_total}`} />
              <Item label="Weak credentials" value={String(p.weak_credential_devices)} bad={p.weak_credential_devices > 0} />
              <Item label="Admins without MFA" value={String(p.admin_users_without_mfa)} bad={p.admin_users_without_mfa > 0} />
              <Item label="Overdue requests" value={String(p.overdue_data_requests)} bad={p.overdue_data_requests > 0} />
            </dl>

            <div className="mt-6 flex flex-wrap gap-4 text-xs text-fg-muted">
              <span>Region: <strong className="text-fg-secondary">{p.data_region}</strong></span>
              <span>Cross-border: <strong className="text-fg-secondary">{p.cross_border_enabled ? 'enabled' : 'off'}</strong></span>
              <span>Model-training consent: <strong className="text-fg-secondary">{p.training_optin ? 'granted' : 'not granted'}</strong></span>
            </div>
          </section>

          {p.gaps.length > 0 && (
            <section className="card p-6">
              <h2 className="font-medium">Gaps to close</h2>
              <ul className="mt-3 space-y-3">
                {p.gaps.map((g, i) => (
                  <li key={i} className="flex gap-3 text-sm">
                    <span className="text-state-warn">▲</span>
                    <div>
                      <p>{g}</p>
                      {p.next_actions[i] && (
                        <p className="mt-1 text-xs text-fg-muted">{p.next_actions[i]}</p>
                      )}
                    </div>
                  </li>
                ))}
              </ul>
            </section>
          )}
        </>
      )}

      <section className="card p-6">
        <h2 className="font-medium">CCTV notice signage</h2>
        <p className="mt-1 text-sm text-fg-secondary">
          Printable notice in English plus the site&apos;s regional languages, pre-filled
          with your organisation name, purpose, retention period and grievance contact.
        </p>
        <div className="mt-4 space-y-2">
          {(sites.data?.data ?? []).map((s) => (
            <div key={s.id} className="flex items-center justify-between rounded-md bg-bg-overlay p-3">
              <span className="text-sm">{s.name}</span>
              <button
                className="btn-ghost"
                disabled={signage.isPending}
                onClick={() => signage.mutate(s.id)}
              >
                Generate
              </button>
            </div>
          ))}
        </div>
      </section>

      <section className="card p-6">
        <h2 className="font-medium">Audit trail integrity</h2>
        <p className="mt-1 text-sm text-fg-secondary">
          Every access, export and configuration change is hash-chained. Tampering
          with a historical entry breaks the chain and is detected here — which is
          what makes the log evidentiary rather than merely informative.
        </p>
        <button className="btn-ghost mt-4" disabled={verify.isPending} onClick={() => verify.mutate()}>
          {verify.isPending ? 'Verifying…' : 'Verify chain'}
        </button>
        {verify.data && (
          <p className={`mt-3 text-sm ${verify.data.verified ? 'text-state-ok' : 'text-state-crit'}`}>
            {verify.data.message}
          </p>
        )}
      </section>
    </main>
  );
}

function Item({ label, value, bad }: { label: string; value: string; bad?: boolean }) {
  return (
    <div>
      <dt className="text-xs uppercase tracking-wide text-fg-muted">{label}</dt>
      <dd className={`text-xl font-medium tabular-nums ${bad ? 'text-state-error' : ''}`}>{value}</dd>
    </div>
  );
}
