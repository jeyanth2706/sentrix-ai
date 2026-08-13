'use client';

/**
 * Error display for the installer flow.
 *
 * The API returns RFC 9457 problem details carrying a human-readable reason
 * and a list of next actions. This component surfaces both. It never shows a
 * generic "Something went wrong" when the server actually told us what was
 * wrong — an installer standing at a rack needs the next step, not a shrug.
 */

import { describeError, type InstallerError } from '@/lib/installer';

export function ErrorNotice({
  error,
  onRetry,
  className = '',
}: {
  error: unknown;
  onRetry?: () => void;
  className?: string;
}) {
  if (!error) return null;
  const e: InstallerError =
    typeof error === 'object' && error !== null && 'title' in error && 'hints' in error
      ? (error as InstallerError)
      : describeError(error);

  return (
    <div
      role="alert"
      className={`rounded-md border border-state-error/30 bg-state-error/10 p-4 ${className}`}
    >
      <p className="font-medium text-state-error">{e.title}</p>
      <p className="mt-1 text-sm text-fg-secondary">{e.detail}</p>
      {e.hints.length > 0 && (
        <ul className="mt-2 list-disc space-y-0.5 pl-5 text-sm text-fg-secondary">
          {e.hints.map((h, i) => <li key={i}>{h}</li>)}
        </ul>
      )}
      {onRetry && e.retryable && (
        <button className="btn-ghost mt-3 text-xs" onClick={onRetry}>
          Try again
        </button>
      )}
    </div>
  );
}

/** Non-fatal advisories: the action worked, but with caveats worth reading. */
export function WarningNotice({ warnings }: { warnings: string[] }) {
  if (!warnings.length) return null;
  return (
    <div className="rounded-md border border-state-warn/30 bg-state-warn/10 p-4">
      <p className="text-sm font-medium text-state-warn">Worth knowing</p>
      <ul className="mt-1 list-disc space-y-0.5 pl-5 text-sm text-fg-secondary">
        {warnings.map((w, i) => <li key={i}>{w}</li>)}
      </ul>
    </div>
  );
}
