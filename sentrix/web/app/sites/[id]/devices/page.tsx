'use client';

/**
 * Cameras at one site.
 *
 * The site is the unit an installer actually works in — one shop, one
 * warehouse, one branch. This screen is the per-visit view: what is here, what
 * is answering, and what still needs attention before leaving.
 */

import { useQuery } from '@tanstack/react-query';
import { useParams } from 'next/navigation';
import { ErrorNotice } from '@/components/installer/ErrorNotice';
import { api, formatIndian, timeAgo, type Device } from '@/lib/api';

export default function SiteDevicesPage() {
  const { id } = useParams<{ id: string }>();

  const site = useQuery({ queryKey: ['site', id], queryFn: () => api.sites.get(id) });
  const devices = useQuery({
    queryKey: ['devices', { site_id: id }],
    queryFn: () => api.devices.list({ site_id: id }),
    refetchInterval: 30_000,
  });
  const nodes = useQuery({ queryKey: ['edge-nodes'], queryFn: api.edge.nodes, retry: false });

  const rows = devices.data?.data ?? [];
  const notResponding = rows.filter((d) => d.state === 'offline' || d.state === 'degraded');
  const weak = rows.filter((d) => d.cred_is_weak);
  const siteNode = nodes.data?.find((n) => n.site_id === id);

  return (
    <main className="mx-auto max-w-6xl space-y-6 p-6">
      <header className="flex flex-wrap items-start justify-between gap-4">
        <div>
          <a className="text-xs text-fg-muted hover:text-fg-secondary" href="/devices">
            ← All cameras
          </a>
          <h1 className="mt-1 text-2xl font-semibold">
            {site.data?.name ?? 'Site'}
          </h1>
          <p className="mt-1 text-sm text-fg-muted">
            {rows.length} camera{rows.length === 1 ? '' : 's'} at this site
          </p>
        </div>
        <a className="btn-primary" href="/devices/discover">Scan Network</a>
      </header>

      {/* The site box's state governs everything else on this page, so it is
          stated plainly rather than inferred from camera failures. */}
      {!nodes.isLoading && (
        <div
          className={`rounded-md border p-3 text-sm ${
            siteNode?.is_online
              ? 'border-state-ok/25 bg-state-ok/10 text-state-ok'
              : 'border-state-warn/25 bg-state-warn/10 text-state-warn'
          }`}
        >
          {siteNode ? (
            siteNode.is_online ? (
              <>Site box &ldquo;{siteNode.name}&rdquo; is connected.</>
            ) : (
              <>
                Site box &ldquo;{siteNode.name}&rdquo; has not checked in
                {siteNode.last_heartbeat_at
                  ? ` since ${timeAgo(siteNode.last_heartbeat_at)}`
                  : ' yet'}
                . Camera status below may be out of date — this does not mean the
                cameras have failed.
              </>
            )
          ) : (
            <>No SentriX box is installed at this site yet.</>
          )}
        </div>
      )}

      <div className="grid gap-4 sm:grid-cols-3">
        <Tile label="Cameras" value={formatIndian(rows.length)} />
        <Tile
          label="Not responding"
          value={formatIndian(notResponding.length)}
          tone={notResponding.length ? 'error' : 'ok'}
        />
        <Tile
          label="Default password"
          value={formatIndian(weak.length)}
          tone={weak.length ? 'error' : 'ok'}
        />
      </div>

      {devices.isError ? (
        <ErrorNotice error={devices.error} onRetry={() => devices.refetch()} />
      ) : devices.isLoading ? (
        <div className="card h-64 animate-pulse" />
      ) : rows.length === 0 ? (
        <div className="card p-10 text-center">
          <h2 className="font-medium">No cameras added at this site</h2>
          <p className="mx-auto mt-2 max-w-md text-sm text-fg-secondary">
            Run a scan to find the cameras already installed here. Existing hardware
            works — nothing needs replacing.
          </p>
          <a className="btn-primary mt-5 inline-flex" href="/devices/discover">
            Scan Network
          </a>
        </div>
      ) : (
        <ul className="card divide-y divide-white/5">
          {rows.map((d) => <Row key={d.id} device={d} />)}
        </ul>
      )}
    </main>
  );
}

function Row({ device: d }: { device: Device }) {
  return (
    <li>
      <a
        href={`/devices/${d.id}`}
        className="flex items-center justify-between gap-4 p-4 hover:bg-white/[0.02]"
      >
        <div className="min-w-0">
          <p className="truncate font-medium">{d.display_name}</p>
          <p className="text-xs text-fg-muted">
            {d.identity.manufacturer ?? 'Unknown brand'}
            {d.identity.oem_lineage && ` (built by ${d.identity.oem_lineage})`}
            {' · '}
            {d.ip_address ?? 'no address'}
            {' · '}
            {d.channel_count} channel{d.channel_count === 1 ? '' : 's'}
          </p>
          {d.cred_is_weak && (
            <span className="mt-1 inline-block rounded bg-state-error/20 px-1.5 py-0.5 text-[10px] text-state-error">
              DEFAULT PASSWORD
            </span>
          )}
        </div>
        <div className="shrink-0 text-right">
          <StateBadge state={d.state} />
          <p className="mt-1 text-xs text-fg-muted">
            {d.last_seen_at ? timeAgo(d.last_seen_at) : 'never seen'}
          </p>
        </div>
      </a>
    </li>
  );
}

function StateBadge({ state }: { state: string }) {
  const map: Record<string, string> = {
    active: 'bg-state-ok/20 text-state-ok',
    degraded: 'bg-state-warn/20 text-state-warn',
    offline: 'bg-state-error/20 text-state-error',
  };
  const label: Record<string, string> = {
    active: 'Working',
    degraded: 'Partly working',
    offline: 'Not responding',
    discovered: 'Found, not added',
  };
  return (
    <span
      className={`rounded px-2 py-0.5 text-xs ${map[state] ?? 'bg-white/10 text-fg-muted'}`}
    >
      {label[state] ?? state}
    </span>
  );
}

function Tile({
  label,
  value,
  tone,
}: {
  label: string;
  value: string;
  tone?: 'ok' | 'error';
}) {
  const colour =
    tone === 'error' ? 'text-state-error' : tone === 'ok' ? 'text-state-ok' : '';
  return (
    <div className="card p-4">
      <p className="text-xs uppercase tracking-wide text-fg-muted">{label}</p>
      <p className={`mt-1 text-3xl font-semibold tabular-nums ${colour}`}>{value}</p>
    </div>
  );
}
