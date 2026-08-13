'use client';

/**
 * Scan Network — find the cameras already installed at a site.
 *
 * The scan runs on the SentriX box at the site, not in the cloud: cameras sit
 * on private address space that no cloud service can route to. That makes
 * this an asynchronous job — start it, poll it, show progress — and it is why
 * the screen can honestly report "the site box is not checked in" as a
 * distinct outcome from "no cameras found".
 *
 * Nothing on this screen is invented. Every row comes from a device that
 * actually answered on the site network.
 */

import { useMutation, useQuery } from '@tanstack/react-query';
import { useRouter } from 'next/navigation';
import { useEffect, useMemo, useState } from 'react';
import { ErrorNotice } from '@/components/installer/ErrorNotice';
import {
  api,
  formatIST,
  timeAgo,
  type DiscoveredDevice,
  type DiscoveryJob,
} from '@/lib/api';
import {
  brandLine,
  describeError,
  isScanFinished,
  matchLabel,
  protocolLabel,
  scanStatusLabel,
} from '@/lib/installer';

export default function DiscoverPage() {
  const router = useRouter();
  const [siteId, setSiteId] = useState<string>('');
  const [jobId, setJobId] = useState<string | null>(null);
  const [affirmed, setAffirmed] = useState(false);
  const [subnets, setSubnets] = useState('');
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [showAdvanced, setShowAdvanced] = useState(false);

  const sites = useQuery({ queryKey: ['sites'], queryFn: api.sites.list });
  const nodes = useQuery({ queryKey: ['edge-nodes'], queryFn: api.edge.nodes, retry: false });

  // Default to the first site so the common single-site case needs no choice.
  useEffect(() => {
    const first = sites.data?.data?.[0]?.id;
    if (first && !siteId) setSiteId(first);
  }, [sites.data, siteId]);

  // Resume the most recent scan for this site instead of forcing a new one —
  // an installer who reloads the page mid-scan should not lose their results.
  const history = useQuery({
    queryKey: ['discovery-jobs', siteId],
    queryFn: () => api.discovery.forSite(siteId),
    enabled: Boolean(siteId),
  });
  useEffect(() => {
    if (!jobId && history.data?.length) setJobId(history.data[0].job_id);
  }, [history.data, jobId]);

  /**
   * Poll while the job is live and stop the moment it settles. The API
   * publishes partial results as the edge reports them, so findings appear
   * during the scan rather than all at once at the end.
   */
  const job = useQuery({
    queryKey: ['discovery-job', jobId],
    queryFn: () => api.discovery.job(jobId!),
    enabled: Boolean(jobId),
    refetchInterval: (q) => {
      const data = q.state.data as DiscoveryJob | undefined;
      return data && isScanFinished(data.status) ? false : 2000;
    },
  });

  const start = useMutation({
    mutationFn: () =>
      api.discovery.start(siteId, {
        ownership_affirmed: affirmed,
        subnets: subnets.trim()
          ? subnets.split(',').map((s) => s.trim()).filter(Boolean)
          : undefined,
        use_ws_discovery: true,
        port_scan: true,
      }),
    onSuccess: (res) => {
      setSelected(new Set());
      setJobId(res.job_id);
    },
  });

  const siteNode = useMemo(
    () => nodes.data?.find((n) => n.site_id === siteId),
    [nodes.data, siteId],
  );

  const found = job.data?.found ?? [];
  const newDevices = found.filter((d) => !d.already_managed);
  const running = job.data ? !isScanFinished(job.data.status) : false;

  function toggle(ip: string) {
    setSelected((prev) => {
      const next = new Set(prev);
      next.has(ip) ? next.delete(ip) : next.add(ip);
      return next;
    });
  }

  function configureSelected() {
    const ips = [...selected];
    if (!ips.length) return;
    // Nested under /devices/discover so it never shadows the /devices/[id]
    // dynamic route.
    const params = new URLSearchParams({ site_id: siteId, ips: ips.join(',') });
    router.push(`/devices/discover/configure?${params}`);
  }

  return (
    <main className="mx-auto max-w-5xl space-y-6 p-6">
      <header>
        <h1 className="text-2xl font-semibold">Scan Network</h1>
        <p className="mt-1 text-sm text-fg-muted">
          Finds cameras and recorders already installed at the site. The scan runs on
          the SentriX box at that location — nothing is scanned from the internet.
        </p>
      </header>

      {/* ------------------------------------------------ step 1: the site */}
      <section className="card space-y-4 p-5">
        <h2 className="text-sm font-medium">1. Choose the site</h2>

        {sites.isLoading ? (
          <div className="h-10 animate-pulse rounded bg-white/5" />
        ) : sites.data?.data?.length ? (
          <select
            className="tap w-full rounded-md border border-white/10 bg-bg-overlay px-3 text-sm"
            value={siteId}
            onChange={(e) => {
              setSiteId(e.target.value);
              setJobId(null);
              setSelected(new Set());
            }}
          >
            {sites.data.data.map((s) => (
              <option key={s.id} value={s.id}>
                {s.name} · {s.counts.devices} camera{s.counts.devices === 1 ? '' : 's'}
              </option>
            ))}
          </select>
        ) : (
          <p className="text-sm text-fg-secondary">
            No sites yet. Create a site before adding cameras.
          </p>
        )}

        {/* The site box's state decides whether a scan is even possible, so
            it is stated up front rather than discovered through a failure. */}
        {siteId && !nodes.isLoading && (
          <div
            className={`rounded-md border p-3 text-sm ${
              siteNode?.is_online
                ? 'border-state-ok/25 bg-state-ok/10 text-state-ok'
                : 'border-state-warn/25 bg-state-warn/10 text-state-warn'
            }`}
          >
            {siteNode ? (
              siteNode.is_online ? (
                <>Site box &ldquo;{siteNode.name}&rdquo; is connected and ready to scan.</>
              ) : (
                <>
                  Site box &ldquo;{siteNode.name}&rdquo; has not checked in
                  {siteNode.last_heartbeat_at
                    ? ` since ${timeAgo(siteNode.last_heartbeat_at)}`
                    : ' yet'}
                  . A scan can be queued and will run as soon as it reconnects.
                </>
              )
            ) : (
              <>
                No SentriX box is installed at this site. Cameras live on the site&rsquo;s
                private network, so a box is required before they can be found.
              </>
            )}
          </div>
        )}
      </section>

      {/* ------------------------------------------------ step 2: the scan */}
      <section className="card space-y-4 p-5">
        <h2 className="text-sm font-medium">2. Start the scan</h2>

        <label className="flex cursor-pointer items-start gap-3 text-sm">
          <input
            type="checkbox"
            className="mt-0.5 h-5 w-5 shrink-0"
            checked={affirmed}
            onChange={(e) => setAffirmed(e.target.checked)}
          />
          <span className="text-fg-secondary">
            I am authorised to scan this network. This is recorded in the audit log.
          </span>
        </label>

        <div>
          <button
            className="btn-ghost text-xs"
            onClick={() => setShowAdvanced((s) => !s)}
            type="button"
          >
            {showAdvanced ? 'Hide' : 'Show'} advanced options
          </button>
          {showAdvanced && (
            <div className="mt-3">
              <label className="text-xs text-fg-muted" htmlFor="subnets">
                Networks to scan (leave blank to use the site box&rsquo;s own networks)
              </label>
              <input
                id="subnets"
                className="tap mt-1 w-full rounded-md border border-white/10 bg-bg-overlay px-3 font-mono text-sm"
                placeholder="192.168.1.0/24, 10.0.5.0/24"
                value={subnets}
                onChange={(e) => setSubnets(e.target.value)}
              />
            </div>
          )}
        </div>

        <div className="flex flex-wrap items-center gap-3">
          <button
            className="btn-primary"
            disabled={!siteId || !affirmed || start.isPending || running}
            onClick={() => start.mutate()}
          >
            {start.isPending ? 'Starting…' : running ? 'Scanning…' : 'Scan Network'}
          </button>
          {job.data && (
            <span className="text-sm text-fg-muted">
              {scanStatusLabel(job.data.status)}
              {job.data.scanned_hosts > 0 && ` · ${job.data.scanned_hosts} addresses checked`}
            </span>
          )}
        </div>

        {start.isError && <ErrorNotice error={start.error} />}
      </section>

      {/* ------------------------------------------------ step 3: results */}
      {job.data && (
        <ScanResults
          job={job.data}
          devices={found}
          selected={selected}
          onToggle={toggle}
        />
      )}

      {newDevices.length > 0 && (
        <div className="sticky bottom-4 flex items-center justify-between rounded-lg border border-white/10 bg-bg-overlay/95 p-4 backdrop-blur">
          <p className="text-sm text-fg-secondary">
            {selected.size} of {newDevices.length} selected
          </p>
          <button
            className="btn-primary"
            disabled={selected.size === 0}
            onClick={configureSelected}
          >
            Configure {selected.size || ''} camera{selected.size === 1 ? '' : 's'}
          </button>
        </div>
      )}
    </main>
  );
}

