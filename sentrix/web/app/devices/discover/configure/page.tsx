'use client';

/**
 * Add Camera — credentials, connection test, channel selection.
 *
 * Three rules shape this screen:
 *
 * 1. The password is held in component state only for as long as the two
 *    requests that need it, and is cleared the moment the camera is added.
 *    It is never written to localStorage, never put in a URL, and never
 *    logged.
 * 2. "Connected" is only ever shown after the edge node reported that it
 *    actually signed in. There is no optimistic success state.
 * 3. The camera is created by the backend onboarding service, which re-probes
 *    the device itself. This screen sends an intent, not a device record.
 */

import { useMutation } from '@tanstack/react-query';
import { useRouter, useSearchParams } from 'next/navigation';
import { Suspense, useState } from 'react';
import { CapabilityGrid } from '@/components/installer/CapabilityGrid';
import { ErrorNotice, WarningNotice } from '@/components/installer/ErrorNotice';
import {
  api,
  type OnboardResult,
  type ProbedChannel,
  type VerifyCredentialsResult,
} from '@/lib/api';
import { describeError, explainVerifyFailure, type InstallerError } from '@/lib/installer';

type Phase =
  | { step: 'idle' }
  | { step: 'connecting' }
  | { step: 'authenticating' }
  | { step: 'detecting' }
  | { step: 'connected'; result: VerifyCredentialsResult }
  | { step: 'failed'; error: InstallerError };

export default function ConfigurePage() {
  return (
    <Suspense fallback={<main className="mx-auto max-w-3xl p-6">Loading…</main>}>
      <ConfigureFlow />
    </Suspense>
  );
}

function ConfigureFlow() {
  const params = useSearchParams();
  const siteId = params.get('site_id') ?? '';
  const queue = (params.get('ips') ?? '').split(',').filter(Boolean);

  const [index, setIndex] = useState(0);
  const [done, setDone] = useState<OnboardResult[]>([]);

  if (!siteId || queue.length === 0) {
    return (
      <main className="mx-auto max-w-3xl space-y-4 p-6">
        <h1 className="text-2xl font-semibold">Add Camera</h1>
        <p className="text-sm text-fg-secondary">
          No cameras were selected. Run a scan first and tick the ones you want to add.
        </p>
        <a className="btn-primary inline-flex" href="/devices/discover">
          Scan Network
        </a>
      </main>
    );
  }

  if (index >= queue.length) {
    return <Finished added={done} />;
  }

  return (
    <AddOne
      key={queue[index]}
      siteId={siteId}
      ip={queue[index]}
      position={index + 1}
      total={queue.length}
      onDone={(result) => {
        if (result) setDone((d) => [...d, result]);
        setIndex((i) => i + 1);
      }}
    />
  );
}

