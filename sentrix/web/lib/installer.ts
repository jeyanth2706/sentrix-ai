/**
 * Installer-facing language and error handling.
 *
 * The audience is a CCTV installer on a ladder with a phone in one hand, not
 * a network engineer. Everything here exists to turn platform vocabulary
 * ("adapter", "ONVIF probe", "capability matrix") into words that survive
 * being read aloud in a shop in Coimbatore — while never overstating what the
 * system actually verified.
 */

import { ApiError, type CapabilityMatrix, type DiscoveredDevice } from '@/lib/api';

// ------------------------------------------------------------ terminology
/**
 * Customer-facing brand vs the OEM that actually built the unit.
 *
 * Indian retail is full of rebadged hardware: a "Godrej" NVR is a Hikvision
 * unit, a "CP Plus" dome is a Dahua. Both facts matter — the customer bought
 * a Godrej and will keep calling it that, but the installer needs to know
 * which app and which default password to try.
 */
export function brandLine(d: {
  manufacturer_guess?: string | null;
  oem_lineage?: string | null;
}): { brand: string; madeBy: string | null } {
  const brand = d.manufacturer_guess?.trim() || 'Unknown brand';
  const oem = d.oem_lineage?.trim() || null;
  const madeBy = oem && oem.toLowerCase() !== brand.toLowerCase() ? oem : null;
  return { brand, madeBy };
}

/** How a device is likely to be connected, in words rather than port numbers. */
export function protocolLabel(d: DiscoveredDevice): string {
  const ports = d.open_ports ?? [];
  const parts: string[] = [];
  if (d.onvif_url || ports.includes(80) || ports.includes(8000)) parts.push('ONVIF');
  if (ports.includes(554)) parts.push('RTSP');
  if (ports.includes(37777)) parts.push('Dahua');
  if (ports.includes(34567)) parts.push('XMeye');
  return parts.length ? parts.join(' · ') : 'Not detected yet';
}

/**
 * Confidence as a word, not a decimal.
 *
 * A discovery confidence is a fingerprint match, never a verified identity —
 * the wording deliberately stops short of asserting the brand is confirmed.
 */
export function matchLabel(confidence: number): { text: string; tone: string } {
  if (confidence >= 0.85) return { text: 'Strong match', tone: 'text-state-ok' };
  if (confidence >= 0.6) return { text: 'Likely match', tone: 'text-brand' };
  if (confidence >= 0.35) return { text: 'Possible match', tone: 'text-state-warn' };
  return { text: 'Not identified', tone: 'text-fg-muted' };
}

/** Plain wording for a scan's state. */
export function scanStatusLabel(status: string): string {
  return (
    {
      queued: 'Waiting for the site box',
      running: 'Scanning the network',
      completed: 'Scan finished',
      failed: 'Scan failed',
      cancelled: 'Scan cancelled',
    }[status] ?? status
  );
}

export function isScanFinished(status: string): boolean {
  return ['completed', 'failed', 'cancelled'].includes(status);
}

// ------------------------------------------------------------ capabilities
export const CAPABILITY_STATE_LABEL: Record<string, string> = {
  supported: 'Works',
  unsupported: 'Not available',
  unknown: 'Not tested',
};

/**
 * The label for one feature cell.
 *
 * `unknown` covers two genuinely different situations and an installer
 * standing on a ladder needs to tell them apart:
 *
 *  - nothing was ever asked (`source: 'not_probed'` / `'declared'`)  → "Not tested"
 *  - the check ran and produced no usable answer (`'inconclusive'`)  → "No answer"
 *
 * The second is a reason to retry or check the network; the first is not.
 * Neither is ever allowed to read as "Not available", which is reserved for a
 * device that actually refused the request.
 */
export function capabilityLabel(state: string, source?: string | null): string {
  if (state === 'unknown' && source === 'inconclusive') return 'No answer';
  return CAPABILITY_STATE_LABEL[state] ?? state;
}

