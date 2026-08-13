'use client';

/**
 * Device detail.
 *
 * Everything shown here is either a stored fact or an explicit "not known".
 * The health block in particular refuses to fill gaps: a metric the hardware
 * never reported reads "Not reported", because rendering it as zero would
 * turn missing data into a clean bill of health.
 */

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useParams, useRouter } from 'next/navigation';
import { useState } from 'react';
import { CapabilityGrid, humaniseQuirk } from '@/components/installer/CapabilityGrid';
import { ErrorNotice } from '@/components/installer/ErrorNotice';
import {
  api,
  formatIST,
  timeAgo,
  type Channel,
  type ConnectivityTest,
  type DeviceHealth,
} from '@/lib/api';
import { healthTone, onlineLabel } from '@/lib/installer';

export default function DeviceDetailPage() {
  const { id } = useParams<{ id: string }>();
  const router = useRouter();
  const qc = useQueryClient();
  const [testResult, setTestResult] = useState<ConnectivityTest | null>(null);
  const [actionError, setActionError] = useState<unknown>(null);
  const [confirmRemove, setConfirmRemove] = useState(false);

  const device = useQuery({ queryKey: ['device', id], queryFn: () => api.devices.get(id) });
  const health = useQuery({
    queryKey: ['device', id, 'health'],
    queryFn: () => api.devices.health(id),
    refetchInterval: 60_000,
  });
  const caps = useQuery({
    queryKey: ['device', id, 'capabilities'],
    queryFn: () => api.devices.capabilities(id),
  });
  const channels = useQuery({
    queryKey: ['device', id, 'channels'],
    queryFn: () => api.devices.channels({ device_id: id }),
  });

  const test = useMutation({
    mutationFn: () => api.devices.testConnectivity(id),
    onSuccess: (r) => {
      setTestResult(r);
      setActionError(null);
      qc.invalidateQueries({ queryKey: ['device', id] });
    },
    onError: (e) => {
      setTestResult(null);
      setActionError(e);
    },
  });

  const refresh = useMutation({
    mutationFn: () => api.devices.probe(id),
    onSuccess: () => {
      setActionError(null);
      qc.invalidateQueries({ queryKey: ['device', id] });
    },
    onError: (e) => setActionError(e),
  });

  const remove = useMutation({
    mutationFn: () => api.devices.remove(id),
    onSuccess: () => router.push('/devices'),
    onError: (e) => setActionError(e),
  });

  if (device.isLoading) {
    return <main className="mx-auto max-w-5xl p-6"><div className="card h-64 animate-pulse" /></main>;
  }
  if (device.isError) {
    return (
      <main className="mx-auto max-w-5xl p-6">
        <ErrorNotice error={device.error} onRetry={() => device.refetch()} />
      </main>
    );
  }

  const d = device.data!;
  const rows = channels.data?.data ?? [];
  const online = onlineLabel(health.data?.online ?? null);

  return (
    <main className="mx-auto max-w-5xl space-y-6 p-6">
      <header className="flex flex-wrap items-start justify-between gap-4">
        <div className="min-w-0">
          <a className="text-xs text-fg-muted hover:text-fg-secondary" href="/devices">
            ← All cameras
          </a>
          <h1 className="mt-1 truncate text-2xl font-semibold">{d.display_name}</h1>
          <p className="mt-1 text-sm text-fg-secondary">
            {d.identity.manufacturer ?? 'Unknown brand'}
            {d.identity.model && ` ${d.identity.model}`}
            {d.identity.oem_lineage && (
              <span className="text-fg-muted"> · built by {d.identity.oem_lineage}</span>
            )}
          </p>
        </div>
        <div className="text-right">
          <p className={`text-sm font-medium ${online.tone}`}>{online.text}</p>
          <p className="text-xs text-fg-muted">
            {d.last_seen_at ? `Last seen ${timeAgo(d.last_seen_at)}` : 'Never seen'}
          </p>
        </div>
      </header>

      {/* ------------------------------------------------------- actions */}
      <section className="flex flex-wrap gap-2">
        <button className="btn-primary" disabled={test.isPending} onClick={() => test.mutate()}>
          {test.isPending ? 'Testing…' : 'Test Connection'}
        </button>
        <button className="btn-ghost" disabled={refresh.isPending} onClick={() => refresh.mutate()}>
          {refresh.isPending ? 'Checking…' : 'Refresh Capabilities'}
        </button>
        <a className="btn-ghost" href="/devices/discover">Scan Network</a>
        <a className="btn-ghost" href={`/devices/${id}/edit`}>Edit</a>
        <button
          className="btn-ghost text-state-error"
          onClick={() => setConfirmRemove(true)}
          disabled={remove.isPending}
        >
          Remove Camera
        </button>
      </section>

      {actionError ? <ErrorNotice error={actionError} /> : null}
      {testResult && <ConnectivityResult result={testResult} />}

      {/* --------------------------------------------------------- health */}
      <section className="card space-y-4 p-5">
        <h2 className="text-sm font-medium">Health</h2>
        {health.isLoading ? (
          <div className="h-24 animate-pulse rounded bg-white/5" />
        ) : health.isError ? (
          <ErrorNotice error={health.error} onRetry={() => health.refetch()} />
        ) : (
          <HealthPanel health={health.data!} />
        )}
      </section>

      {/* ----------------------------------------------------- device info */}
      <section className="card p-5">
        <h2 className="text-sm font-medium">Details</h2>
        <dl className="mt-4 grid gap-4 text-sm sm:grid-cols-3">
          <Detail label="Address" value={d.ip_address ?? 'Not recorded'} mono />
          <Detail label="Type" value={d.kind === 'nvr' ? 'Recorder (NVR)' : 'IP camera'} />
          <Detail label="Status" value={d.state} />
          <Detail label="Serial" value={d.identity.serial ?? 'Not reported'} mono />
          <Detail label="MAC" value={d.identity.mac ?? 'Not reported'} mono />
          <Detail label="Firmware" value={d.identity.firmware ?? 'Not reported'} />
          <Detail label="Site" value={d.site_id} mono />
          <Detail label="Driver" value={d.adapter?.id ?? 'Not assigned'} mono />
          <Detail label="Connects via" value={d.adapter?.transport ?? 'Not recorded'} />
          <Detail
            label="Last checked"
            value={d.last_seen_at ? formatIST(d.last_seen_at) : 'Never'}
          />
          <Detail label="Added" value={formatIST(d.created_at)} />
          <Detail label="Location note" value={d.location_note ?? '—'} />
        </dl>

        {d.cred_is_weak && (
          <p className="mt-4 rounded-md border border-state-error/30 bg-state-error/10 p-3 text-sm text-state-error">
            This camera is using a widely known default password. Change it on the camera,
            then update it here.
          </p>
        )}

        {(d.adapter?.quirks?.length ?? 0) > 0 && (
          <div className="mt-4">
            <p className="text-xs uppercase tracking-wide text-fg-muted">
              Known behaviour of this model
            </p>
            <ul className="mt-1 space-y-0.5 text-xs text-fg-secondary">
              {d.adapter!.quirks.map((q) => <li key={q}>{humaniseQuirk(q)}</li>)}
            </ul>
          </div>
        )}
      </section>

      {/* --------------------------------------------------- capabilities */}
      <section className="card space-y-4 p-5">
        <h2 className="text-sm font-medium">What this camera can do</h2>
        {caps.isLoading ? (
          <div className="h-32 animate-pulse rounded bg-white/5" />
        ) : caps.isError ? (
          <ErrorNotice error={caps.error} onRetry={() => caps.refetch()} />
        ) : (
          <CapabilityGrid matrix={caps.data} />
        )}
      </section>

      {/* -------------------------------------------------------- channels */}
      <section className="card p-5">
        <h2 className="text-sm font-medium">
          Channels <span className="text-fg-muted">{rows.length}</span>
        </h2>
        {channels.isLoading ? (
          <div className="mt-4 h-24 animate-pulse rounded bg-white/5" />
        ) : rows.length === 0 ? (
          <p className="mt-3 text-sm text-fg-secondary">No channels are configured.</p>
        ) : (
          <ul className="mt-4 divide-y divide-white/5">
            {rows.map((c) => <ChannelRow key={c.id} channel={c} />)}
          </ul>
        )}
      </section>

      {confirmRemove && (
        <ConfirmRemove
          name={d.display_name}
          pending={remove.isPending}
          onCancel={() => setConfirmRemove(false)}
          onConfirm={() => remove.mutate()}
        />
      )}
    </main>
  );
}