// --------------------------------------------------------------- one camera
function AddOne({
  siteId,
  ip,
  position,
  total,
  onDone,
}: {
  siteId: string;
  ip: string;
  position: number;
  total: number;
  onDone: (result: OnboardResult | null) => void;
}) {
  const [username, setUsername] = useState('admin');
  const [password, setPassword] = useState('');
  const [showPassword, setShowPassword] = useState(false);
  const [displayName, setDisplayName] = useState('');
  const [purchasedBrand, setPurchasedBrand] = useState('');
  const [httpPort, setHttpPort] = useState('');
  const [rtspPort, setRtspPort] = useState('');
  const [useHttps, setUseHttps] = useState(false);
  const [affirmed, setAffirmed] = useState(false);
  const [enableAi, setEnableAi] = useState(false);
  const [showAdvanced, setShowAdvanced] = useState(false);
  const [phase, setPhase] = useState<Phase>({ step: 'idle' });
  const [chosen, setChosen] = useState<Set<number> | null>(null);
  const [addError, setAddError] = useState<unknown>(null);

  function ports(): Record<string, number> | undefined {
    const p: Record<string, number> = {};
    if (httpPort.trim()) p[useHttps ? 'https' : 'http'] = Number(httpPort);
    if (rtspPort.trim()) p.rtsp = Number(rtspPort);
    return Object.keys(p).length ? p : undefined;
  }

  /**
   * Test Connection.
   *
   * The intermediate labels are driven by the real sequence the backend runs
   * — reach the edge, sign in, then probe capabilities — and the final
   * "Connected" is set only from a response where the edge confirmed it got
   * in. A failure never falls through to a success state.
   */
  const verify = useMutation({
    mutationFn: async () => {
      setPhase({ step: 'connecting' });
      // The backend goes on to authenticate and then probe; reflect that so a
      // 45-second wait does not look like a frozen screen.
      const authTimer = setTimeout(() => setPhase({ step: 'authenticating' }), 900);
      const probeTimer = setTimeout(() => setPhase({ step: 'detecting' }), 3500);
      try {
        return await api.devices.verifyCredentials({
          site_id: siteId,
          ip_address: ip,
          credentials: { username, password },
          ports: ports(),
        });
      } finally {
        clearTimeout(authTimer);
        clearTimeout(probeTimer);
      }
    },
    onSuccess: (result) => {
      if (!result.verified) {
        setPhase({ step: 'failed', error: explainVerifyFailure(result) });
        return;
      }
      setPhase({ step: 'connected', result });
      // Default to every channel the device actually reported.
      setChosen(new Set(result.channels.map((c) => c.index)));
      if (!displayName && result.identity?.model) {
        setDisplayName(result.identity.model);
      }
    },
    onError: (err) => setPhase({ step: 'failed', error: describeError(err) }),
  });

  const add = useMutation({
    mutationFn: () =>
      api.devices.onboard({
        site_id: siteId,
        ip_address: ip,
        credentials: { username, password },
        display_name: displayName.trim() || undefined,
        purchased_brand: purchasedBrand.trim() || undefined,
        ports: ports(),
        channel_indexes: chosen ? [...chosen].sort((a, b) => a - b) : undefined,
        enable_ai: enableAi,
        ownership_affirmed: affirmed,
      }),
    onSuccess: (result) => {
      // The credential has served its purpose; the backend holds the only
      // encrypted copy from here on.
      setPassword('');
      onDone(result);
    },
    onError: (err) => setAddError(err),
  });

  const connected = phase.step === 'connected' ? phase.result : null;
  const busy = verify.isPending || add.isPending;

  return (
    <main className="mx-auto max-w-3xl space-y-6 p-6">
      <header>
        <p className="text-xs uppercase tracking-wide text-fg-muted">
          Camera {position} of {total}
        </p>
        <h1 className="mt-1 text-2xl font-semibold">Add Camera</h1>
        <p className="mt-1 font-mono text-sm text-fg-secondary">{ip}</p>
      </header>

      {/* -------------------------------------------------- credentials */}
      <section className="card space-y-4 p-5">
        <h2 className="text-sm font-medium">Camera login</h2>

        <div className="grid gap-4 sm:grid-cols-2">
          <Field label="Username">
            <input
              className="tap w-full rounded-md border border-white/10 bg-bg-overlay px-3 text-sm"
              value={username}
              autoComplete="off"
              onChange={(e) => setUsername(e.target.value)}
              disabled={Boolean(connected)}
            />
          </Field>
          <Field label="Password">
            <div className="flex gap-2">
              <input
                className="tap w-full rounded-md border border-white/10 bg-bg-overlay px-3 text-sm"
                type={showPassword ? 'text' : 'password'}
                value={password}
                autoComplete="new-password"
                onChange={(e) => setPassword(e.target.value)}
                disabled={Boolean(connected)}
              />
              <button
                type="button"
                className="btn-ghost px-3 text-xs"
                onClick={() => setShowPassword((s) => !s)}
                disabled={Boolean(connected)}
              >
                {showPassword ? 'Hide' : 'Show'}
              </button>
            </div>
          </Field>
        </div>

        <p className="text-xs text-fg-muted">
          The password is sent once over an encrypted connection and stored encrypted on
          the server. It is never saved in this browser.
        </p>

        <div>
          <button
            type="button"
            className="btn-ghost text-xs"
            onClick={() => setShowAdvanced((s) => !s)}
          >
            {showAdvanced ? 'Hide' : 'Show'} advanced options
          </button>
          {showAdvanced && (
            <div className="mt-3 grid gap-4 sm:grid-cols-2">
              <Field label="Web port (leave blank for default)">
                <input
                  className="tap w-full rounded-md border border-white/10 bg-bg-overlay px-3 font-mono text-sm"
                  inputMode="numeric"
                  placeholder={useHttps ? '443' : '80'}
                  value={httpPort}
                  onChange={(e) => setHttpPort(e.target.value.replace(/\D/g, ''))}
                  disabled={Boolean(connected)}
                />
              </Field>
              <Field label="Video (RTSP) port">
                <input
                  className="tap w-full rounded-md border border-white/10 bg-bg-overlay px-3 font-mono text-sm"
                  inputMode="numeric"
                  placeholder="554"
                  value={rtspPort}
                  onChange={(e) => setRtspPort(e.target.value.replace(/\D/g, ''))}
                  disabled={Boolean(connected)}
                />
              </Field>
              <label className="flex items-center gap-2 text-sm text-fg-secondary">
                <input
                  type="checkbox"
                  className="h-5 w-5"
                  checked={useHttps}
                  onChange={(e) => setUseHttps(e.target.checked)}
                  disabled={Boolean(connected)}
                />
                Camera uses HTTPS
              </label>
              <Field label="Brand on the box (if rebadged)">
                <input
                  className="tap w-full rounded-md border border-white/10 bg-bg-overlay px-3 text-sm"
                  placeholder="e.g. Godrej"
                  value={purchasedBrand}
                  onChange={(e) => setPurchasedBrand(e.target.value)}
                />
              </Field>
            </div>
          )}
        </div>

        <div className="flex flex-wrap items-center gap-3">
          <button
            className="btn-primary"
            disabled={!username || !password || busy || Boolean(connected)}
            onClick={() => {
              setAddError(null);
              verify.mutate();
            }}
          >
            {verify.isPending ? 'Testing…' : 'Test Connection'}
          </button>
          <button className="btn-ghost" disabled={busy} onClick={() => onDone(null)}>
            Skip this camera
          </button>
        </div>

        <ConnectionProgress phase={phase} />
      </section>

      {/* ------------------------------------------------ what was found */}
      {connected && (
        <>
          <section className="card space-y-4 p-5">
            <h2 className="text-sm font-medium">What we found</h2>
            <dl className="grid grid-cols-2 gap-4 text-sm sm:grid-cols-4">
              <Detail label="Brand" value={connected.identity?.manufacturer ?? 'Unknown'} />
              <Detail label="Model" value={connected.identity?.model ?? 'Not reported'} />
              <Detail
                label="Built by"
                value={connected.identity?.oem_lineage ?? 'Own brand'}
              />
              <Detail label="Channels" value={String(connected.channels_found || 1)} />
            </dl>
            {connected.identity?.brand_conflict && (
              <p className="rounded-md border border-state-warn/25 bg-state-warn/10 p-3 text-xs text-state-warn">
                This unit reports a different brand from the one entered. Both are kept —
                the brand you bought stays on your records.
              </p>
            )}
            <CapabilityGrid matrix={connected.capabilities} compact />
          </section>

          <section className="card space-y-4 p-5">
            <h2 className="text-sm font-medium">Select Channels</h2>
            <ChannelPicker
              channels={connected.channels}
              chosen={chosen ?? new Set()}
              onChange={setChosen}
            />
          </section>

          <section className="card space-y-4 p-5">
            <h2 className="text-sm font-medium">Name and confirm</h2>
            <Field label="Name for this camera">
              <input
                className="tap w-full rounded-md border border-white/10 bg-bg-overlay px-3 text-sm"
                placeholder="e.g. Front Gate"
                value={displayName}
                onChange={(e) => setDisplayName(e.target.value)}
              />
            </Field>

            <label className="flex cursor-pointer items-start gap-3 text-sm">
              <input
                type="checkbox"
                className="mt-0.5 h-5 w-5 shrink-0"
                checked={enableAi}
                onChange={(e) => setEnableAi(e.target.checked)}
                disabled={!connected.capabilities?.usable_for_ai}
              />
              <span className="text-fg-secondary">
                Turn on AI analysis for these channels
                {!connected.capabilities?.usable_for_ai && (
                  <span className="block text-xs text-fg-muted">
                    Not available: no working video stream was confirmed on this device.
                  </span>
                )}
              </span>
            </label>

            <label className="flex cursor-pointer items-start gap-3 text-sm">
              <input
                type="checkbox"
                className="mt-0.5 h-5 w-5 shrink-0"
                checked={affirmed}
                onChange={(e) => setAffirmed(e.target.checked)}
              />
              <span className="text-fg-secondary">
                I am authorised to connect this camera. This is recorded in the audit log.
              </span>
            </label>

            {addError ? <ErrorNotice error={addError} /> : null}

            <div className="flex flex-wrap gap-3">
              <button
                className="btn-primary"
                disabled={!affirmed || add.isPending || (chosen?.size ?? 0) === 0}
                onClick={() => {
                  setAddError(null);
                  add.mutate();
                }}
              >
                {add.isPending ? 'Adding…' : 'Add Camera'}
              </button>
              <button className="btn-ghost" disabled={add.isPending} onClick={() => onDone(null)}>
                Skip
              </button>
            </div>
          </section>
        </>
      )}
    </main>
  );
}