/**
 * Tri-state styling. `unknown` is deliberately neutral grey, never the red
 * used for `unsupported`: an untested feature and a missing one are different
 * facts, and only one of them is worth arguing with a customer about.
 */
export function capabilityTone(state: string): string {
  return (
    {
      supported: 'text-state-ok',
      unsupported: 'text-state-error',
      unknown: 'text-fg-muted',
    }[state] ?? 'text-fg-muted'
  );
}

export function capabilityBadge(state: string): string {
  return (
    {
      supported: 'bg-state-ok/15 text-state-ok border-state-ok/30',
      unsupported: 'bg-state-error/15 text-state-error border-state-error/30',
      unknown: 'bg-white/5 text-fg-muted border-white/10',
    }[state] ?? 'bg-white/5 text-fg-muted border-white/10'
  );
}

/**
 * One sentence summarising a capability matrix.
 *
 * When nothing was probed the summary says so outright rather than reporting
 * "0 of 18 features supported", which reads as a broken camera.
 */
export function capabilitySummary(m: CapabilityMatrix | null | undefined): string {
  if (!m) return 'Capabilities have not been checked yet.';
  if (!m.probe_performed) {
    return 'This device has not been tested yet, so nothing is known about what it supports.';
  }
  const { supported, unknown, total } = m.summary;
  const tail = unknown > 0 ? `, ${unknown} could not be tested` : '';
  return `${supported} of ${total} features confirmed working${tail}.`;
}

// --------------------------------------------------------- health wording
export function healthTone(state: string): string {
  return (
    {
      ok: 'text-state-ok',
      warn: 'text-state-warn',
      bad: 'text-state-error',
      unknown: 'text-fg-muted',
    }[state] ?? 'text-fg-muted'
  );
}

/**
 * Connection state in three values, not two.
 *
 * `null` means the platform genuinely does not know — usually because the
 * site box is offline. Showing that as "Offline" would blame the camera for
 * the appliance's outage.
 */
export function onlineLabel(online: boolean | null): { text: string; tone: string } {
  if (online === true) return { text: 'Online', tone: 'text-state-ok' };
  if (online === false) return { text: 'Offline', tone: 'text-state-error' };
  return { text: 'Status unknown', tone: 'text-fg-muted' };
}

// ------------------------------------------------------------ error copy
export interface InstallerError {
  title: string;
  detail: string;
  hints: string[];
  /** True when retrying the same action could plausibly work. */
  retryable: boolean;
}

/**
 * Turn an API failure into something an installer can act on.
 *
 * The API already returns RFC 9457 problem details with a human `detail` and
 * actionable `hints`; the rule here is to surface those rather than replace
 * them. A generic "Something went wrong" is only ever used when the API told
 * us nothing at all — for example a dropped connection.
 */
export function describeError(err: unknown): InstallerError {
  if (err instanceof ApiError) {
    const p = err.problem;
    const known = KNOWN_CODES[p.code];
    return {
      title: known?.title ?? p.title ?? 'That did not work',
      detail: p.detail || known?.detail || 'The server rejected this request.',
      hints: p.hints?.length ? p.hints : (known?.hints ?? []),
      retryable: known?.retryable ?? p.status >= 500,
    };
  }
  if (err instanceof TypeError) {
    // fetch() rejects with TypeError when the network itself failed.
    return {
      title: 'Cannot reach SentriX',
      detail:
        'The dashboard could not contact the server. This is an internet problem at your end, not a camera problem.',
      hints: ['Check this device’s internet connection, then try again.'],
      retryable: true,
    };
  }
  return {
    title: 'That did not work',
    detail: err instanceof Error ? err.message : 'An unexpected error occurred.',
    hints: [],
    retryable: true,
  };
}

/**
 * Fallback copy per error code, used only when the API omits detail/hints.
 * These are the failures that actually happen on an Indian install job.
 */
const KNOWN_CODES: Record<
  string,
  { title: string; detail: string; hints: string[]; retryable: boolean }
