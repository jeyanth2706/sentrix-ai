# Android Installer — API Contract

**Status:** API contract only. **The Android app has not been built or compiled**
as part of this milestone — see [Build status](#build-status).

This document is the complete backend contract for the installer's *Add Camera*
flow. Every screen below is driven entirely by data returned from these
endpoints.

> **Design rule — no device intelligence in the app.**
> The Android client must contain **no brand-specific logic**: no vendor name
> lists, no per-brand RTSP URL templates, no port assumptions, no "if Hikvision
> then…" branches. Brand identification, OEM lineage, adapter selection,
> capability discovery and stream URLs are all resolved by the edge node and the
> cloud API. The app renders what it is told. When a new camera brand is
> supported, the app must not need a release.

---

## 1. Flow → endpoint map

| # | Screen | Call | Method |
|---|--------|------|--------|
| 1 | Add Camera → Select Site | `/api/v1/sites` | `GET` |
| 2 | Discover | `/api/v1/sites/{site_id}/edge-discovery` | `POST` |
| 3 | Nearby devices (progress) | `/api/v1/discovery/{job_id}` | `GET` (poll) |
| 4 | Identify brand / OEM | *(from job payload — no extra call)* | — |
| 5 | Show capabilities | `/api/v1/devices/verify-credentials` | `POST` |
| 6 | Credentials + Test connection | `/api/v1/devices/verify-credentials` | `POST` |
| 7 | Select channels + Enable AI | *(from verify response)* | — |
| 8 | Finish | `/api/v1/devices/onboard` | `POST` |
| 9 | Post-install check | `/api/v1/devices/{device_id}/test-connectivity` | `POST` |
| — | Re-inspect later | `/api/v1/devices/{device_id}/capabilities` | `GET` |
| — | Device health | `/api/v1/devices/{device_id}/health` | `GET` |
| — | Recent jobs | `/api/v1/sites/{site_id}/discovery-jobs` | `GET` |

All endpoints require `Authorization: Bearer <access_token>` and are
tenant-scoped by the token's organisation. Every response is scoped to the
caller's org; a resource belonging to another organisation returns the standard
error envelope and never reveals that the id exists.

**Error envelope** (RFC 7807, flat):

```json
{ "type": "...", "title": "...", "status": 409, "code": "conflict",
  "detail": "...", "request_id": "..." }
```

---

## 2. Select Site

```
GET /api/v1/sites
```

Returns a `Page` envelope: `{ "data": [...], "next_cursor": null, "has_more": false }`.
Use `data[].id` as `site_id` throughout the flow.

---

## 3. Discover

Discovery runs **on the edge node**, not in the cloud — the cloud cannot reach
the customer's private network. The call queues a command and returns
immediately.

```
POST /api/v1/sites/{site_id}/edge-discovery
```

```json
{
  "node_id": null,
  "subnets": ["192.168.1.0/24"],
  "targets": null,
  "use_ws_discovery": true,
  "port_scan": true,
  "probe_capabilities": false,
  "ownership_affirmed": true
}
```

| Field | Notes |
|-------|-------|
| `node_id` | Optional. Omit and the API picks a reachable node for the site. |
| `subnets` | Optional. Omit to let the node scan its own interfaces. |
| `targets` | Optional explicit IPs/hostnames, for a camera the installer already knows. |
| `use_ws_discovery` | ONVIF WS-Discovery multicast. |
| `port_scan` | Probe common camera ports on each host. |
| `probe_capabilities` | Leave `false` here; real probing needs credentials. |
| `ownership_affirmed` | **Required `true`.** The installer must confirm the customer owns this network. Surface this as an explicit checkbox — do not hardcode it. |

**`202 Accepted`**

```json
{ "job_id": "…", "status": "queued" }
```

If the site has no reachable edge node the call fails with a `409`; show the
message and stop. Do not fall back to scanning from the phone.

---

## 4. Poll progress

```
GET /api/v1/discovery/{job_id}
```

```json
{
  "job_id": "…", "site_id": "…", "source": "edge",
  "status": "running",
  "started_at": "…", "finished_at": null, "updated_at": "…",
  "scanned_hosts": 128,
  "found": [ /* DiscoveredDevice */ ],
  "error": null
}
```

`status` ∈ `queued` · `running` · `completed` · `failed`. Poll every 2 s;
`found` grows as the node reports in. Stop on `completed`/`failed`. Job state is
stored in shared state with a 1 hour TTL and survives an API restart, so polling
is safe across reconnects.

### DiscoveredDevice

```json
{
  "ip": "192.168.1.64",
  "port": 80,
  "mac": "44:47:CC:11:22:33",
  "hostname": null,
  "manufacturer_guess": "Hikvision",
  "model_guess": "DS-2CD1043G0-I",
  "firmware": null,
  "serial": null,
  "onvif_url": "http://192.168.1.64/onvif/device_service",
  "open_ports": [80, 554, 8000],
  "confidence": 0.75,
  "suggested_adapter": "hikvision",
  "oem_lineage": null,
  "channels_found": null,
  "capabilities": null,
  "requires_credentials": true,
  "discovery_methods": ["ws_discovery", "port_scan"],
  "evidence": { "device_reported": "Hikvision" },
  "already_managed": false,
  "device_id": null
}
```

**Rendering rules**

* `already_managed: true` → show as already onboarded, disable selection, link to
  `device_id`.
* `capabilities: null` means **not yet investigated** — render "Not checked yet",
  never "Unsupported".
* `confidence` is 0–1. Below ~0.5, present the brand as a guess.
* An open port is **not** a supported feature. Never derive capability from
  `open_ports`.

---

## 5. Identify brand / OEM

No extra call — `manufacturer_guess`, `oem_lineage`, `suggested_adapter`,
`confidence` and `evidence` come from the discovery payload, and the richer
`BrandIdentityOut` arrives with credential verification.

### BrandIdentityOut

```json
{
  "brand_purchased": "Godrej",
  "brand_detected": "Hikvision",
  "oem_lineage": "Hikvision",
  "manufacturer": "Godrej",
  "model": "DS-2CD1043G0-I",
  "adapter_id": "hikvision",
  "identification_confidence": 0.95,
  "identification_evidence": { "device_reported": "Hikvision" },
  "brand_conflict": true,
  "notes": ["Sold as Godrej; manufactured by Hikvision."]
}
```

**The customer's brand is never overwritten.** If the installer entered
`purchased_brand: "Godrej"` and the hardware reports Hikvision, both are kept
and `brand_conflict` is `true`. Display it as *"Godrej (made by Hikvision)"* —
do not "correct" the installer.

---

## 6. Credentials → verify → capabilities

One call performs: connect with credentials → identify → probe → enumerate
channels. It is the *Test connection* button.

```
POST /api/v1/devices/verify-credentials
```

```json
{
  "site_id": "…",
  "ip_address": "192.168.1.64",
  "credentials": { "username": "admin", "password": "…" },
  "ports": { "http": 80, "rtsp": 554 },
  "node_id": null
}
```

**`200 OK`**

```json
{
  "verified": true,
  "ip_address": "192.168.1.64",
  "identity": { /* BrandIdentityOut */ },
  "capabilities": { /* CapabilityMatrixOut */ },
  "channels_found": 4,
  "channels": [ { "index": 0, "name": "Channel 1", "is_ptz": false, "has_audio": false } ],
  "errors": [],
  "message": "Connected. 4 channels found."
}
```

* `verified` is inferred from **positive evidence** — the device actually
  answered. The absence of an error is never treated as success.
* `verified: false` with `errors: ["edge_timeout"]` means the node did not
  answer in time; offer retry, do not report bad credentials.
* Credentials are sent over TLS, encrypted at rest with AES-256-GCM under a
  tenant-derived key, and are **never** returned by any endpoint or written to
  any log. The app must not cache the password after onboarding completes.

### CapabilityMatrixOut

```json
{
  "features": {
    "live_stream": { "label": "Live stream", "group": "video",
                     "state": "supported", "source": "probe",
                     "note": null, "essential": true }
  },
  "summary": { "supported": 7, "unsupported": 2, "unknown": 9, "total": 18 },
  "usable_for_ai": true,
  "blocking_gaps": [],
  "quirks": [], "notes": [],
  "adapter_id": "hikvision",
  "probed_at": "…",
  "probe_performed": true
}
```

`state` is tri-state — **`supported` · `unsupported` · `unknown`** — and the UI
must render three distinct states:

| State | Meaning | Suggested UI |
|-------|---------|--------------|
| `supported` | Proven by a real probe | ✅ green |
| `unsupported` | Probed and refused | ⛔ grey, disabled |
| `unknown` | Not proven either way | ❓ amber, "Not verified" |

**Never collapse `unknown` into `unsupported`.** A camera whose PTZ was not
probed is not a fixed camera. Iterate `features` generically and group by
`group` — do not hardcode the 18 feature keys; the set can grow server-side.

`usable_for_ai: false` with a non-empty `blocking_gaps` means AI cannot run;
disable the *Enable AI* toggle and show the gap list as the reason.

---

## 7. Select channels + Enable AI

Rendered from the `channels` array returned by verification. The installer picks
a subset; the indexes chosen become `channel_indexes` in the next call. Omit the
field to onboard every channel.

---

## 8. Finish — onboard

```
POST /api/v1/devices/onboard
```

```json
{
  "site_id": "…",
  "ip_address": "192.168.1.64",
  "credentials": { "username": "admin", "password": "…" },
  "display_name": "Shop Floor Camera",
  "purchased_brand": "Godrej",
  "ports": { "http": 80, "rtsp": 554 },
  "node_id": null,
  "channel_indexes": [0, 1],
  "enable_ai": true,
  "ownership_affirmed": true
}
```

**`201 Created`** returns the created device, its channels, the resolved identity
and the capability matrix.

Server-side this single call re-probes through the edge, creates the device,
creates the selected channels, records an audit entry and syncs the billing
meter. It is the only creation path; there is no partial-success state for the
app to reconcile.

* `409 Conflict` — a device with that IP already exists at the site.
* `422` — `ownership_affirmed` was not `true`, or a selected channel index does
  not exist.

Devices that answered nothing during probing are still created, but in
`degraded` state — surface that rather than implying a healthy install.

---

## 9. Post-install verification

```
POST /api/v1/devices/{device_id}/test-connectivity
```

```json
{
  "device_id": "…", "reachable": true, "checked_at": "…",
  "channels_tested": 2, "channels_ok": 2,
  "details": [ { "channel_index": 0, "stream_available": true } ],
  "message": "2 of 2 channels streaming."
}
```

Requires the device to have a bound edge node and stored credentials. Updates
device state to `active` / `degraded` / `offline`.

```
GET /api/v1/devices/{device_id}/capabilities
```

Returns the stored `CapabilityMatrixOut`. If the device was never probed, every
feature comes back `unknown` — the endpoint never fabricates `unsupported`.

```
GET /api/v1/devices/{device_id}/health
```

Added in milestone 3. Health assembled from stored observations only — edge
telemetry, the owning node's heartbeat and the device record. Nothing is
synthesised.

### DeviceHealthOut

```json
{
  "device_id": "…",
  "display_name": "Front Gate",
  "state": "active",
  "online": true,
  "last_seen_at": "2026-08-13T09:14:00Z",
  "last_seen_human": "2m",
  "checked_at": "2026-08-13T09:16:00Z",
  "source": "telemetry",
  "channels_total": 4,
  "channels_with_stream": 3,
  "metrics": {
    "reachability": { "label": "Connection", "state": "ok", "value": true,
                      "unit": null, "detail": "Reported reachable 2m ago." },
    "latency":      { "label": "Network latency", "state": "unknown", "value": null,
                      "unit": null, "detail": "This device does not report round-trip latency." }
  },
  "notes": []
}
```

Two client rules, both load-bearing:

* **`online` is nullable.** `null` means the platform genuinely does not know —
  usually the site's edge node is not checked in. Render it as "Status unknown",
  never as offline; the appliance being quiet is not a camera fault.
* **`metrics[*].state == "unknown"` means never measured.** Render it as "Not
  reported", never as `0`. A zero latency reading and an absent one look
  identical on screen and mean opposite things.

Metric `state` is one of `ok`, `warn`, `bad`, `unknown`. Keys present today:
`reachability`, `monitored_by`, `latency`, `packet_loss`, `storage`,
`recording`, `channels`. Treat the map as open — render unknown keys from their
server-supplied `label`.

---

## 10. Client implementation notes

* **Retrofit** — extend the existing `data/api/SentrixApi.kt`; DTOs live
  alongside it. Reuse `AuthInterceptor` / `TokenAuthenticator`; do not add a
  second HTTP stack.
* **Polling** — `GET /discovery/{job_id}` every 2 s with a ceiling (~5 min);
  jobs expire after 1 h.
* **Offline** — the flow requires connectivity end to end. Queue nothing in
  `PendingAction`; a half-onboarded camera is worse than a retry.
* **Strings** — capability `label`s are server-supplied English. Localise via
  the stable feature **key** in `res/values-*/strings.xml`, falling back to the
  server label for keys the app does not know.
* **No mock data.** Screens render only real API responses; empty states must
  say so rather than showing sample cameras.

---

## Build status

**BLOCKED — not compiled, not verified.**

`sentrix/android/` contains the Kotlin/Compose sources but **no Gradle wrapper**,
and this environment has **no JDK, no Android SDK and no Gradle installation**.
No `assembleDebug`, no lint and no unit-test run was performed, and no claim is
made about whether the module compiles. Only this contract is delivered.

To unblock: install JDK 17 + Android SDK (API 34), add the Gradle wrapper to
`sentrix/android/`, then `./gradlew :app:assembleDebug`.