// ------------------------------------------------------------------ results
function ScanResults({
  job,
  devices,
  selected,
  onToggle,
}: {
  job: DiscoveryJob;
  devices: DiscoveredDevice[];
  selected: Set<string>;
  onToggle: (ip: string) => void;
}) {
  const running = !isScanFinished(job.status);

  if (job.status === 'failed') {
    return (
      <ErrorNotice
        error={{
          title: 'Scan failed',
          detail: job.error || 'The site box could not complete the scan.',
          hints: [
            'Check that the SentriX box is powered on and connected.',
            'If it was recently installed, give it a minute to finish starting up.',
          ],
          retryable: true,
        }}
      />
    );
  }

  return (
    <section className="card p-5">
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <h2 className="text-sm font-medium">
          Found Cameras
          {devices.length > 0 && (
            <span className="ml-2 text-fg-muted">{devices.length}</span>
          )}
        </h2>
        <p className="text-xs text-fg-muted">
          Started {formatIST(job.started_at)}
          {job.edge_node_name && ` · via ${job.edge_node_name}`}
        </p>
      </div>

      {/* Queued means the box has not picked the job up yet. Saying so beats
          an empty list that looks like "no cameras exist here". */}
      {job.status === 'queued' && (
        <div className="mt-4 rounded-md border border-white/10 bg-white/[0.02] p-4 text-sm text-fg-secondary">
          Waiting for the site box to pick up the scan.
          {job.note && <span className="block mt-1 text-fg-muted">{job.note}</span>}
        </div>
      )}

      {running && job.status === 'running' && (
        <div className="mt-4 flex items-center gap-3">
          <div className="h-1 flex-1 overflow-hidden rounded-full bg-white/10">
            <div className="h-full w-1/3 animate-pulse rounded-full bg-brand" />
          </div>
          <span className="text-xs text-fg-muted">
            {devices.length > 0
              ? `${devices.length} found so far`
              : 'Looking for cameras…'}
          </span>
        </div>
      )}

      {!running && devices.length === 0 && (
        <div className="mt-4 rounded-md border border-white/10 bg-white/[0.02] p-6 text-center">
          <p className="font-medium">No cameras found</p>
          <p className="mx-auto mt-2 max-w-md text-sm text-fg-secondary">
            The scan completed but nothing answered. This usually means the cameras are
            on a different network from the SentriX box.
          </p>
          <ul className="mx-auto mt-3 max-w-md list-disc space-y-1 pl-5 text-left text-sm text-fg-secondary">
            <li>Check the box and the cameras are on the same switch or VLAN.</li>
            <li>
              If you know the camera addresses, enter their network under advanced
              options and scan again.
            </li>
            <li>Some cameras answer only after a power cycle.</li>
          </ul>
        </div>
      )}

      {devices.length > 0 && (
        <ul className="mt-4 space-y-2">
          {devices.map((d) => (
            <DeviceRow
              key={`${d.ip}:${d.port}`}
              device={d}
              checked={selected.has(d.ip)}
              onToggle={() => onToggle(d.ip)}
            />
          ))}
        </ul>
      )}
    </section>
  );
}