> = {
  DEVICE_UNREACHABLE: {
    title: 'Camera did not answer',
    detail: 'Nothing responded at that address from the site network.',
    hints: [
      'Check the camera has power and its network light is on.',
      'Confirm the IP address is still correct — DHCP may have changed it.',
    ],
    retryable: true,
  },
  CONFLICT: {
    title: 'Already added',
    detail: 'A camera with this address is already on this site.',
    hints: ['Open the existing camera instead of adding it a second time.'],
    retryable: false,
  },
  VALIDATION_FAILED: {
    title: 'Check the details',
    detail: 'Something in the form was not accepted.',
    hints: [],
    retryable: false,
  },
  FORBIDDEN: {
    title: 'You do not have permission',
    detail: 'Your account cannot add or change cameras on this site.',
    hints: ['Ask the account owner to give you the installer role for this site.'],
    retryable: false,
  },
  NOT_FOUND: {
    title: 'Not found',
    detail: 'This item no longer exists, or belongs to another account.',
    hints: [],
    retryable: false,
  },
  RATE_LIMITED: {
    title: 'Too many attempts',
    detail: 'Slow down — too many requests were sent in a short time.',
    hints: ['Wait a minute before trying again.'],
    retryable: true,
  },
  CAPABILITY_UNSUPPORTED: {
    title: 'This camera cannot do that',
    detail: 'The device does not support the action that was requested.',
    hints: [],
    retryable: false,
  },
};

/**
 * Explain why a credential test failed, using only what the edge reported.
 *
 * `verified: false` with no error list means the device answered but refused
 * the login; that is a materially different message from "we never reached
 * it", and installers waste hours when the two are conflated.
 */
export function explainVerifyFailure(result: {
  verified: boolean;
  errors: string[];
  message: string;
}): InstallerError {
  const errs = result.errors ?? [];
  const has = (needle: string) => errs.some((e) => e.toLowerCase().includes(needle));

  if (has('edge_timeout')) {
    return {
      title: 'Site box did not reply in time',
      detail: result.message,
      hints: [
        'The SentriX box at the site is between check-ins. Try again in a few seconds.',
        'This is not a camera fault.',
      ],
      retryable: true,
    };
  }
  if (has('401') || has('unauthor') || has('auth') || has('credential')) {
    return {
      title: 'Wrong username or password',
      detail: 'The camera answered but rejected this login.',
      hints: [
        'Factory passwords are often changed at handover — ask the site for the current one.',
        'Some recorders lock an account after repeated failures. Wait a few minutes before retrying.',
      ],
      retryable: true,
    };
  }
  if (has('timeout') || has('timed out') || has('unreachable') || has('connection')) {
    return {
      title: 'Camera did not answer',
      detail: 'Nothing responded at that address from the site network.',
      hints: [
        'Check power and the network cable.',
        'Confirm the camera is on the same network as the SentriX box.',
      ],
      retryable: true,
    };
  }
  if (has('onvif')) {
    return {
      title: 'ONVIF is not available on this camera',
      detail: 'The camera answered but did not respond to ONVIF.',
      hints: [
        'Enable ONVIF in the camera’s own settings — it ships disabled on many models.',
        'If ONVIF cannot be enabled, SentriX can still connect over RTSP with reduced features.',
      ],
      retryable: true,
    };
  }
  if (has('rtsp')) {
    return {
      title: 'Video stream not available',
      detail: 'The camera was reached, but no video stream could be opened.',
      hints: [
        'Check whether RTSP is switched on in the camera’s settings.',
        'Some recorders need the channel to be licensed before it will stream.',
      ],
      retryable: true,
    };
  }
  if (!result.verified) {
    return {
      title: 'Could not sign in',
      detail: result.message,
      hints: [
        'Double-check the username and password.',
        'If the camera uses a non-standard port, set it under Advanced.',
      ],
      retryable: true,
    };
  }
  return { title: 'Connected', detail: result.message, hints: [], retryable: false };
}
