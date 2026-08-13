'use client';

/**
 * Capability display — tri-state, and honest about the third state.
 *
 * The rule this component exists to enforce: an untested feature is rendered
 * as "Not tested", never as "Not available". A camera that refused an ONVIF
 * probe because ONVIF was switched off is not a camera without ONVIF, and
 * telling a customer otherwise is how a support call becomes a refund.
 */

import { useState } from 'react';
import type { CapabilityMatrix } from '@/lib/api';
import {
  CAPABILITY_STATE_LABEL,
  capabilityBadge,
  capabilitySummary,
} from '@/lib/installer';

const GROUP_ORDER = ['video', 'detection', 'audio', 'control', 'storage', 'management'];

export function CapabilityGrid({
  matrix,
  compact = false,
}: {
  matrix: CapabilityMatrix | null | undefined;
  compact?: boolean;
}) {
  const [showAll, setShowAll] = useState(false);

  if (!matrix) {
    return (
      <p className="text-sm text-fg-muted">
        Capabilities have not been checked yet. Test the connection to find out what
        this camera can do.
      </p>
    );
  }

  const entries = Object.entries(matrix.features);
  const groups = new Map<string, [string, (typeof entries)[0][1]][]>();
  for (const [key, feat] of entries) {
    const g = feat.group || 'other';
    if (!groups.has(g)) groups.set(g, []);
    groups.get(g)!.push([key, feat]);
  }
  const ordered = [...groups.entries()].sort(
    (a, b) =>
      (GROUP_ORDER.indexOf(a[0]) + 1 || 99) - (GROUP_ORDER.indexOf(b[0]) + 1 || 99),
  );

  const visible = compact && !showAll
    ? ordered.map(([g, items]) => [g, items.filter(([, f]) => f.essential)] as const)
        .filter(([, items]) => items.length > 0)
    : ordered;

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
        <p className="text-sm text-fg-secondary">{capabilitySummary(matrix)}</p>
        {matrix.probe_performed && matrix.summary.unknown > 0 && (
          <span className="text-xs text-fg-muted">
            &ldquo;Not tested&rdquo; does not mean the feature is missing.
          </span>
        )}
      </div>

      {/* A device with no working video cannot run AI, whatever else it
          claims. Saying so here prevents an installer selling analytics on a
          camera that will never deliver a frame. */}
      {matrix.probe_performed && !matrix.usable_for_ai && (
        <div className="rounded-md border border-state-warn/30 bg-state-warn/10 p-3">
          <p className="text-sm text-state-warn">
            AI analysis cannot run on this device yet.
          </p>
          {matrix.blocking_gaps.length > 0 && (
            <ul className="mt-1 list-disc space-y-0.5 pl-5 text-xs text-fg-secondary">
              {matrix.blocking_gaps.map((g, i) => <li key={i}>{g}</li>)}
            </ul>
          )}
        </div>
      )}

      <div className="space-y-4">
        {visible.map(([group, items]) => (
          <div key={group}>
            <h4 className="text-xs uppercase tracking-wide text-fg-muted">{group}</h4>
            <div className="mt-2 grid gap-2 sm:grid-cols-2">
              {items.map(([key, f]) => (
                <div
                  key={key}
                  className="flex items-start justify-between gap-3 rounded-md border border-white/5 bg-white/[0.02] px-3 py-2"
                  title={f.note ?? undefined}
                >
                  <div className="min-w-0">
                    <p className="truncate text-sm">
                      {f.label}
                      {f.essential && (
                        <span className="ml-1.5 text-[10px] uppercase text-fg-muted">
                          essential
                        </span>
                      )}
                    </p>
                    {f.note && (
                      <p className="mt-0.5 line-clamp-2 text-xs text-fg-muted">{f.note}</p>
                    )}
                  </div>
                  <span
                    className={`shrink-0 rounded border px-1.5 py-0.5 text-[10px] ${capabilityBadge(f.state)}`}
                  >
                    {CAPABILITY_STATE_LABEL[f.state] ?? f.state}
                  </span>
                </div>
              ))}
            </div>
          </div>
        ))}
      </div>

      {compact && (
        <button className="btn-ghost text-xs" onClick={() => setShowAll((s) => !s)}>
          {showAll ? 'Show key features only' : `Show all ${entries.length} features`}
        </button>
      )}

      {matrix.quirks.length > 0 && (
        <div className="rounded-md border border-white/5 bg-white/[0.02] p-3">
          <p className="text-xs uppercase tracking-wide text-fg-muted">
            Known behaviour of this model
          </p>
          <ul className="mt-1 space-y-0.5 text-xs text-fg-secondary">
            {matrix.quirks.map((q) => <li key={q}>{humaniseQuirk(q)}</li>)}
          </ul>
        </div>
      )}
    </div>
  );
}

/**
 * Quirk identifiers are internal engineering vocabulary. An installer needs
 * to know what it means for the job in front of them.
 */
export function humaniseQuirk(q: string): string {
  return (
    {
      onvif_auth_digest_only: 'Uses digest login for ONVIF — handled automatically.',
      onvif_no_wsse: 'Rejects standard ONVIF security headers — handled automatically.',
      onvif_no_video_source_token:
        'This device does not report which input each stream belongs to, so the channel count shown may be incomplete.',
      rtsp_requires_tcp: 'Video must be carried over TCP — set automatically.',
      rtsp_no_keepalive: 'Drops idle connections; SentriX reconnects on its own.',
      rtsp_port_nonstandard: 'Uses a non-standard video port.',
      substream_low_res: 'Its low-quality stream is below the size AI needs, so the main stream is used.',
      concurrent_session_limit: 'Allows only a few viewers at once.',
      snapshot_returns_stale: 'Still images can lag behind live video.',
      h265_only_main: 'Main stream is H.265 only.',
      reboot_loses_config: 'Loses some settings after a power cut — recheck after any outage.',
      datetime_no_tz: 'Reports time without a timezone; SentriX corrects it to IST.',
      ptz_absolute_unsupported: 'Only supports continuous PTZ movement, not go-to positions.',
      subscription_renew_broken: 'Event subscriptions must be renewed by SentriX periodically.',
      profile_g_partial: 'Partial ONVIF recording support.',
      utf8_unsupported: 'Cannot store non-English names on the device itself.',
    }[q] ?? q.replace(/_/g, ' ')
  );
}
