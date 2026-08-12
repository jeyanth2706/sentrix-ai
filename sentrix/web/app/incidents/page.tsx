'use client';

/**
 * Incident list.
 *
 * Everything here comes from /api/v1/incidents. There is no seeded or
 * placeholder incident anywhere in this file: an empty estate shows an empty
 * state that says so, because a demo row on a security console is
 * indistinguishable from a real break-in at a glance.
 */

import { useQuery } from '@tanstack/react-query';
import { useMemo, useState } from 'react';
import {
  api,
  formatIST,
  severityBadge,
  stateLabel,
  timeAgo,
  type Incident,
  type Site,
} from '@/lib/api';

const SEVERITIES = ['critical', 'high', 'medium', 'low', 'info'];
const STATES = ['new', 'acknowledged', 'investigating', 'resolved', 'false_positive', 'closed'];
const WINDOWS: { label: string; hours: number | null }[] = [
  { label: 'Last 24 hours', hours: 24 },
  { label: 'Last 7 days', hours: 24 * 7 },
  { label: 'Last 30 days', hours: 24 * 30 },
  { label: 'All time', hours: null },
];

export default function IncidentsPage() {
  const [severity, setSeverity] = useState('');
  const [state, setState] = useState('');
  const [siteId, setSiteId] = useState('');
  const [windowIdx, setWindowIdx] = useState(1);

  const sites = useQuery({ queryKey: ['sites'], queryFn: api.sites.list });

  const params = useMemo(() => {
    const p: Record<string, string> = { limit: '50' };
    if (severity) p.severity = severity;
    if (state) p.state = state;
    if (siteId) p.site_id = siteId;
    const hours = WINDOWS[windowIdx].hours;
    if (hours) p.since = new Date(Date.now() - hours * 3600_000).toISOString();
    return p;
  }, [severity, state, siteId, windowIdx]);

  const incidents = useQuery({
    queryKey: ['incidents', params],
    queryFn: () => api.incidents.list(params),
    refetchInterval: 30_000,
  });

  const rows = incidents.data?.data ?? [];
  const open = rows.filter((i) => ['new', 'acknowledged', 'investigating'].includes(i.state));

  return (
    <main className="mx-auto max-w-7xl space-y-6 p-6">
      <header className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight">Incidents</h1>
          <p className="mt-1 text-sm text-fg-secondary">
            {incidents.isLoading
              ? 'Loading…'
              : open.length === 0
                ? 'Nothing open right now.'
                : `${open.length} open, ${rows.length} in this window.`}
          </p>
        </div>
        {incidents.isFetching && !incidents.isLoading && (
          <span className="text-xs text-fg-muted">Refreshing…</span>
        )}
      </header>

      <section className="flex flex-wrap gap-3 rounded-lg border border-white/5 bg-bg-raised p-4">
        <Select label="Severity" value={severity} onChange={setSeverity} options={SEVERITIES} />
        <Select
          label="Status"
          value={state}
          onChange={setState}
          options={STATES}
          render={stateLabel}
        />
        <Select
          label="Site"
          value={siteId}
          onChange={setSiteId}
          options={(sites.data?.data ?? []).map((s: Site) => s.id)}
          render={(id) => sites.data?.data.find((s: Site) => s.id === id)?.name ?? id}
        />
        <label className="flex flex-col gap-1 text-xs text-fg-muted">
          Period
          <select
            value={windowIdx}
            onChange={(e) => setWindowIdx(Number(e.target.value))}
            className="rounded-md border border-white/10 bg-bg-overlay px-3 py-2 text-sm text-fg-primary"
          >
            {WINDOWS.map((w, i) => (
              <option key={w.label} value={i}>
                {w.label}
              </option>
            ))}
          </select>
        </label>
        {(severity || state || siteId) && (
          <button
            onClick={() => {
              setSeverity('');
              setState('');
              setSiteId('');
            }}
            className="self-end rounded-md px-3 py-2 text-sm text-fg-secondary hover:bg-white/5"
          >
            Clear filters
          </button>
        )}
      </section>

      {incidents.isError && (
        <p className="rounded-lg border border-state-error/30 bg-state-error/10 p-4 text-sm text-state-error">
          Could not load incidents. {(incidents.error as Error)?.message}
        </p>
      )}

      {!incidents.isLoading && rows.length === 0 && !incidents.isError && (
        <div className="rounded-lg border border-white/5 bg-bg-raised p-10 text-center">
          <p className="text-fg-secondary">No incidents in this period.</p>
          <p className="mt-1 text-sm text-fg-muted">
            That is a real result from your estate, not an empty demo.
          </p>
        </div>
      )}

      {rows.length > 0 && (
        <div className="overflow-hidden rounded-lg border border-white/5">
          <table className="w-full text-sm">
            <thead className="bg-bg-overlay text-left text-xs uppercase tracking-wide text-fg-muted">
              <tr>
                <th className="px-4 py-3">Reference</th>
                <th className="px-4 py-3">Incident</th>
                <th className="px-4 py-3">Severity</th>
                <th className="px-4 py-3">Status</th>
                <th className="px-4 py-3 text-right">Events</th>
                <th className="px-4 py-3">Last activity</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((inc: Incident) => (
                <tr
                  key={inc.id}
                  onClick={() => {
                    window.location.href = `/incidents/${inc.id}`;
                  }}
                  className="cursor-pointer border-t border-white/5 bg-bg-raised transition-colors hover:bg-white/5"
                >
                  <td className="px-4 py-3 font-mono text-xs text-fg-muted">{inc.reference}</td>
                  <td className="px-4 py-3">
                    <div className="font-medium text-fg-primary">{inc.title}</div>
                    {inc.summary && (
                      <div className="mt-0.5 line-clamp-1 text-xs text-fg-muted">{inc.summary}</div>
                    )}
                  </td>
                  <td className="px-4 py-3">
                    <span
                      className={`rounded-full border px-2 py-0.5 text-xs capitalize ${severityBadge(inc.severity)}`}
                    >
                      {inc.severity}
                    </span>
                  </td>
                  <td className="px-4 py-3 text-fg-secondary">{stateLabel(inc.state)}</td>
                  <td className="px-4 py-3 text-right tabular-nums text-fg-secondary">
                    {inc.event_count}
                  </td>
                  <td className="px-4 py-3 text-fg-muted" title={formatIST(inc.last_event_at)}>
                    {timeAgo(inc.last_event_at)}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {incidents.data?.has_more && (
        <p className="text-center text-xs text-fg-muted">
          Showing the 50 most recent. Narrow the filters to see older incidents.
        </p>
      )}
    </main>
  );
}

function Select({
  label,
  value,
  onChange,
  options,
  render,
}: {
  label: string;
  value: string;
  onChange: (v: string) => void;
  options: string[];
  render?: (v: string) => string;
}) {
  return (
    <label className="flex flex-col gap-1 text-xs text-fg-muted">
      {label}
      <select
        value={value}
        onChange={(e) => onChange(e.target.value)}
        className="rounded-md border border-white/10 bg-bg-overlay px-3 py-2 text-sm capitalize text-fg-primary"
      >
        <option value="">All</option>
        {options.map((o) => (
          <option key={o} value={o}>
            {render ? render(o) : o}
          </option>
        ))}
      </select>
    </label>
  );
}
