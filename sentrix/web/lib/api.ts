/**
 * SentriX AI API client.
 *
 * Tenancy is carried by the bearer token — there is no org_id in any path.
 * Errors arrive as RFC 9457 Problem Details and are surfaced with their
 * `hints`, because a security operator needs the next action, not a code.
 */

// Default to a same-origin relative path: nginx (production) and the Next
// rewrite in next.config.js (development) both forward /api/* to the control
// plane. A hardcoded localhost origin only ever works on the developer's own
// machine — it breaks the moment the dashboard is served from anywhere else.
// NEXT_PUBLIC_API_URL still overrides it for a genuinely split-origin deploy.
const API_URL = process.env.NEXT_PUBLIC_API_URL ?? '';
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
  org_id: string;
  site_id: string;
  edge_node_id?: string | null;
  display_name: string;
  kind: string;
  identity: {
    manufacturer?: string | null;
    model?: string | null;
    oem_lineage?: string | null;
    firmware?: string | null;
    serial?: string | null;
    mac?: string | null;
  };
  ip_address?: string | null;
  ports?: Record<string, number>;
  adapter?: {
    id: string;
    version: string;
    transport?: string | null;
    quirks: string[];
  } | null;
  capabilities?: { declared: string[]; effective: string[]; notes: string[] } | null;
  state: string;
  last_seen_at?: string | null;
  channel_count: number;
  cred_is_weak: boolean;
  compliance?: { status: string; note?: string | null } | null;
  storage?: Record<string, unknown> | null;
  installed_at?: string | null;
  warranty_expires?: string | null;
  location_note?: string | null;
  created_at: string;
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

export interface Incident {
  id: string;
  org_id: string;
  site_id: string;
  reference: string;
  title: string;
  summary?: string | null;
  severity: string;
  state: string;
  event_count: number;
  first_event_at: string;
  last_event_at: string;
  channels: string[];
  assignee_id?: string | null;
  acknowledged_at?: string | null;
  resolved_at?: string | null;
  resolution_note?: string | null;
  escalation_level: number;
  legal_hold: boolean;
  created_at: string;
}

export interface TimelineEntry {
  at: string;
  kind: 'event' | 'incident' | 'notification' | 'comment' | 'action' | 'resolution';
  title: string;
  detail?: string | null;
  actor_id?: string | null;
  ref_id?: string | null;
  meta?: Record<string, unknown> | null;
}

export interface IncidentEvent {
  id: string;
  channel_id: string;
  channel_name?: string | null;
  skill_id: string;
  occurred_at: string;
  severity: string;
  confidence: number;
  confidence_label?: string | null;
  object_class?: string | null;
  zone_name?: string | null;
  explanation?: string | null;
  media?: Record<string, unknown> | null;
}

export interface Notification {
  id: string;
  channel: string;
  title: string;
  body?: string | null;
  severity: string;
  deep_link?: string | null;
  thumb_url?: string | null;
  event_id?: string | null;
  incident_id?: string | null;
  /**
   * Real delivery state, including `provider_not_configured`. It is shown to
   * the operator rather than hidden: believing an alert went out when it did
   * not is worse than knowing it did not.
   */
  status: string;
  provider?: string | null;
  attempts: number;
  sent_at?: string | null;
  delivered_at?: string | null;
  read_at?: string | null;
  failed_reason?: string | null;
  created_at: string;
}

export interface Page<T> {
  data: T[];
  next_cursor?: string | null;
  has_more: boolean;
}

// ------------------------------------------------------- installer flow
/**
 * A camera found on the site network. Nothing here is confirmed until
 * credentials are tested — `manufacturer_guess` is exactly that, a guess from
 * a network fingerprint, and the UI must not present it as established fact.
 */
export interface DiscoveredDevice {
  ip: string;
  port: number;
  mac?: string | null;
  manufacturer_guess?: string | null;
  model_guess?: string | null;
  onvif_url?: string | null;
  open_ports: number[];
  confidence: number;
  suggested_adapter?: string | null;
  already_managed?: boolean;
  oem_lineage?: string | null;
  discovery_methods?: string[];
  requires_credentials?: boolean;
  evidence?: Record<string, unknown>;
}

export type DiscoveryStatus =
  | 'queued' | 'running' | 'completed' | 'failed' | 'cancelled';

export interface DiscoveryJob {
  job_id: string;
  site_id: string;
  status: DiscoveryStatus | string;
  started_at: string;
  finished_at?: string | null;
  updated_at?: string | null;
  scanned_hosts: number;
  found: DiscoveredDevice[];
  error?: string | null;
  note?: string | null;
  edge_node_id?: string | null;
  edge_node_name?: string | null;
  edge_node_online?: boolean;
  subnets?: string[];
  source?: string;
}

/** supported | unsupported | unknown. Never collapse unknown into unsupported. */
export type CapabilityState = 'supported' | 'unsupported' | 'unknown';