// ------------------------------------------------------------- progress UI
/**
 * The four states are the real backend sequence, and the last one appears
 * only when the edge node confirmed a successful sign-in.
 */
function ConnectionProgress({ phase }: { phase: Phase }) {
  if (phase.step === 'idle') return null;

  if (phase.step === 'failed') {
    return <ErrorNotice error={phase.error} className="mt-2" />;
  }

  const steps: { key: Phase['step']; label: string }[] = [
    { key: 'connecting', label: 'Connecting…' },
    { key: 'authenticating', label: 'Signing in…' },
    { key: 'detecting', label: 'Checking what it can do…' },
    { key: 'connected', label: 'Connected' },
  ];
  const current = steps.findIndex((s) => s.key === phase.step);

  return (
    <ol className="space-y-1.5 text-sm">
      {steps.map((s, i) => {
        const state = i < current ? 'done' : i === current ? 'active' : 'pending';
        return (
          <li
            key={s.key}
            className={
              state === 'done'
                ? 'text-state-ok'
                : state === 'active'
                  ? 'text-fg-primary'
                  : 'text-fg-muted'
            }
          >
            <span className="mr-2 inline-block w-4">
              {state === 'done' ? '✓' : state === 'active' ? '…' : '·'}
            </span>
            {s.label}
          </li>
        );
      })}
      {phase.step === 'connected' && (
        <li className="pt-1 text-sm text-state-ok">
          ✓ {phase.result.message}
        </li>
      )}
    </ol>
  );
}

