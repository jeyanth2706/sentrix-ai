/**
 * SentriX AI API client.
 *
 * Tenancy is carried by the bearer token — there is no org_id in any path.
 * Errors arrive as RFC 9457 Problem Details and are surfaced with their
 * `hints`, because a security operator needs the next action, not a code.
 */

const API_URL = process.env.NEXT_PUBLIC_API_URL ?? 'http://localhost:8000';
const V1 = `${API_URL}/api/v1`;

export interface Problem {
  type: string;
  title: string;
  status: number;
  code: string;
  detail: string;
  request_id?: string;
  hints?: string[];
  errors?: { field: string; message: string }[];
}

export class ApiError extends Error {
  constructor(
    public readonly problem: Problem,
    public readonly status: number,
  ) {
    super(problem.detail || problem.title);
    this.name = 'ApiError';
  }

  /** Actionable guidance for the operator, not just a failure message. */
  get guidance(): string[] {
    return this.problem.hints ?? [];
  }
}

// ---------------------------------------------------------------- tokens
const ACCESS = 'sentrix.access';
const REFRESH = 'sentrix.refresh';

export const tokens = {
  get access() {
    return typeof window === 'undefined' ? null : localStorage.getItem(ACCESS);
  },
  get refresh() {
    return typeof window === 'undefined' ? null : localStorage.getItem(REFRESH);
  },
  set(access: string, refresh: string) {
    localStorage.setItem(ACCESS, access);
    localStorage.setItem(REFRESH, refresh);
  },
  clear() {
    localStorage.removeItem(ACCESS);
    localStorage.removeItem(REFRESH);
  },
};

let refreshing: Promise<boolean> | null = null;

async function refreshTokens(): Promise<boolean> {
  const rt = tokens.refresh;
  if (!rt) return false;
  // Single-flight: concurrent 401s must not each burn a refresh token, or
  // reuse-detection will revoke the whole family and sign the user out.
  refreshing ??= (async () => {
    try {
      const res = await fetch(`${V1}/auth/refresh`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ refresh_token: rt }),
      });
      if (!res.ok) {
        tokens.clear();
        return false;
      }
      const data = await res.json();
      tokens.set(data.access_token, data.refresh_token);
      return true;
    } finally {
      refreshing = null;
    }
  })();
  return refreshing;
}

async function request<T>(
  path: string,
  init: RequestInit = {},
  retry = true,
): Promise<T> {
  const headers = new Headers(init.headers);
  headers.set('Content-Type', 'application/json');
  const at = tokens.access;
  if (at) headers.set('Authorization', `Bearer ${at}`);
  if (init.method && init.method !== 'GET') {
    headers.set('Idempotency-Key', crypto.randomUUID());
  }

  const res = await fetch(`${V1}${path}`, { ...init, headers });

  if (res.status === 401 && retry && tokens.refresh) {
    if (await refreshTokens()) return request<T>(path, init, false);
  }

  if (!res.ok) {
    let problem: Problem;
    try {
      problem = await res.json();
    } catch {
      problem = {
        type: 'about:blank',
        title: res.statusText,
        status: res.status,
        code: 'UNKNOWN',
        detail: `Request failed with ${res.status}`,
      };
    }
    throw new ApiError(problem, res.status);
  }

  return res.status === 204 ? (undefined as T) : ((await res.json()) as T);
}

const get = <T>(p: string) => request<T>(p);
const post = <T>(p: string, body?: unknown) =>
  request<T>(p, { method: 'POST', body: body ? JSON.stringify(body) : undefined });
const patch = <T>(p: string, body: unknown) =>
  request<T>(p, { method: 'PATCH', body: JSON.stringify(body) });
const put = <T>(p: string, body: unknown) =>
  request<T>(p, { method: 'PUT', body: JSON.stringify(body) });
const del = <T>(p: string) => request<T>(p, { method: 'DELETE' });

// ----------------------------------------------------------------- types
export interface HealthScore {
  score: number;
  grade: string;
  components?: Record<string, number>;
  weakest_component?: string | null;
  updated_at?: string | null;
}

export interface Site {
  id: string;
  name: string;
  code?: string | null;
  vertical?: string | null;
  deployment_mode: string;
  languages: string[];
  counts: { devices: number; channels_connected: number; channels_ai: number };
  health?: HealthScore | null;
  created_at: string;
}

