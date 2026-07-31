'use client';

/**
 * Estate dashboard.
 *
 * Design rule: answer before interface. The screen states the estate's
 * condition in one sentence before showing any control — and it says
 * "nothing unusual happened" just as loudly as it reports a fault, because
 * ambiguous silence is what makes people distrust a security system.
 */

import { useQuery } from '@tanstack/react-query';
import { useState } from 'react';
import {
  api,
  formatIndian,
  formatIST,
  gradeColour,
  type DailyBrief,
  type Device,
  type Site,
} from '@/lib/api';

export default function DashboardPage() {
  const brief = useQuery({ queryKey: ['brief'], queryFn: api.ai.brief, refetchInterval: 60_000 });
  const sites = useQuery({ queryKey: ['sites'], queryFn: api.sites.list });
  const devices = useQuery({ queryKey: ['devices'], queryFn: () => api.devices.list() });
  const posture = useQuery({ queryKey: ['posture'], queryFn: api.compliance.posture });

  return (
    <main className="mx-auto max-w-7xl p-6 space-y-6">
      <Header />
      <BriefBanner brief={brief.data} loading={brief.isLoading} />
      <div className="grid gap-6 lg:grid-cols-3">
        <div className="lg:col-span-2 space-y-6">
          <AttentionList brief={brief.data} />
          <SiteGrid sites={sites.data?.data ?? []} loading={sites.isLoading} />
          <DeviceTable devices={devices.data?.data ?? []} loading={devices.isLoading} />
        </div>
        <div className="space-y-6">
          <AskPanel />
          <CompliancePanel posture={posture.data} />
        </div>
      </div>
    </main>
  );
}

function Header() {
  return (
    <header className="flex items-baseline justify-between">
      <div>
        <h1 className="text-2xl font-semibold tracking-tight">SentriX AI</h1>
        <p className="text-sm text-fg-muted">
          Gridvane AI Solutions · Data resident in India (ap-south-1)
        </p>
      </div>
      <nav className="flex gap-2 text-sm">
        <a className="btn-ghost" href="/devices">Devices</a>
        <a className="btn-ghost" href="/compliance">Compliance</a>
        <a className="btn-ghost" href="/billing">Billing</a>
      </nav>
    </header>
  );
}

/** The one sentence. Largest element on the page. */
function BriefBanner({ brief, loading }: { brief?: DailyBrief; loading: boolean }) {
  if (loading) {
    return <div className="card h-28 animate-pulse" />;
  }
  if (!brief) return null;

  const bad = brief.devices_offline > 0 || brief.critical_events > 0;
  const warn = brief.predictions_open > 0;
  const tone = bad ? 'text-state-error' : warn ? 'text-state-warn' : 'text-state-ok';
  const icon = bad ? '⚠' : warn ? '◔' : '✓';

  return (
    <section className="card p-6">
      <p className={`text-3xl font-semibold ${tone}`}>
        <span aria-hidden className="mr-3">{icon}</span>
        {brief.headline}
      </p>
      <dl className="mt-4 flex flex-wrap gap-x-8 gap-y-2 text-sm text-fg-secondary">
        <Stat label="Sites" value={formatIndian(brief.site_count)} />
        <Stat label="Events (12h)" value={formatIndian(brief.overnight_events)} />
        <Stat label="Critical" value={formatIndian(brief.critical_events)} />
        <Stat label="Offline" value={formatIndian(brief.devices_offline)} />
        <Stat label="Predicted faults" value={formatIndian(brief.predictions_open)} />
      </dl>
      {brief.reassurance && (
        <p className="ai-marked mt-4 text-sm text-fg-secondary">{brief.reassurance}</p>
      )}
    </section>
  );
}

function Stat({ label, value }: { label: string; value: string }) {
  return (
    <div>
      <dt className="text-xs uppercase tracking-wide text-fg-muted">{label}</dt>
      <dd className="text-lg font-medium text-fg-primary tabular-nums">{value}</dd>
    </div>
  );
}