export interface CapabilityFeature {
  label: string;
  group: string;
  state: CapabilityState | string;
  source: string;
  note?: string | null;
  essential: boolean;
}

export interface CapabilityMatrix {
  features: Record<string, CapabilityFeature>;
  summary: { supported: number; unsupported: number; unknown: number; total: number };
  usable_for_ai: boolean;
  blocking_gaps: string[];
  quirks: string[];
  notes: string[];
  adapter_id?: string | null;
  probed_at?: string | null;
  /** False means nothing was tested. Every feature reads unknown. */
  probe_performed: boolean;
}

export interface BrandIdentity {
  brand_purchased?: string | null;
  brand_detected?: string | null;
  oem_lineage?: string | null;
  manufacturer?: string | null;
  model?: string | null;
  adapter_id?: string | null;
  identification_confidence?: number | null;
  identification_evidence?: Record<string, unknown>;
  brand_conflict: boolean;
  notes: string[];
}

export interface ProbedChannel {
  index: number;
  name: string;
  is_ptz?: boolean;
  has_audio?: boolean;
  main_stream?: { uri?: string } | null;
  sub_stream?: { uri?: string } | null;
}

export interface VerifyCredentialsResult {
  verified: boolean;
  ip_address: string;
  identity?: BrandIdentity | null;
  capabilities?: CapabilityMatrix | null;
  channels_found: number;
  channels: ProbedChannel[];
  errors: string[];
  message: string;
}

export interface OnboardResult {
  device_id: string;
  display_name: string;
  state: string;
  identity: BrandIdentity;
  capabilities: CapabilityMatrix;
  channels: Channel[];
  channels_created: number;
  billing_synced: boolean;
  credential_weak: boolean;
  warnings: string[];
}

export interface Channel {
  id: string;
  device_id: string;
  channel_index: number;
  display_name: string;
  zone_label?: string | null;
  building?: string | null;
  floor?: string | null;
  is_ptz: boolean;
  has_audio: boolean;
  ai_enabled: boolean;
  health_score?: number | null;
  last_frame_at?: string | null;
  main_stream?: Record<string, unknown> | null;
  sub_stream?: Record<string, unknown> | null;
}

export interface ConnectivityTest {
  device_id: string;
  reachable: boolean;
  checked_at: string;
  channels_tested: number;
  channels_ok: number;
  details: { channel_index?: number; name?: string; stream_available: boolean }[];
  message: string;
}

export interface HealthMetric {
  label: string;
  /** ok | warn | bad | unknown — unknown is "never measured", not a failure. */
  state: string;
  value?: unknown;
  unit?: string | null;
  detail?: string | null;
}

export interface DeviceHealth {
  device_id: string;
  display_name: string;
  state: string;
  /** null means genuinely unknown. Never render null as offline. */
  online: boolean | null;
  last_seen_at?: string | null;
  last_seen_human?: string | null;
  checked_at: string;
  source: string;
  metrics: Record<string, HealthMetric>;
  channels_total: number;
  channels_with_stream: number;
  notes: string[];
}

export interface EdgeNode {
  id: string;
  site_id: string;
  name: string;
  sku: string;
  is_online: boolean;
  last_heartbeat_at?: string | null;
  ai_channel_capacity: number;
  ai_channels_used: number;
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
    update: (id: string, payload: Record<string, unknown>) =>
      patch<Device>(`/devices/${id}`, payload),
    remove: (id: string) => del<{ ok: boolean }>(`/devices/${id}`),