// ---------------------------------------------------------------- health
/**
 * Render a measured value. Booleans become words rather than "true"/"false",
 * and an absent value falls back to a dash — never to a zero, which would
 * read as a healthy measurement that was never taken.
 */
function formatMetric(value: unknown, unit?: string | null): string {
  if (value === null || value === undefined) return '—';
  if (typeof value === 'boolean') return value ? 'Yes' : 'No';
  return `${String(value)}${unit ?? ''}`;
}

function HealthPanel({ health }: { health: DeviceHealth }) {
  const entries = Object.entries(health.metrics);
  return (
    <div className="space-y-4">
      <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
        {entries.map(([key, m]) => (
          <div key={key} className="rounded-md border border-white/5 bg-white/[0.02] p-3">
            <p className="text-xs text-fg-muted">{m.label}</p>
            <p className={`mt-0.5 text-sm font-medium ${healthTone(m.state)}`}>
              {/* "Not reported" is the honest rendering of a metric the
                  hardware never sent. It is not a zero and not a fault. */}
              {m.state === 'unknown' ? 'Not reported' : formatMetric(m.value, m.unit)}
            </p>
            {m.detail && <p className="mt-1 text-xs text-fg-muted">{m.detail}</p>}
          </div>
        ))}
      </div>

      <p className="text-xs text-fg-muted">
        Based on {health.source === 'telemetry' ? 'reports from the site box' : 'the device record'}
        , checked {timeAgo(health.checked_at)}. Metrics marked &ldquo;Not reported&rdquo; are
        not measured by this device.
      </p>

      {health.notes.length > 0 && (
        <ul className="list-disc space-y-0.5 pl-5 text-sm text-state-warn">
          {health.notes.map((n, i) => <li key={i}>{n}</li>)}
        </ul>
      )}
    </div>
  );
}