function DeviceRow({
  device,
  checked,
  onToggle,
}: {
  device: DiscoveredDevice;
  checked: boolean;
  onToggle: () => void;
}) {
  const { brand, madeBy } = brandLine(device);
  const match = matchLabel(device.confidence);
  const managed = device.already_managed;

  return (
    <li
      className={`rounded-md border p-3 transition-colors ${
        managed
          ? 'border-white/5 bg-white/[0.01] opacity-60'
          : checked
            ? 'border-brand/40 bg-brand/5'
            : 'border-white/5 bg-white/[0.02] hover:border-white/15'
      }`}
    >
      <label className="flex cursor-pointer items-start gap-3">
        <input
          type="checkbox"
          className="mt-1 h-5 w-5 shrink-0"
          checked={checked}
          disabled={managed}
          onChange={onToggle}
        />
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-baseline gap-x-2">
            <span className="font-medium">{brand}</span>
            {device.model_guess && (
              <span className="text-sm text-fg-secondary">{device.model_guess}</span>
            )}
            <span className={`text-xs ${match.tone}`}>{match.text}</span>
            {managed && (
              <span className="rounded bg-white/10 px-1.5 py-0.5 text-[10px] uppercase text-fg-muted">
                already added
              </span>
            )}
          </div>

          {/* Rebadged hardware: the customer's brand and the OEM that built
              it are both shown, because both matter on site. */}
          {madeBy && (
            <p className="mt-0.5 text-xs text-fg-muted">Built by {madeBy}</p>
          )}

          <dl className="mt-2 grid grid-cols-2 gap-x-4 gap-y-1 text-xs sm:grid-cols-4">
            <Field label="Address" value={device.ip} mono />
            <Field label="MAC" value={device.mac ?? 'Not reported'} mono={Boolean(device.mac)} />
            <Field label="Connects via" value={protocolLabel(device)} />
            <Field
              label="Open ports"
              value={device.open_ports?.length ? device.open_ports.join(', ') : '—'}
              mono
            />
          </dl>

          <p className="mt-2 text-xs text-fg-muted">
            Channels and features are checked after you enter the camera password.
          </p>
        </div>
      </label>
    </li>
  );
}

function Field({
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
      <dt className="text-fg-muted">{label}</dt>
      <dd className={`truncate ${mono ? 'font-mono' : ''} text-fg-secondary`}>{value}</dd>
    </div>
  );
}