export interface Device {
  id: string;
  site_id: string;
  display_name: string;
  kind: string;
  identity: {
    manufacturer?: string | null;
    model?: string | null;
    oem_lineage?: string | null;
    firmware?: string | null;
  };
  ip_address?: string | null;
  adapter?: { id: string; version: string; quirks: string[] } | null;
  capabilities?: { declared: string[]; effective: string[]; notes: string[] } | null;
  state: string;
  last_seen_at?: string | null;
  channel_count: number;
  cred_is_weak: boolean;
  compliance?: { status: string; note?: string | null } | null;
}

export interface DailyBrief {
  headline: string;
  site_count: number;
  overnight_events: number;
  critical_events: number;
  devices_offline: number;
  predictions_open: number;
  attention_items: {
    kind: string;
    severity: string;
    title: string;
    detail: string;
    device_id?: string;
  }[];
  /** "Nothing unusual happened" is as valuable as an alert. */
  reassurance?: string | null;
}

export interface SearchResponse {
  interpretation: {
    text_en: string;
    text_local?: string | null;
    parsed: Record<string, unknown>;
  };
  results: {
    track_id: string;
    channel_id: string;
    channel_name?: string | null;
    occurred_at: string;
    match_score: number;
    matched_on: string[];
    object_class: string;
    thumb_url?: string | null;
    clip_url?: string | null;
  }[];
  aggregate_result?: Record<string, unknown> | null;
  /** What the search could NOT evaluate. Never hide this. */
  caveats: string[];
  total: number;
  took_ms: number;
}

export interface CopilotResponse {
  conversation_id: string;
  message: string;
  citations: { kind: string; label: string; value?: string | null }[];
  tools_called: string[];
  action_requests: {
    action: string;
    description: string;
    resource_type: string;
    resource_id: string;
    risk: string;
  }[];
  took_ms: number;
}

export interface CompliancePosture {
  score: number;
  grade: string;
  sites_with_notice: number;
  sites_total: number;
  weak_credential_devices: number;
  admin_users_without_mfa: number;
  overdue_data_requests: number;
  gated_skills_enabled: number;
  training_optin: boolean;
  cross_border_enabled: boolean;
  data_region: string;
  gaps: string[];
  next_actions: string[];
  dpdp_deadline: string;
  days_to_deadline: number;
}

export interface Diagnostic {
  device_id: string;
  device_name: string;
  symptom: string;
  duration_human?: string | null;
  checks: { name: string; passed: boolean; detail: string }[];
  probable_causes: { cause: string; confidence: string; evidence: string }[];
  recommended_actions: string[];
  correlated_devices: string[];
}

export interface Page<T> {
  data: T[];
  next_cursor?: string | null;
  has_more: boolean;
}