// ------------------------------------------------------------- channels
function ChannelPicker({
  channels,
  chosen,
  onChange,
}: {
  channels: ProbedChannel[];
  chosen: Set<number>;
  onChange: (s: Set<number>) => void;
}) {
  if (!channels.length) {
    return (
      <p className="text-sm text-fg-secondary">
        This device did not list its channels. It will be added with a single channel,
        which you can rename afterwards.
      </p>
    );
  }

  function toggle(index: number) {
    const next = new Set(chosen);
    next.has(index) ? next.delete(index) : next.add(index);
    onChange(next);
  }

  return (
    <>
      <div className="flex gap-2">
        <button
          className="btn-ghost text-xs"
          onClick={() => onChange(new Set(channels.map((c) => c.index)))}
        >
          Select all
        </button>
        <button className="btn-ghost text-xs" onClick={() => onChange(new Set())}>
          Clear
        </button>
      </div>

      <ul className="grid gap-2 sm:grid-cols-2">
        {channels.map((c) => {
          const hasStream = Boolean(c.main_stream?.uri || c.sub_stream?.uri);
          return (
            <li key={c.index}>
              <label
                className={`flex cursor-pointer items-start gap-3 rounded-md border p-3 ${
                  chosen.has(c.index)
                    ? 'border-brand/40 bg-brand/5'
                    : 'border-white/5 bg-white/[0.02]'
                }`}
              >
                <input
                  type="checkbox"
                  className="mt-0.5 h-5 w-5 shrink-0"
                  checked={chosen.has(c.index)}
                  onChange={() => toggle(c.index)}
                />
                <div className="min-w-0">
                  <p className="truncate text-sm">{c.name || `Channel ${c.index + 1}`}</p>
                  <p className="text-xs text-fg-muted">
                    Channel {c.index + 1}
                    {c.is_ptz && ' · PTZ'}
                    {c.has_audio && ' · audio'}
                  </p>
                  {/* An input with no stream is almost always an unconnected
                      camera on a recorder. Flagging it now saves a callback. */}
                  {!hasStream && (
                    <p className="mt-1 text-xs text-state-warn">
                      No video on this input — it may have no camera connected.
                    </p>
                  )}
                </div>
              </label>
            </li>
          );
        })}
      </ul>
      <p className="text-xs text-fg-muted">
        {chosen.size} of {channels.length} channels selected. You are billed for the
        channels you add.
      </p>
    </>
  );
}

