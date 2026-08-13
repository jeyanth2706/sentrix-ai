'use client';

/**
 * Device estate.
 *
 * The dirty secret of Indian CCTV is that 20–35% of cameras in an unmanaged
 * estate are dead, mis-focused or not recording — and the owner does not know
 * until a footage request comes back empty. This screen exists to make that
 * visible before an incident does.
 */

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useState } from 'react';
import {
  ApiError,
  api,
  formatIST,
  formatIndian,
  type Device,
  type Diagnostic,
} from '@/lib/api';

export default function DevicesPage() {
  const [filter, setFilter] = useState<'all' | 'offline' | 'weak'>('all');
  const [diagnosing, setDiagnosing] = useState<Device | null>(null);

  const params: Record<string, string> =
    filter === 'offline' ? { state: 'offline' }
    : filter === 'weak' ? { weak_credentials: 'true' }
    : {};

  const devices = useQuery({
    queryKey: ['devices', filter],
    queryFn: () => api.devices.list(params),
    refetchInterval: 30_000,
  });

  const adapters = useQuery({ queryKey: ['adapters'], queryFn: api.devices.adapters });

  const rows = devices.data?.data ?? [];
  const offline = rows.filter((d) => d.state === 'offline' || d.state === 'degraded');
  const weak = rows.filter((d) => d.cred_is_weak);

  return (
    <main className="mx-auto max-w-7xl space-y-6 p-6">
      <header className="flex items-baseline justify-between">
        <div>
          <h1 className="text-2xl font-semibold">Devices</h1>
          <p className="text-sm text-fg-muted">
            {adapters.data
              ? `${adapters.data.count} brand adapters installed · ONVIF and RTSP always available as a fallback`
              : 'Loading adapters…'}
          </p>
        </div>
        <a className="btn-primary" href="/devices/discover">Scan Network</a>
      </header>

      <div className="grid gap-4 sm:grid-cols-3">
        <Tile label="Total devices" value={formatIndian(rows.length)} />
        <Tile
          label="Not responding"
          value={formatIndian(offline.length)}
          tone={offline.length ? 'error' : 'ok'}
        />
        <Tile
          label="Default or weak password"
          value={formatIndian(weak.length)}
          tone={weak.length ? 'error' : 'ok'}
          hint={weak.length ? 'A live security risk, and a DPDP finding.' : undefined}
        />
      </div>

      <nav className="flex gap-2">
        {(['all', 'offline', 'weak'] as const).map((f) => (
          <button
            key={f}
            onClick={() => setFilter(f)}
            className={`btn ${filter === f ? 'btn-primary' : 'btn-ghost'}`}
          >
            {f === 'all' ? 'All' : f === 'offline' ? 'Not responding' : 'Weak credentials'}
          </button>
        ))}
      </nav>

      {devices.isLoading ? (
        <div className="card h-64 animate-pulse" />
      ) : rows.length === 0 ? (
        <EmptyState filter={filter} />
      ) : (
        <DeviceTable rows={rows} onDiagnose={setDiagnosing} />
      )}

      {diagnosing && (
        <DiagnosticModal device={diagnosing} onClose={() => setDiagnosing(null)} />
      )}
    </main>
  );
}

function Tile({
  label, value, tone, hint,
}: { label: string; value: string; tone?: 'ok' | 'error'; hint?: string }) {
  const colour =
    tone === 'error' ? 'text-state-error' : tone === 'ok' ? 'text-state-ok' : '';
  return (
    <div className="card p-4">
      <p className="text-xs uppercase tracking-wide text-fg-muted">{label}</p>
      <p className={`mt-1 text-3xl font-semibold tabular-nums ${colour}`}>{value}</p>
      {hint && <p className="mt-1 text-xs text-state-error">{hint}</p>}
    </div>
  );
}