    // ---- installer flow -------------------------------------------------
    /** Capability matrix. Tri-state; unknown is never a synonym for missing. */
    capabilities: (id: string) => get<CapabilityMatrix>(`/devices/${id}/capabilities`),
    /** Live stream test through the edge node, using stored credentials. */
    testConnectivity: (id: string) =>
      post<ConnectivityTest>(`/devices/${id}/test-connectivity`),
    /** Health assembled from stored observations only. */
    health: (id: string) => get<DeviceHealth>(`/devices/${id}/health`),
    /**
     * Test a login against a camera before anything is created. The password
     * is sent once, over TLS, and is never stored in the browser.
     */
    verifyCredentials: (payload: {
      site_id: string;
      ip_address: string;
      credentials: { username: string; password: string };
      ports?: Record<string, number>;
      node_id?: string;
    }) => post<VerifyCredentialsResult>('/devices/verify-credentials', payload),
    /**
     * The commit step. The backend re-probes through the edge node rather
     * than trusting anything this client says a camera can do, so the
     * frontend never duplicates device-creation logic.
     */
    onboard: (payload: {
      site_id: string;
      ip_address: string;
      credentials: { username: string; password: string };
      display_name?: string;
      purchased_brand?: string;
      ports?: Record<string, number>;
      node_id?: string;
      channel_indexes?: number[];
      enable_ai?: boolean;
      ownership_affirmed: boolean;
    }) => post<OnboardResult>('/devices/onboard', payload),
    channels: (params?: Record<string, string>) =>
      get<Page<Channel>>(`/channels${params ? `?${new URLSearchParams(params)}` : ''}`),
  },
  discovery: {
    /** Queue a scan on the site's edge node. Returns immediately with a job. */
    start: (
      siteId: string,
      payload: {
        ownership_affirmed: boolean;
        subnets?: string[];
        targets?: string[];
        use_ws_discovery?: boolean;
        port_scan?: boolean;
        probe_capabilities?: boolean;
        node_id?: string;
      },
    ) => post<{ job_id: string; poll_url: string }>(`/sites/${siteId}/edge-discovery`, payload),
    /** Poll a running job. Strictly tenant-scoped by the API. */
    job: (jobId: string) => get<DiscoveryJob>(`/discovery/${jobId}`),
    /** Recent scans for a site, newest first. */
    forSite: (siteId: string) => get<DiscoveryJob[]>(`/sites/${siteId}/discovery-jobs`),
  },
  edge: {
    nodes: () => get<EdgeNode[]>('/edge/nodes'),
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
  incidents: {
    list: (params?: Record<string, string>) =>
      get<Page<Incident>>(`/incidents${params ? `?${new URLSearchParams(params)}` : ''}`),
    get: (id: string) => get<Incident>(`/incidents/${id}`),
    timeline: (id: string) => get<TimelineEntry[]>(`/incidents/${id}/timeline`),
    events: (id: string) => get<IncidentEvent[]>(`/incidents/${id}/events`),
    update: (id: string, payload: Record<string, unknown>) =>
      patch<Incident>(`/incidents/${id}`, payload),
    acknowledge: (id: string) => patch<Incident>(`/incidents/${id}`, { state: 'acknowledged' }),
    investigate: (id: string) => patch<Incident>(`/incidents/${id}`, { state: 'investigating' }),
    resolve: (id: string, resolution_note?: string) =>
      patch<Incident>(`/incidents/${id}`, { state: 'resolved', resolution_note }),
    dismiss: (id: string, resolution_note?: string) =>
      patch<Incident>(`/incidents/${id}`, { state: 'false_positive', resolution_note }),
    assign: (id: string, assignee_id: string) =>
      patch<Incident>(`/incidents/${id}`, { assignee_id }),
  },
  notifications: {
    list: (params?: Record<string, string>) =>
      get<Page<Notification>>(`/notifications${params ? `?${new URLSearchParams(params)}` : ''}`),
    get: (id: string) => get<Notification>(`/notifications/${id}`),
    counts: () => get<{ unread: number; total: number }>('/notifications/counts'),
    markRead: (id: string) => post<Notification>(`/notifications/${id}/read`),
    markAllRead: () => post<{ updated: number }>('/notifications/read-all'),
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

/** Severity drives colour everywhere; keep one definition. */
export function severityColour(severity: string): string {
  return (
    {
      critical: 'text-state-crit',
      high: 'text-state-error',
      medium: 'text-state-warn',
      low: 'text-brand',
      info: 'text-fg-muted',
    }[severity] ?? 'text-fg-muted'
  );
}

export function severityBadge(severity: string): string {
  return (
    {
      critical: 'bg-state-crit/15 text-state-crit border-state-crit/30',
      high: 'bg-state-error/15 text-state-error border-state-error/30',
      medium: 'bg-state-warn/15 text-state-warn border-state-warn/30',
      low: 'bg-brand/15 text-brand border-brand/30',
      info: 'bg-fg-muted/10 text-fg-muted border-fg-muted/25',
    }[severity] ?? 'bg-fg-muted/10 text-fg-muted border-fg-muted/25'
  );
}

/**
 * Plain English for a delivery status. `provider_not_configured` is stated
 * outright: the operator must know the alert never left the building.
 */
export function deliveryLabel(status: string): string {
  return (
    {
      queued: 'Queued',
      sent: 'Sent',
      delivered: 'Delivered',
      failed: 'Failed',
      provider_not_configured: 'Not sent - no provider configured',
    }[status] ?? status
  );
}

export function stateLabel(state: string): string {
  return (
    {
      new: 'New',
      acknowledged: 'Acknowledged',
      investigating: 'Investigating',
      resolved: 'Resolved',
      false_positive: 'Dismissed',
      closed: 'Closed',
    }[state] ?? state
  );
}

/** Short relative time for list rows; absolute IST stays available on hover. */
export function timeAgo(iso: string): string {
  const secs = Math.floor((Date.now() - new Date(iso).getTime()) / 1000);
  if (secs < 60) return 'just now';
  if (secs < 3600) return `${Math.floor(secs / 60)}m ago`;
  if (secs < 86400) return `${Math.floor(secs / 3600)}h ago`;
  return `${Math.floor(secs / 86400)}d ago`;
}