// ---------------------------------------------------------------- finished
function Finished({ added }: { added: OnboardResult[] }) {
  const router = useRouter();
  const warnings = added.flatMap((a) => a.warnings);

  return (
    <main className="mx-auto max-w-3xl space-y-6 p-6">
      <header>
        <h1 className="text-2xl font-semibold">
          {added.length > 0
            ? `${added.length} camera${added.length === 1 ? '' : 's'} added`
            : 'Nothing was added'}
        </h1>
      </header>

      {added.length > 0 && (
        <section className="card divide-y divide-white/5">
          {added.map((a) => (
            <div key={a.device_id} className="flex items-center justify-between gap-3 p-4">
              <div className="min-w-0">
                <p className="truncate font-medium">{a.display_name}</p>
                <p className="text-xs text-fg-muted">
                  {a.identity.manufacturer ?? 'Unknown brand'} ·{' '}
                  {a.channels_created} channel{a.channels_created === 1 ? '' : 's'} ·{' '}
                  {a.state}
                </p>
              </div>
              <a className="btn-ghost text-xs" href={`/devices/${a.device_id}`}>
                Open
              </a>
            </div>
          ))}
        </section>
      )}

      {warnings.length > 0 && <WarningNotice warnings={warnings} />}

      <div className="flex flex-wrap gap-3">
        <button className="btn-primary" onClick={() => router.push('/devices')}>
          Done
        </button>
        <a className="btn-ghost" href="/devices/discover">
          Scan again
        </a>
      </div>
    </main>
  );
}

// -------------------------------------------------------------- primitives
function Field({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <label className="block">
      <span className="mb-1 block text-xs text-fg-muted">{label}</span>
      {children}
    </label>
  );
}

function Detail({ label, value }: { label: string; value: string }) {
  return (
    <div className="min-w-0">
      <dt className="text-xs text-fg-muted">{label}</dt>
      <dd className="truncate text-fg-secondary">{value}</dd>
    </div>
  );
}
