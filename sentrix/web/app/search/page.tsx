'use client';

/**
 * Ask — natural-language search and the Copilot behind one input.
 *
 * Users do not know or care whether "show me the delivery guy" is a search
 * and "why is camera 7 down" is a diagnostic. The router decides; the user
 * just asks.
 */

import { useState } from 'react';
import {
  ApiError,
  api,
  formatIST,
  type CopilotResponse,
  type SearchResponse,
} from '@/lib/api';

const EXAMPLES = [
  'show everyone wearing a red shirt today',
  'இன்று மாலை 6 மணிக்கு பிறகு வந்தவர்களை காட்டு',
  'कल रात गेट पर कौन आया',
  'how many customers entered yesterday',
  'show helmet violations this week',
  'why is the rear gate camera offline?',
];

type Result =
  | { kind: 'search'; data: SearchResponse }
  | { kind: 'copilot'; data: CopilotResponse }
  | { kind: 'error'; detail: string; hints: string[] };

export default function AskPage() {
  const [q, setQ] = useState('');
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<Result | null>(null);

  async function ask(query: string) {
    if (!query.trim()) return;
    setBusy(true);
    setResult(null);
    try {
      // Operational questions go to the Copilot; everything else searches footage.
      const operational = /offline|down|not working|why is|health|status|report|disk|fail/i;
      if (operational.test(query)) {
        setResult({ kind: 'copilot', data: await api.ai.copilot(query) });
      } else {
        setResult({ kind: 'search', data: await api.ai.search(query) });
      }
    } catch (e) {
      const err = e as ApiError;
      setResult({
        kind: 'error',
        detail: err.problem?.detail ?? 'Something went wrong.',
        hints: err.guidance ?? [],
      });
    } finally {
      setBusy(false);
    }
  }

  return (
    <main className="mx-auto max-w-4xl space-y-6 p-6">
      <header>
        <h1 className="text-2xl font-semibold">Ask</h1>
        <p className="text-sm text-fg-muted">
          English, தமிழ், हिन्दी, తెలుగు, ಕನ್ನಡ, മലയാളം, मराठी, বাংলা
        </p>
      </header>

      <form onSubmit={(e) => { e.preventDefault(); ask(q); }} className="card p-4">
        <textarea
          value={q}
          onChange={(e) => setQ(e.target.value)}
          rows={3}
          placeholder="Ask anything about your cameras…"
          className="w-full resize-none bg-transparent text-base outline-none placeholder:text-fg-muted"
        />
        <div className="mt-3 flex justify-between">
          <span className="self-center text-xs text-fg-muted">
            Searches an index of what was detected — never scans raw video.
          </span>
          <button type="submit" disabled={busy} className="btn-primary">
            {busy ? 'Thinking…' : 'Ask'}
          </button>
        </div>
      </form>

      {!result && (
        <div className="space-y-2">
          <p className="text-xs uppercase tracking-wide text-fg-muted">Try</p>
          {EXAMPLES.map((ex) => (
            <button
              key={ex}
              onClick={() => { setQ(ex); ask(ex); }}
              className="block w-full rounded-md border border-white/5 p-3 text-left text-sm text-fg-secondary hover:bg-white/5"
            >
              {ex}
            </button>
          ))}
        </div>
      )}

      {result?.kind === 'error' && (
        <div className="card border border-state-error/30 p-4">
          <p className="text-sm text-state-error">{result.detail}</p>
          {result.hints.map((h, i) => (
            <p key={i} className="mt-1 text-xs text-fg-secondary">• {h}</p>
          ))}
        </div>
      )}

      {result?.kind === 'copilot' && (
        <section className="card p-5">
          <div className="ai-marked whitespace-pre-wrap text-sm text-fg-secondary">
            {result.data.message}
          </div>
          {result.data.citations.length > 0 && (
            <div className="mt-4 border-t border-white/5 pt-3">
              <p className="text-xs uppercase tracking-wide text-fg-muted">Based on</p>
              <ul className="mt-1 space-y-1 text-xs text-fg-secondary">
                {result.data.citations.map((c, i) => (
                  <li key={i}>
                    {c.label}
                    {c.value ? ` — ${c.value}` : ''}
                  </li>
                ))}
              </ul>
            </div>
          )}
          {result.data.action_requests.length > 0 && (
            <div className="mt-4 space-y-2">
              {result.data.action_requests.map((a, i) => (
                <div
                  key={i}
                  className="flex items-center justify-between rounded-md bg-bg-overlay p-3"
                >
                  <span className="text-sm">{a.description}</span>
                  {/* Mutating actions always need a human to confirm. */}
                  <button className="btn-ghost text-xs">Confirm</button>
                </div>
              ))}
            </div>
          )}
          <p className="mt-3 text-[11px] text-fg-muted">
            Checked: {result.data.tools_called.join(', ')} · {result.data.took_ms} ms
          </p>
        </section>
      )}

      {result?.kind === 'search' && (
        <section className="space-y-4">
          <div className="card p-4">
            <p className="text-xs uppercase tracking-wide text-fg-muted">Understood as</p>
            <p className="mt-1 text-sm">{result.data.interpretation.text_en}</p>
            {result.data.interpretation.text_local && (
              <p className="mt-1 text-sm text-fg-secondary">
                {result.data.interpretation.text_local}
              </p>
            )}
            <p className="mt-2 text-xs text-fg-muted tabular-nums">
              {result.data.total} match{result.data.total === 1 ? '' : 'es'} ·{' '}
              {result.data.took_ms} ms
            </p>
          </div>

          {/* The most important element on the page. A system that silently
              returns incomplete results loses trust the first time someone
              notices the gap. */}
          {result.data.caveats.map((c, i) => (
            <p
              key={i}
              className="rounded-md border border-state-warn/30 bg-state-warn/10 p-3 text-xs text-state-warn"
            >
              ℹ {c}
            </p>
          ))}

          {result.data.results.length > 0 && (
            <div className="grid gap-3 sm:grid-cols-2">
              {result.data.results.map((r) => (
                <article key={r.track_id} className="card p-4">
                  <div className="flex justify-between">
                    <span className="font-medium">{r.channel_name ?? 'Camera'}</span>
                    <span className="text-xs text-fg-muted tabular-nums">
                      {Math.round(r.match_score * 100)}%
                    </span>
                  </div>
                  <p className="mt-1 text-xs text-fg-muted">{formatIST(r.occurred_at)}</p>
                  <p className="mt-2 text-xs text-fg-secondary">
                    {r.matched_on.join(' · ')}
                  </p>
                </article>
              ))}
            </div>
          )}
        </section>
      )}
    </main>
  );
}