// ------------------------------------------------------------------- api
export const api = {
  auth: {
    login: (email: string, password: string) =>
      post<{ access_token: string; refresh_token: string; mfa_required: boolean }>(
        '/auth/login',
        { email, password },
      ),
    register: (payload: Record<string, unknown>) =>
      post<{ access_token: string; refresh_token: string }>('/auth/register', payload),
    requestOtp: (phone: string) => post<{ ok: boolean; message: string }>('/auth/otp/request', { phone }),
    verifyOtp: (phone: string, code: string) =>
      post<{ access_token: string; refresh_token: string }>('/auth/otp/verify', { phone, code }),
    me: () => get<Record<string, unknown>>('/auth/me'),
    logout: (refresh_token: string) => post('/auth/logout', { refresh_token }),
  },
  sites: {
    list: () => get<Page<Site>>('/sites'),
    get: (id: string) => get<Site>(`/sites/${id}`),
    create: (payload: Record<string, unknown>) => post<Site>('/sites', payload),
    health: (id: string) => get<HealthScore>(`/sites/${id}/health`),
    topology: (id: string) => get<Record<string, unknown>>(`/sites/${id}/topology`),
  },
  devices: {
    list: (params?: Record<string, string>) =>
      get<Page<Device>>(`/devices${params ? `?${new URLSearchParams(params)}` : ''}`),
    get: (id: string) => get<Device>(`/devices/${id}`),
    probe: (id: string) => post<Record<string, unknown>>(`/devices/${id}/probe`),
    diagnose: (id: string) => get<Diagnostic>(`/devices/${id}/diagnose`),
    reboot: (id: string) => post<{ ok: boolean; message: string }>(`/devices/${id}/reboot`),
    autoConfigure: (payload: Record<string, unknown>) =>
      post<Record<string, unknown>>('/devices/auto-configure', payload),
    adapters: () => get<{ count: number; adapters: unknown[]; guarantee: string }>('/adapters'),
    compatibility: (manufacturer?: string) =>
      get<unknown[]>(`/compatibility${manufacturer ? `?manufacturer=${manufacturer}` : ''}`),
  },
  ai: {
    skills: (params?: Record<string, string>) =>
      get<unknown[]>(`/skills${params ? `?${new URLSearchParams(params)}` : ''}`),
    search: (query: string, language?: string) =>
      post<SearchResponse>('/search/natural', { query, language }),
    copilot: (message: string, language?: string) =>
      post<CopilotResponse>('/copilot/messages', { message, language }),
    brief: () => get<DailyBrief>('/copilot/brief'),
    events: (params?: Record<string, string>) =>
      get<Page<unknown>>(`/events${params ? `?${new URLSearchParams(params)}` : ''}`),
    feedback: (eventId: string, verdict: string, reason?: string) =>
      post(`/events/${eventId}/feedback`, { verdict, reason }),
    simulate: (channelId: string, skillId: string, config: unknown) =>
      post<Record<string, unknown>>(
        `/channels/${channelId}/skills/${skillId}/simulate`,
        { config, hours: 48 },
      ),
    setSkill: (channelId: string, skillId: string, payload: unknown) =>
      put(`/channels/${channelId}/skills/${skillId}`, payload),
  },
  billing: {
    plans: () => get<unknown[]>('/billing/plans'),
    subscription: () => get<unknown[]>('/billing/subscription'),
    usage: () => get<Record<string, unknown>>('/billing/usage'),
    estimate: () => get<Record<string, unknown>>('/billing/estimate'),
    invoices: () => get<unknown[]>('/billing/invoices'),
    generateInvoice: () => post<Record<string, unknown>>('/billing/invoices/generate'),
    paymentIntent: (payload: Record<string, unknown>) =>
      post<Record<string, unknown>>('/billing/payments/intent', payload),
  },
  compliance: {
    posture: () => get<CompliancePosture>('/compliance/posture'),
    signage: (siteId: string, languages?: string[]) =>
      post<Record<string, unknown>>('/compliance/signage', {
        site_id: siteId,
        languages,
        size: 'A4',
      }),
    retention: () => get<unknown[]>('/compliance/retention'),
    setRetention: (payload: Record<string, unknown>) => put('/compliance/retention', payload),
    audit: (params?: Record<string, string>) =>
      get<unknown[]>(`/compliance/audit${params ? `?${new URLSearchParams(params)}` : ''}`),
    verifyAudit: () =>
      post<{ verified: boolean; entries_checked: number; message: string }>(
        '/compliance/audit/verify',
      ),
  },
  partner: {
    fleet: () => get<Record<string, unknown>>('/partner/fleet'),
    tiers: () => get<Record<string, unknown>>('/partner/tiers'),
    tickets: () => get<unknown[]>('/partner/tickets'),
    amc: () => get<unknown[]>('/partner/amc'),
  },
};

// -------------------------------------------------------------- helpers
/** Indian numbering: 1,23,456 rather than 123,456. */
export function formatIndian(n: number): string {
  return new Intl.NumberFormat('en-IN').format(n);
}

export function formatRupees(n: number): string {
  return new Intl.NumberFormat('en-IN', {
    style: 'currency',
    currency: 'INR',
    maximumFractionDigits: 2,
  }).format(n);
}

/** Timestamps are stored UTC and always displayed IST with the label shown. */
export function formatIST(iso: string): string {
  return new Date(iso).toLocaleString('en-IN', {
    timeZone: 'Asia/Kolkata',
    day: '2-digit',
    month: 'short',
    hour: '2-digit',
    minute: '2-digit',
    hour12: true,
  }) + ' IST';
}

/** Never show a raw confidence score to a non-technical operator. */
export function confidenceLabel(c: number): string {
  if (c >= 0.9) return 'very likely';
  if (c >= 0.75) return 'likely';
  if (c >= 0.6) return 'possible';
  return 'uncertain';
}

export function gradeColour(grade: string): string {
  return (
    { A: 'text-state-ok', B: 'text-brand', C: 'text-state-warn',
      D: 'text-state-error', F: 'text-state-crit' }[grade] ?? 'text-fg-muted'
  );
}