function ConnectivityResult({ result }: { result: ConnectivityTest }) {
  const good = result.reachable && result.channels_ok > 0;
  return (
    <div
      className={`rounded-md border p-4 ${
        good
          ? 'border-state-ok/30 bg-state-ok/10'
          : 'border-state-warn/30 bg-state-warn/10'
      }`}
    >
      <p className={`text-sm font-medium ${good ? 'text-state-ok' : 'text-state-warn'}`}>
        {good ? 'Connected ✓' : 'Connection problem'}
      </p>
      <p className="mt-1 text-sm text-fg-secondary">{result.message}</p>
      {result.details.length > 0 && (
        <ul className="mt-2 space-y-0.5 text-xs">
          {result.details.map((c, i) => (
            <li
              key={i}
              className={c.stream_available ? 'text-state-ok' : 'text-state-error'}
            >
              {c.stream_available ? '✓' : '✗'} {c.name || `Channel ${(c.channel_index ?? i) + 1}`}
              {!c.stream_available && ' — no video'}
            </li>
          ))}
        </ul>
      )}
      <p className="mt-2 text-xs text-fg-muted">Checked {formatIST(result.checked_at)}</p>
    </div>
  );
}

function ChannelRow({ channel }: { channel: Channel }) {
  const hasStream = Boolean(channel.main_stream || channel.sub_stream);
  return (
    <li className="flex items-center justify-between gap-3 py-3">
      <div className="min-w-0">
        <p className="truncate text-sm">{channel.display_name}</p>
        <p className="text-xs text-fg-muted">
          Channel {channel.channel_index + 1}
          {channel.zone_label && ` · ${channel.zone_label}`}
          {channel.is_ptz && ' · PTZ'}
          {channel.has_audio && ' · audio'}
        </p>
      </div>
      <div className="flex shrink-0 items-center gap-2 text-xs">
        {channel.ai_enabled && (
          <span className="rounded border border-state-ai/30 bg-state-ai/15 px-1.5 py-0.5 text-state-ai">
            AI on
          </span>
        )}
        <span className={hasStream ? 'text-state-ok' : 'text-state-warn'}>
          {hasStream ? 'Stream set' : 'No stream'}
        </span>
      </div>
    </li>
  );
}

function ConfirmRemove({
  name,
  pending,
  onCancel,
  onConfirm,
}: {
  name: string;
  pending: boolean;
  onCancel: () => void;
  onConfirm: () => void;
}) {
  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 p-4"
      onClick={onCancel}
    >
      <div className="card w-full max-w-md p-6" onClick={(e) => e.stopPropagation()}>
        <h2 className="text-lg font-medium">Remove {name}?</h2>
        <p className="mt-2 text-sm text-fg-secondary">
          The camera and its channels stop being monitored and stop being billed.
          Recorded footage already stored is kept under your retention policy.
        </p>
        <div className="mt-5 flex justify-end gap-2">
          <button className="btn-ghost" onClick={onCancel} disabled={pending}>
            Cancel
          </button>
          <button
            className="btn bg-state-error text-white hover:bg-state-crit"
            onClick={onConfirm}
            disabled={pending}
          >
            {pending ? 'Removing…' : 'Remove'}
          </button>
        </div>
      </div>
    </div>
  );
}

function Detail({
  label,
  value,
  mono = false,
}: {
  label: string;
  value: string;
  mono?: boolean;
}) {
  return (
    <div className="min-w-0">
      <dt className="text-xs text-fg-muted">{label}</dt>
      <dd className={`truncate ${mono ? 'font-mono text-xs' : ''} text-fg-secondary`}>
        {value}
      </dd>
    </div>
  );
}