/** Ranked by materiality, not recency — and the diagnosis is already done. */
function AttentionList({ brief }: { brief?: DailyBrief }) {
  const items = brief?.attention_items ?? [];
  if (!items.length) return null;

  return (
    <section className="space-y-3">
      <h2 className="text-sm font-semibold uppercase tracking-wide text-fg-muted">
        Needs attention
      </h2>
      {items.map((item, i) => (
        <article
          key={i}
          className={`card p-4 border-l-4 ${
            item.severity === 'high' ? 'border-l-state-error' : 'border-l-state-warn'
          }`}
        >
          <div className="flex items-start justify-between gap-4">
            <div>
              <h3 className="font-medium">{item.title}</h3>
              <p className="mt-1 text-sm text-fg-secondary">{item.detail}</p>
            </div>
            {item.device_id && (
              <a className="btn-ghost shrink-0" href={`/devices/${item.device_id}`}>
                Diagnose
              </a>
            )}
          </div>
        </article>
      ))}
    </section>
  );
}

function SiteGrid({ sites, loading }: { sites: Site[]; loading: boolean }) {
  if (loading) return <div className="card h-40 animate-pulse" />;
  if (!sites.length) {
    return (
      <section className="card p-8 text-center">
        <h2 className="font-medium">No sites yet</h2>
        <p className="mt-2 text-sm text-fg-secondary">
          Add a site, then run discovery to find the cameras already on your network.
          You do not need to replace any hardware.
        </p>
        <a className="btn-primary mt-4 inline-flex" href="/sites/new">Add a site</a>
      </section>
    );
  }

  return (
    <section className="space-y-3">
      <h2 className="text-sm font-semibold uppercase tracking-wide text-fg-muted">Sites</h2>
      <div className="grid gap-3 sm:grid-cols-2">
        {sites.map((s) => (
          <a key={s.id} href={`/sites/${s.id}`} className="card p-4 hover:bg-bg-overlay transition-colors">
            <div className="flex items-start justify-between">
              <h3 className="font-medium">{s.name}</h3>
              {s.health && (
                <span className={`text-lg font-semibold tabular-nums ${gradeColour(s.health.grade)}`}>
                  {s.health.score}
                </span>
              )}
            </div>
            <p className="mt-2 text-sm text-fg-secondary tabular-nums">
              {formatIndian(s.counts.channels_connected)} cameras ·{' '}
              <span className="text-state-ai">{formatIndian(s.counts.channels_ai)} with AI</span>
            </p>
            {s.health?.weakest_component && (
              <p className="mt-1 text-xs text-fg-muted">
                Weakest: {s.health.weakest_component}
              </p>
            )}
          </a>
        ))}
      </div>
    </section>
  );
}