function EmptyState({ filter }: { filter: string }) {
  if (filter === 'offline') {
    return (
      <div className="card p-10 text-center">
        <p className="text-lg text-state-ok">Every device is responding.</p>
        <p className="mt-2 text-sm text-fg-secondary">
          Nothing needs attention right now.
        </p>
      </div>
    );
  }
  if (filter === 'weak') {
    return (
      <div className="card p-10 text-center">
        <p className="text-lg text-state-ok">No default or weak passwords found.</p>
      </div>
    );
  }
  return (
    <div className="card p-10 text-center">
      <h2 className="font-medium">No devices onboarded yet</h2>
      <p className="mx-auto mt-2 max-w-md text-sm text-fg-secondary">
        Scan the network to find the cameras already installed. SentriX works
        with the hardware you own — Hikvision, CP Plus, Dahua, Matrix, Secureye
        and 24 other brands — so nothing needs replacing.
      </p>
      <a className="btn-primary mt-5 inline-flex" href="/devices/discover">
        Scan Network
      </a>
    </div>
  );
}

function DeviceTable({
  rows, onDiagnose,
}: { rows: Device[]; onDiagnose: (d: Device) => void }) {
  return (
    <div className="card overflow-x-auto">
      <table className="w-full text-sm">
        <thead className="text-left text-xs uppercase text-fg-muted">
          <tr className="border-b border-white/5">
            <th className="p-3">Device</th>
            <th className="p-3">Brand</th>
            <th className="p-3">Adapter</th>
            <th className="p-3">Capabilities</th>
            <th className="p-3">State</th>
            <th className="p-3">Last seen</th>
            <th className="p-3" />
          </tr>
        </thead>
        <tbody>
          {rows.map((d) => (
            <tr key={d.id} className="border-b border-white/5 last:border-0">
              <td className="p-3">
                <div className="font-medium">{d.display_name}</div>
                <div className="text-xs text-fg-muted">
                  {d.ip_address ?? 'no IP'} · {d.channel_count} channel
                  {d.channel_count === 1 ? '' : 's'}
                </div>
                {d.cred_is_weak && (
                  <span className="mt-1 inline-block rounded bg-state-error/20 px-1.5 py-0.5 text-[10px] text-state-error">
                    DEFAULT PASSWORD
                  </span>
                )}
              </td>
              <td className="p-3 text-fg-secondary">
                {d.identity.manufacturer ?? '—'}
                {/* Rebadged hardware: show what the customer bought AND what
                    actually drives it. */}
                {d.identity.oem_lineage && (
                  <div className="text-xs text-fg-muted">
                    made by {d.identity.oem_lineage}
                  </div>
                )}
              </td>
              <td className="p-3 font-mono text-xs text-fg-muted">
                {d.adapter?.id ?? '—'}
                {(d.adapter?.quirks?.length ?? 0) > 0 && (
                  <div
                    className="text-[10px] text-state-warn"
                    title={d.adapter!.quirks.join(', ')}
                  >
                    {d.adapter!.quirks.length} quirk
                    {d.adapter!.quirks.length === 1 ? '' : 's'}
                  </div>
                )}
              </td>
              <td className="p-3">
                <CapabilityBar caps={d.capabilities} />
              </td>
              <td className="p-3"><StateBadge state={d.state} /></td>
              <td className="p-3 text-xs text-fg-muted tabular-nums">
                {d.last_seen_at ? formatIST(d.last_seen_at) : 'never'}
              </td>
              <td className="p-3">
                <div className="flex gap-1">
                  <a className="btn-ghost text-xs" href={`/devices/${d.id}`}>
                    Open
                  </a>
                  <button className="btn-ghost text-xs" onClick={() => onDiagnose(d)}>
                    Diagnose
                  </button>
                </div>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

/**
 * Declared vs effective capability.
 *
 * Indian-market devices routinely advertise ONVIF conformance they do not
 * honour, so we show what actually worked when probed — not what the
 * datasheet claims.
 */
function CapabilityBar({
  caps,
}: { caps?: { declared: string[]; effective: string[]; notes: string[] } | null }) {
  if (!caps || caps.declared.length === 0) {
    return <span className="text-xs text-fg-muted">not probed</span>;
  }
  const ratio = caps.effective.length / caps.declared.length;
  const tone =
    ratio >= 0.9 ? 'bg-state-ok' : ratio >= 0.6 ? 'bg-state-warn' : 'bg-state-error';
  return (
    <div title={caps.notes.join('\n') || undefined}>
      <div className="h-1.5 w-24 overflow-hidden rounded-full bg-white/10">
        <div className={`h-full ${tone}`} style={{ width: `${ratio * 100}%` }} />
      </div>
      <div className="mt-1 text-[10px] text-fg-muted tabular-nums">
        {caps.effective.length}/{caps.declared.length} verified
      </div>
    </div>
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

/** Grounded diagnosis with correlated evidence — never generic advice. */
function DiagnosticModal({ device, onClose }: { device: Device; onClose: () => void }) {
  const qc = useQueryClient();
  const diag = useQuery({
    queryKey: ['diagnose', device.id],
    queryFn: () => api.devices.diagnose(device.id),
  });
  const probe = useMutation({
    mutationFn: () => api.devices.probe(device.id),
    onSuccess: () => qc.invalidateQueries({ queryKey: ['devices'] }),
  });

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 p-4"
      onClick={onClose}
    >
      <div
        className="card max-h-[85vh] w-full max-w-2xl overflow-y-auto p-6"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-start justify-between">
          <div>
            <h2 className="text-lg font-medium">{device.display_name}</h2>
            <p className="text-sm text-fg-muted">
              {device.identity.manufacturer} {device.identity.model} ·{' '}
              {device.ip_address}
            </p>
          </div>
          <button className="btn-ghost" onClick={onClose}>Close</button>
        </div>

        {diag.isLoading && <div className="mt-6 h-40 animate-pulse rounded bg-white/5" />}

        {diag.data && <DiagnosticBody d={diag.data} />}

        <div className="mt-6 flex gap-2">
          <button
            className="btn-ghost"
            disabled={probe.isPending}
            onClick={() => probe.mutate()}
          >
            {probe.isPending ? 'Re-probing…' : 'Re-probe capabilities'}
          </button>
          {probe.isError && (
            <span className="self-center text-xs text-state-error">
              {(probe.error as ApiError).problem.detail}
            </span>
          )}
        </div>
      </div>
    </div>
  );
}

function DiagnosticBody({ d }: { d: Diagnostic }) {
  return (
    <div className="ai-marked mt-6 space-y-5 text-sm">
      <p className="text-fg-primary">{d.symptom}</p>
      {d.duration_human && (
        <p className="text-fg-muted">Unreachable for {d.duration_human}.</p>
      )}

      {d.checks.length > 0 && (
        <div>
          <h3 className="text-xs uppercase tracking-wide text-fg-muted">
            What we checked just now
          </h3>
          <ul className="mt-2 space-y-1">
            {d.checks.map((c, i) => (
              <li key={i} className="flex gap-2">
                <span className={c.passed ? 'text-state-ok' : 'text-state-error'}>
                  {c.passed ? '✓' : '✗'}
                </span>
                <span className="text-fg-secondary">
                  <strong className="text-fg-primary">{c.name}</strong>: {c.detail}
                </span>
              </li>
            ))}
          </ul>
        </div>
      )}

      {/* Several cameras failing at once is a switch or power event, not
          several independent faults. Saying so is the whole value. */}
      {d.correlated_devices.length > 0 && (
        <div className="rounded-md border border-state-warn/30 bg-state-warn/10 p-3">
          <p className="text-xs text-state-warn">
            Also affected at the same moment: {d.correlated_devices.join(', ')}
          </p>
        </div>
      )}

      {d.probable_causes.length > 0 && (
        <div>
          <h3 className="text-xs uppercase tracking-wide text-fg-muted">Probable cause</h3>
          <ol className="mt-2 space-y-2">
            {d.probable_causes.map((c, i) => (
              <li key={i}>
                <p className="text-fg-primary">
                  {c.cause}{' '}
                  <span className="text-xs text-fg-muted">
                    (confidence: {c.confidence})
                  </span>
                </p>
                <p className="text-xs text-fg-secondary">{c.evidence}</p>
              </li>
            ))}
          </ol>
        </div>
      )}

      {d.recommended_actions.length > 0 && (
        <div>
          <h3 className="text-xs uppercase tracking-wide text-fg-muted">
            Recommended actions, in order
          </h3>
          <ol className="mt-2 list-decimal space-y-1 pl-5 text-fg-secondary">
            {d.recommended_actions.map((a, i) => <li key={i}>{a}</li>)}
          </ol>
        </div>
      )}
    </div>
  );
}
