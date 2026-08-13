'use client';

/**
 * Incident detail.
 *
 * The timeline is the point of this screen. It shows the chain the system
 * actually recorded — detection, correlation, who was notified and whether
 * that notification really went out, who acted, and how it ended. Delivery
 * failures are rendered as prominently as successes.
 */

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useParams } from 'next/navigation';
import { useState } from 'react';
import {
  ApiError,
  api,
  deliveryLabel,
  formatIST,
  severityBadge,
  stateLabel,
  type IncidentEvent,
  type Notification,
  type TimelineEntry,
} from '@/lib/api';

const OPEN_STATES = ['new', 'acknowledged', 'investigating'];

export default function IncidentDetailPage() {
  const { id } = useParams<{ id: string }>();
  const qc = useQueryClient();
  const [note, setNote] = useState('');
  const [error, setError] = useState<string | null>(null);

  const incident = useQuery({
    queryKey: ['incident', id],
    queryFn: () => api.incidents.get(id),
    refetchInterval: 30_000,
  });
  const timeline = useQuery({
    queryKey: ['incident', id, 'timeline'],
    queryFn: () => api.incidents.timeline(id),
    refetchInterval: 30_000,
  });
  const events = useQuery({
    queryKey: ['incident', id, 'events'],
    queryFn: () => api.incidents.events(id),
  });
  const notifications = useQuery({
    queryKey: ['notifications', { incident_id: id }],
    queryFn: () => api.notifications.list({ incident_id: id, limit: '50' }),
  });

  const act = useMutation({
    mutationFn: (fn: () => Promise<unknown>) => fn(),
    onSuccess: () => {
      setError(null);
      setNote('');
      qc.invalidateQueries({ queryKey: ['incident', id] });
      qc.invalidateQueries({ queryKey: ['incidents'] });
    },
    onError: (e) => {
      // Surface the server's reason. A refused transition is information,
      // not a glitch to swallow.
      const problem = e instanceof ApiError ? e.problem.detail : (e as Error).message;
      setError(problem);
    },
  });

  if (incident.isLoading) {
    return <main className="mx-auto max-w-5xl p-6 text-fg-secondary">Loading incident…</main>;
  }

  if (incident.isError || !incident.data) {
    return (
      <main className="mx-auto max-w-5xl p-6">
        <p className="rounded-lg border border-state-error/30 bg-state-error/10 p-4 text-sm text-state-error">
          {incident.error instanceof ApiError && incident.error.status === 404
            ? 'That incident does not exist, or it belongs to another organisation.'
            : `Could not load this incident. ${(incident.error as Error)?.message ?? ''}`}
        </p>
        <a href="/incidents" className="mt-4 inline-block text-sm text-brand hover:underline">
          ← Back to incidents
        </a>
      </main>
    );
  }

  const inc = incident.data;
  const isOpen = OPEN_STATES.includes(inc.state);

  return (
    <main className="mx-auto max-w-5xl space-y-6 p-6">
      <a href="/incidents" className="text-sm text-brand hover:underline">
        ← All incidents
      </a>

      <header className="rounded-lg border border-white/5 bg-bg-raised p-6">
        <div className="flex flex-wrap items-start justify-between gap-4">
          <div>
            <p className="font-mono text-xs text-fg-muted">{inc.reference}</p>
            <h1 className="mt-1 text-2xl font-semibold tracking-tight">{inc.title}</h1>
            {inc.summary && <p className="mt-2 max-w-2xl text-sm text-fg-secondary">{inc.summary}</p>}
          </div>
          <div className="flex flex-col items-end gap-2">
            <span
              className={`rounded-full border px-3 py-1 text-xs capitalize ${severityBadge(inc.severity)}`}
            >
              {inc.severity}
            </span>
            <span className="text-sm text-fg-secondary">{stateLabel(inc.state)}</span>
            {inc.escalation_level > 0 && (
              <span className="text-xs text-state-warn">
                Escalated ×{inc.escalation_level}
              </span>
            )}
          </div>
        </div>

        <dl className="mt-6 grid grid-cols-2 gap-4 text-sm sm:grid-cols-4">
          <Fact label="First seen" value={formatIST(inc.first_event_at)} />
          <Fact label="Last activity" value={formatIST(inc.last_event_at)} />
          <Fact label="Events" value={String(inc.event_count)} />
          <Fact label="Cameras" value={String(inc.channels?.length ?? 0)} />
        </dl>

        {inc.acknowledged_at && (
          <p className="mt-4 text-xs text-fg-muted">
            Acknowledged {formatIST(inc.acknowledged_at)}
          </p>
        )}
        {inc.resolved_at && (
          <p className="mt-1 text-xs text-fg-muted">
            Resolved {formatIST(inc.resolved_at)}
            {inc.resolution_note ? ` — ${inc.resolution_note}` : ''}
          </p>
        )}
      </header>

      {error && (
        <p className="rounded-lg border border-state-error/30 bg-state-error/10 p-4 text-sm text-state-error">
          {error}
        </p>
      )}

      {isOpen && (
        <section className="space-y-3 rounded-lg border border-white/5 bg-bg-raised p-6">
          <h2 className="text-sm font-medium text-fg-primary">Act on this incident</h2>
          <div className="flex flex-wrap gap-2">
            {inc.state === 'new' && (
              <Action
                label="Acknowledge"
                busy={act.isPending}
                onClick={() => act.mutate(() => api.incidents.acknowledge(inc.id))}
              />
            )}
            {inc.state !== 'investigating' && (
              <Action
                label="Start investigating"
                busy={act.isPending}
                onClick={() => act.mutate(() => api.incidents.investigate(inc.id))}
              />
            )}
            <Action
              label="Resolve"
              primary
              busy={act.isPending}
              onClick={() => act.mutate(() => api.incidents.resolve(inc.id, note || undefined))}
            />
            <Action
              label="Dismiss as false alarm"
              busy={act.isPending}
              onClick={() => act.mutate(() => api.incidents.dismiss(inc.id, note || undefined))}
            />
          </div>
          <input
            value={note}
            onChange={(e) => setNote(e.target.value)}
            placeholder="What happened? (recorded with the resolution)"
            className="w-full rounded-md border border-white/10 bg-bg-overlay px-3 py-2 text-sm text-fg-primary placeholder:text-fg-muted"
          />
        </section>
      )}

      <section className="rounded-lg border border-white/5 bg-bg-raised p-6">
        <h2 className="mb-4 text-sm font-medium text-fg-primary">Timeline</h2>
        {timeline.isLoading ? (
          <p className="text-sm text-fg-muted">Loading…</p>
        ) : (timeline.data?.length ?? 0) === 0 ? (
          <p className="text-sm text-fg-muted">No timeline entries recorded.</p>
        ) : (
          <ol className="space-y-4">
            {timeline.data!.map((entry: TimelineEntry, i: number) => (
              <li key={`${entry.at}-${i}`} className="flex gap-3">
                <div className="flex flex-col items-center">
                  <span className={`mt-1.5 h-2 w-2 rounded-full ${kindDot(entry.kind)}`} />
                  {i < timeline.data!.length - 1 && <span className="mt-1 w-px flex-1 bg-white/10" />}
                </div>
                <div className="pb-1">
                  <p className="text-sm text-fg-primary">{entry.title}</p>
                  {entry.detail && <p className="mt-0.5 text-xs text-fg-secondary">{entry.detail}</p>}
                  <p className="mt-1 text-xs text-fg-muted">
                    <span className="capitalize">{entry.kind}</span> · {formatIST(entry.at)}
                  </p>
                </div>
              </li>
            ))}
          </ol>
        )}
      </section>

      <section className="rounded-lg border border-white/5 bg-bg-raised p-6">
        <h2 className="mb-4 text-sm font-medium text-fg-primary">
          Who was notified
        </h2>
        {notifications.isLoading ? (
          <p className="text-sm text-fg-muted">Loading…</p>
        ) : (notifications.data?.data.length ?? 0) === 0 ? (
          <p className="text-sm text-fg-muted">No notifications were raised for this incident.</p>
        ) : (
          <ul className="space-y-2">
            {notifications.data!.data.map((n: Notification) => (
              <li
                key={n.id}
                className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-white/5 bg-bg-overlay px-3 py-2 text-sm"
              >
                <span className="capitalize text-fg-secondary">{n.channel.replace('_', ' ')}</span>
                <span
                  className={
                    n.status === 'delivered' || n.status === 'sent'
                      ? 'text-state-ok'
                      : n.status === 'queued'
                        ? 'text-fg-muted'
                        : 'text-state-warn'
                  }
                >
                  {deliveryLabel(n.status)}
                  {n.failed_reason ? ` — ${n.failed_reason}` : ''}
                </span>
              </li>
            ))}
          </ul>
        )}
      </section>

      <section className="rounded-lg border border-white/5 bg-bg-raised p-6">
        <h2 className="mb-4 text-sm font-medium text-fg-primary">
          Contributing detections ({events.data?.length ?? 0})
        </h2>
        {events.isLoading ? (
          <p className="text-sm text-fg-muted">Loading…</p>
        ) : (
          <ul className="space-y-2">
            {(events.data ?? []).map((e: IncidentEvent) => (
              <li
                key={e.id}
                className="flex flex-wrap items-center justify-between gap-2 border-b border-white/5 pb-2 text-sm last:border-0"
              >
                <div>
                  <span className="text-fg-primary">{e.channel_name ?? 'Unknown camera'}</span>
                  {e.zone_name && <span className="text-fg-muted"> · {e.zone_name}</span>}
                  {e.explanation && (
                    <p className="mt-0.5 text-xs text-fg-secondary">{e.explanation}</p>
                  )}
                </div>
                <div className="text-right text-xs text-fg-muted">
                  <div>{formatIST(e.occurred_at)}</div>
                  {e.confidence_label && <div className="capitalize">{e.confidence_label}</div>}
                </div>
              </li>
            ))}
          </ul>
        )}
      </section>
    </main>
  );
}

function Fact({ label, value }: { label: string; value: string }) {
  return (
    <div>
      <dt className="text-xs uppercase tracking-wide text-fg-muted">{label}</dt>
      <dd className="mt-1 text-fg-primary">{value}</dd>
    </div>
  );
}

function Action({
  label,
  onClick,
  busy,
  primary,
}: {
  label: string;
  onClick: () => void;
  busy?: boolean;
  primary?: boolean;
}) {
  return (
    <button
      onClick={onClick}
      disabled={busy}
      className={`rounded-md px-3 py-2 text-sm transition-colors disabled:opacity-50 ${
        primary
          ? 'bg-brand text-white hover:bg-brand-deep'
          : 'border border-white/10 text-fg-secondary hover:bg-white/5'
      }`}
    >
      {label}
    </button>
  );
}

function kindDot(kind: string): string {
  return (
    {
      event: 'bg-brand',
      incident: 'bg-state-warn',
      notification: 'bg-state-ai',
      comment: 'bg-fg-muted',
      action: 'bg-state-ok',
      resolution: 'bg-state-ok',
    }[kind] ?? 'bg-fg-muted'
  );
}