function DeviceTable({ devices, loading }: { devices: Device[]; loading: boolean }) {
  if (loading || !devices.length) return null;

  return (
    <section className="space-y-3">
      <h2 className="text-sm font-semibold uppercase tracking-wide text-fg-muted">
        Devices ({formatIndian(devices.length)})
      </h2>
      <div className="card overflow-x-auto">
        <table className="w-full text-sm">
          <thead className="text-left text-xs uppercase text-fg-muted">
            <tr className="border-b border-white/5">
              <th className="p-3">Name</th>
              <th className="p-3">Brand</th>
              <th className="p-3">Adapter</th>
              <th className="p-3">State</th>
              <th className="p-3">Last seen</th>
              <th className="p-3">ER</th>
            </tr>
          </thead>
          <tbody>
            {devices.map((d) => (
              <tr key={d.id} className="border-b border-white/5 last:border-0">
                <td className="p-3">
                  <a href={`/devices/${d.id}`} className="hover:text-brand">
                    {d.display_name}
                  </a>
                  {d.cred_is_weak && (
                    <span className="ml-2 rounded bg-state-error/20 px-1.5 py-0.5 text-[10px] text-state-error">
                      WEAK PASSWORD
                    </span>
                  )}
                </td>
                <td className="p-3 text-fg-secondary">
                  {d.identity.manufacturer ?? '—'}
                  {d.identity.oem_lineage && (
                    <span className="ml-1 text-xs text-fg-muted">
                      (made by {d.identity.oem_lineage})
                    </span>
                  )}
                </td>
                <td className="p-3 font-mono text-xs text-fg-muted">{d.adapter?.id ?? '—'}</td>
                <td className="p-3">
                  <StateBadge state={d.state} />
                </td>
                <td className="p-3 text-fg-muted tabular-nums">
                  {d.last_seen_at ? formatIST(d.last_seen_at) : 'never'}
                </td>
                <td className="p-3">
                  <ERBadge status={d.compliance?.status} />
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}

function StateBadge({ state }: { state: string }) {
  const map: Record<string, string> = {
    active: 'bg-state-ok/20 text-state-ok',
    degraded: 'bg-state-warn/20 text-state-warn',
    offline: 'bg-state-error/20 text-state-error',
  };
  return (
    <span className={`rounded px-2 py-0.5 text-xs ${map[state] ?? 'bg-white/10 text-fg-muted'}`}>
      {state}
    </span>
  );
}

/**
 * ER status is advisory only. The April 2026 STQC mandate governs the sale of
 * new cameras, not the operation of units already installed — so this informs
 * procurement planning rather than raising an alarm.
 */
function ERBadge({ status }: { status?: string }) {
  if (status === 'compliant') return <span className="text-xs text-state-ok">ER ✓</span>;
  if (status === 'non_compliant')
    return (
      <span
        className="text-xs text-fg-muted"
        title="Not on the STQC certified list. Existing installations are unaffected; relevant at your next refresh."
      >
        advisory
      </span>
    );
  return <span className="text-xs text-fg-muted">—</span>;
}

/**
 * Search and Copilot share one input. Users do not know or care whether
 * "show me the delivery guy" is a search and "why is camera 7 down" is a
 * diagnostic — the router decides.
 */
function AskPanel() {
  const [q, setQ] = useState('');
  const [answer, setAnswer] = useState<string | null>(null);
  const [caveats, setCaveats] = useState<string[]>([]);
  const [busy, setBusy] = useState(false);

  async function ask(e: React.FormEvent) {
    e.preventDefault();
    if (!q.trim()) return;
    setBusy(true);
    setAnswer(null);
    setCaveats([]);
    try {
      const diagnostic = /offline|down|not working|why is|health/i.test(q);
      if (diagnostic) {
        const r = await api.ai.copilot(q);
        setAnswer(r.message);
      } else {
        const r = await api.ai.search(q);
        setAnswer(
          `${r.interpretation.text_en}\n\n${r.total} match(es) in ${r.took_ms} ms.`,
        );
        setCaveats(r.caveats);
      }
    } catch (err) {
      setAnswer(err instanceof Error ? err.message : 'Something went wrong.');
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="card p-4">
      <h2 className="text-sm font-semibold uppercase tracking-wide text-fg-muted">Ask</h2>
      <form onSubmit={ask} className="mt-3 space-y-3">
        <textarea
          value={q}
          onChange={(e) => setQ(e.target.value)}
          rows={2}
          placeholder="இன்று வந்தவர்களை காட்டு · why is the rear gate camera offline? · show helmet violations"
          className="w-full rounded-md bg-bg-overlay p-3 text-sm outline-none
                     placeholder:text-fg-muted focus:ring-1 focus:ring-brand"
        />
        <button type="submit" disabled={busy} className="btn-primary w-full">
          {busy ? 'Thinking…' : 'Ask'}
        </button>
      </form>

      {answer && (
        <div className="ai-marked mt-4 whitespace-pre-wrap text-sm text-fg-secondary">
          {answer}
        </div>
      )}

      {/* The caveat box is the most important element here. A system that
          silently returns incomplete results loses trust the first time a
          customer notices the gap. */}
      {caveats.map((c, i) => (
        <p
          key={i}
          className="mt-3 rounded-md border border-state-warn/30 bg-state-warn/10 p-3 text-xs text-state-warn"
        >
          ℹ {c}
        </p>
      ))}
    </section>
  );
}

function CompliancePanel({ posture }: { posture?: import('@/lib/api').CompliancePosture }) {
  if (!posture) return null;
  return (
    <section className="card p-4">
      <div className="flex items-baseline justify-between">
        <h2 className="text-sm font-semibold uppercase tracking-wide text-fg-muted">
          DPDP readiness
        </h2>
        <span className={`text-2xl font-semibold tabular-nums ${gradeColour(posture.grade)}`}>
          {posture.score}
        </span>
      </div>
      <p className="mt-1 text-xs text-fg-muted tabular-nums">
        {formatIndian(posture.days_to_deadline)} days to {posture.dpdp_deadline}
      </p>

      {posture.gaps.length > 0 && (
        <ul className="mt-3 space-y-2 text-sm text-fg-secondary">
          {posture.gaps.slice(0, 4).map((g, i) => (
            <li key={i} className="flex gap-2">
              <span className="text-state-warn">•</span>
              <span>{g}</span>
            </li>
          ))}
        </ul>
      )}

      <a className="btn-ghost mt-4 w-full" href="/compliance">
        Fix these
      </a>
    </section>
  );
}
