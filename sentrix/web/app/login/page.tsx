'use client';

import { useState } from 'react';
import { useRouter } from 'next/navigation';
import { api, tokens, ApiError } from '@/lib/api';

/** Mobile-first: OTP is the primary path in India, password the fallback. */
export default function LoginPage() {
  const router = useRouter();
  const [mode, setMode] = useState<'otp' | 'password'>('otp');
  const [phone, setPhone] = useState('');
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [code, setCode] = useState('');
  const [sent, setSent] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [hints, setHints] = useState<string[]>([]);
  const [busy, setBusy] = useState(false);

  async function run(fn: () => Promise<void>) {
    setBusy(true); setError(null); setHints([]);
    try { await fn(); }
    catch (e) {
      if (e instanceof ApiError) { setError(e.problem.detail); setHints(e.guidance); }
      else setError('Something went wrong. Please try again.');
    }
    finally { setBusy(false); }
  }

  return (
    <main className="flex min-h-screen items-center justify-center p-6">
      <div className="card w-full max-w-sm p-6">
        <h1 className="text-xl font-semibold">SentriX AI</h1>
        <p className="mt-1 text-sm text-fg-muted">
          The intelligence layer for the CCTV you already own.
        </p>

        <div className="mt-6 flex gap-2 text-sm">
          <button onClick={() => setMode('otp')}
            className={`btn ${mode === 'otp' ? 'btn-primary' : 'btn-ghost'} flex-1`}>
            Mobile OTP
          </button>
          <button onClick={() => setMode('password')}
            className={`btn ${mode === 'password' ? 'btn-primary' : 'btn-ghost'} flex-1`}>
            Password
          </button>
        </div>

        {mode === 'otp' ? (
          <div className="mt-6 space-y-3">
            <input
              value={phone} onChange={(e) => setPhone(e.target.value)}
              placeholder="+91 98765 43210" inputMode="tel"
              className="tap w-full rounded-md bg-bg-overlay px-3 text-sm outline-none focus:ring-1 focus:ring-brand"
            />
            {sent && (
              <input
                value={code} onChange={(e) => setCode(e.target.value)}
                placeholder="6-digit code" inputMode="numeric" maxLength={6}
                className="tap w-full rounded-md bg-bg-overlay px-3 text-sm tracking-[0.5em] outline-none focus:ring-1 focus:ring-brand"
              />
            )}
            <button
              className="btn-primary w-full" disabled={busy}
              onClick={() => run(async () => {
                if (!sent) { await api.auth.requestOtp(phone); setSent(true); }
                else {
                  const t = await api.auth.verifyOtp(phone, code);
                  tokens.set(t.access_token, t.refresh_token);
                  router.push('/dashboard');
                }
              })}
            >
              {busy ? 'Please wait…' : sent ? 'Verify and sign in' : 'Send code'}
            </button>
          </div>
        ) : (
          <div className="mt-6 space-y-3">
            <input
              value={email} onChange={(e) => setEmail(e.target.value)}
              placeholder="you@company.in" type="email" autoComplete="username"
              className="tap w-full rounded-md bg-bg-overlay px-3 text-sm outline-none focus:ring-1 focus:ring-brand"
            />
            <input
              value={password} onChange={(e) => setPassword(e.target.value)}
              placeholder="Password" type="password" autoComplete="current-password"
              className="tap w-full rounded-md bg-bg-overlay px-3 text-sm outline-none focus:ring-1 focus:ring-brand"
            />
            <button
              className="btn-primary w-full" disabled={busy}
              onClick={() => run(async () => {
                const t = await api.auth.login(email, password);
                tokens.set(t.access_token, t.refresh_token);
                router.push('/dashboard');
              })}
            >
              {busy ? 'Signing in…' : 'Sign in'}
            </button>
          </div>
        )}

        {error && (
          <div className="mt-4 rounded-md border border-state-error/30 bg-state-error/10 p-3">
            <p className="text-sm text-state-error">{error}</p>
            {hints.length > 0 && (
              <ul className="mt-2 space-y-1 text-xs text-fg-secondary">
                {hints.map((h, i) => <li key={i}>• {h}</li>)}
              </ul>
            )}
          </div>
        )}

        <p className="mt-6 text-center text-xs text-fg-muted">
          A product of Gridvane AI Solutions · gridvane.in
        </p>
      </div>
    </main>
  );
}
