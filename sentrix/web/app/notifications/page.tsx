'use client';

/**
 * Notification inbox.
 *
 * Shows the true delivery state of every alert, including the ones that never
 * left the building because no provider is configured. Hiding that would let
 * an operator believe a night guard was paged when they were not.
 */

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useMemo, useState } from 'react';
import {
  api,
  deliveryLabel,
  formatIST,
  severityBadge,
  timeAgo,
  type Notification,
} from '@/lib/api';

const SEVERITIES = ['critical', 'high', 'medium', 'low', 'info'];

export default function NotificationsPage() {
  const qc = useQueryClient();
  const [unreadOnly, setUnreadOnly] = useState(false);
  const [severity, setSeverity] = useState('');

  const params = useMemo(() => {
    const p: Record<string, string> = { limit: '50' };
    if (unreadOnly) p.unread_only = 'true';
    if (severity) p.severity = severity;
    return p;
  }, [unreadOnly, severity]);

  const inbox = useQuery({
    queryKey: ['notifications', params],
    queryFn: () => api.notifications.list(params),
    refetchInterval: 30_000,
  });
  const counts = useQuery({
    queryKey: ['notification-counts'],
    queryFn: api.notifications.counts,
    refetchInterval: 30_000,
  });

  const invalidate = () => {
    qc.invalidateQueries({ queryKey: ['notifications'] });
    qc.invalidateQueries({ queryKey: ['notification-counts'] });
  };

  const markRead = useMutation({
    mutationFn: (id: string) => api.notifications.markRead(id),
    onSuccess: invalidate,
  });
  const markAll = useMutation({
    mutationFn: () => api.notifications.markAllRead(),
    onSuccess: invalidate,
  });

  const rows = inbox.data?.data ?? [];
  const undelivered = rows.filter(
    (n) => n.status === 'provider_not_configured' || n.status === 'failed',
  );

  return (
    <main className="mx-auto max-w-4xl space-y-6 p-6">
      <header className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight">Notifications</h1>
          <p className="mt-1 text-sm text-fg-secondary">
            {counts.data
              ? counts.data.unread === 0
                ? `All caught up — ${counts.data.total} total.`
                : `${counts.data.unread} unread of ${counts.data.total}.`
              : 'Loading…'}
          </p>
        </div>
        {(counts.data?.unread ?? 0) > 0 && (
          <button
            onClick={() => markAll.mutate()}
            disabled={markAll.isPending}
            className="rounded-md border border-white/10 px-3 py-2 text-sm text-fg-secondary hover:bg-white/5 disabled:opacity-50"
          >
            Mark all read
          </button>
        )}
      </header>

      {undelivered.length > 0 && (
        <p className="rounded-lg border border-state-warn/30 bg-state-warn/10 p-4 text-sm text-state-warn">
          {undelivered.length} alert{undelivered.length === 1 ? '' : 's'} on this page did not reach
          anyone outside the dashboard. Configure a push, SMS or email provider so alerts are
          delivered when nobody is watching the console.
        </p>
      )}

      <section className="flex flex-wrap items-end gap-3 rounded-lg border border-white/5 bg-bg-raised p-4">
        <label className="flex flex-col gap-1 text-xs text-fg-muted">
          Severity
          <select
            value={severity}
            onChange={(e) => setSeverity(e.target.value)}
            className="rounded-md border border-white/10 bg-bg-overlay px-3 py-2 text-sm capitalize text-fg-primary"
          >
            <option value="">All</option>
            {SEVERITIES.map((s) => (
              <option key={s} value={s}>
                {s}
              </option>
            ))}
          </select>
        </label>
        <label className="flex items-center gap-2 py-2 text-sm text-fg-secondary">
          <input
            type="checkbox"
            checked={unreadOnly}
            onChange={(e) => setUnreadOnly(e.target.checked)}
            className="h-4 w-4 rounded border-white/20 bg-bg-overlay"
          />
          Unread only
        </label>
      </section>

      {inbox.isError && (
        <p className="rounded-lg border border-state-error/30 bg-state-error/10 p-4 text-sm text-state-error">
          Could not load notifications. {(inbox.error as Error)?.message}
        </p>
      )}

      {!inbox.isLoading && rows.length === 0 && !inbox.isError && (
        <div className="rounded-lg border border-white/5 bg-bg-raised p-10 text-center">
          <p className="text-fg-secondary">
            {unreadOnly ? 'Nothing unread.' : 'No notifications yet.'}
          </p>
        </div>
      )}

      <ul className="space-y-2">
        {rows.map((n: Notification) => (
          <li
            key={n.id}
            className={`rounded-lg border p-4 transition-colors ${
              n.read_at
                ? 'border-white/5 bg-bg-raised'
                : 'border-brand/30 bg-bg-raised ring-1 ring-brand/10'
            }`}
          >
            <div className="flex flex-wrap items-start justify-between gap-3">
              <div className="min-w-0 flex-1">
                <div className="flex flex-wrap items-center gap-2">
                  <span
                    className={`rounded-full border px-2 py-0.5 text-xs capitalize ${severityBadge(n.severity)}`}
                  >
                    {n.severity}
                  </span>
                  <span className="text-xs capitalize text-fg-muted">
                    {n.channel.replace('_', ' ')}
                  </span>
                  {!n.read_at && <span className="h-1.5 w-1.5 rounded-full bg-brand" />}
                </div>
                <p className="mt-2 font-medium text-fg-primary">{n.title}</p>
                {n.body && <p className="mt-1 text-sm text-fg-secondary">{n.body}</p>}
                <p className="mt-2 text-xs text-fg-muted" title={formatIST(n.created_at)}>
                  {timeAgo(n.created_at)} ·{' '}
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
                  </span>
                  {n.attempts > 1 && ` after ${n.attempts} attempts`}
                  {n.failed_reason ? ` — ${n.failed_reason}` : ''}
                </p>
              </div>
              <div className="flex shrink-0 flex-col items-end gap-2">
                {n.incident_id && (
                  <a
                    href={`/incidents/${n.incident_id}`}
                    className="text-sm text-brand hover:underline"
                  >
                    View incident
                  </a>
                )}
                {!n.read_at && (
                  <button
                    onClick={() => markRead.mutate(n.id)}
                    disabled={markRead.isPending}
                    className="text-xs text-fg-muted hover:text-fg-secondary disabled:opacity-50"
                  >
                    Mark read
                  </button>
                )}
              </div>
            </div>
          </li>
        ))}
      </ul>
    </main>
  );
}
