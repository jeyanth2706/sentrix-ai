# Milestone 3 — Installer Experience + Real Device Onboarding

**Commit:** `3740313` on `arena/019ff745-sentrix-ai` (pushed)
**Base:** `4844598` (milestone 2)
**Date:** 13 August 2026

---

## 1. Files created

| Path | Purpose |
|------|---------|
| `services/api/app/services/device_health.py` | `DeviceHealthService` — health from stored observations, liveness reconciliation |
| `services/api/app/workers/device_health.py` | Reconciliation worker (plain asyncio entrypoint, same shape as metering) |
| `services/api/tests/test_nvr_channels.py` | 15 tests — NVR/DVR channel enumeration |
| `services/api/tests/test_device_health.py` | 22 tests — health state and reconciliation |
| `services/api/tests/test_installer_api.py` | 19 tests — installer API, tenancy, permissions |
| `web/lib/installer.ts` | Installer terminology, tri-state capability styling, error mapping |
| `web/components/installer/CapabilityGrid.tsx` | Tri-state capability display |
| `web/components/installer/ErrorNotice.tsx` | RFC 9457 problem-detail rendering |
| `web/app/devices/discover/page.tsx` | Scan Network screen |
| `web/app/devices/discover/configure/page.tsx` | Credentials → Test Connection → Channels → Add |
| `web/app/devices/[id]/page.tsx` | Device detail |
| `web/app/devices/[id]/edit/page.tsx` | Edit device |
| `web/app/sites/[id]/devices/page.tsx` | Cameras at one site |

## 2. Files modified

| Path | Change |
|------|--------|
| `app/adapters/onvif.py` | **Channel enumeration fix**; `_video_source_token()`, `_group_by_source()` |
| `app/adapters/base.py` | New quirk `ONVIF_NO_VIDEO_SOURCE_TOKEN` |
| `app/api/v1/endpoints/devices.py` | `GET /devices/{id}/health` |
| `app/schemas/device.py` | `HealthMetricOut`, `DeviceHealthOut` |
| `infra/k8s/40-cronjobs.yaml` | `device-health` CronJob (every 5 min) |
| `docs/ANDROID_INSTALLER_API.md` | Health endpoint documented; contract otherwise unchanged |
| `web/lib/api.ts` | Installer types + `discovery`/`edge` clients; `Device` aligned with `DeviceOut` |
| `web/app/devices/page.tsx` | "Scan Network" wording, links to detail page |

## 3. Routes added

| Route | Rendering |
|-------|-----------|
| `/devices/discover` | static |
| `/devices/discover/configure` | static |
| `/devices/[id]` | dynamic |
| `/devices/[id]/edit` | dynamic |
| `/sites/[id]/devices` | dynamic |

`next build`: **16 routes** (was 12).

`/devices/discover/configure` is nested under `discover` so it cannot shadow
the `/devices/[id]` dynamic segment.

## 4. UI screens

1. **Scan Network** — site select, edge-node status stated up front, ownership
   affirmation, optional subnets, async job polled every 2 s, results stream in
   during the scan, per-device IP / MAC / brand / OEM / protocol / open ports /
   match strength, `already_managed` greyed out, multi-select → Configure.
2. **Add Camera** — username / password / optional ports / HTTPS / purchased
   brand; Test Connection with Connecting → Signing in → Checking what it can
   do → Connected; identity and capability display; channel checkboxes with
   name, PTZ, audio and a "no video on this input" flag; name, AI opt-in
   (disabled when `usable_for_ai` is false), ownership affirmation, Add Camera.
   Multi-camera queue with per-camera skip, then a summary screen.
3. **Device detail** — brand/OEM/model/IP/state/last seen/serial/MAC/firmware/
   site/driver/transport/added; health panel; full capability matrix; channel
   list; Test Connection, Refresh Capabilities, Scan Network, Edit, Remove.
4. **Site devices** — per-visit view with edge-node banner and estate counters.

## 5. API changes

**One endpoint added.** `GET /api/v1/devices/{device_id}/health` →
`DeviceHealthOut`, gated on `DEVICE_READ`, tenant-scoped. OpenAPI paths
107 → 108. No endpoint was changed or removed; no request schema was altered.

## 6. NVR/DVR channel fix (item 12)

**Investigation.** Resolving `enumerate_channels` across all 29 adapters:

| Implementation | Adapters | Status |
|---|---|---|
| `HikvisionAdapter` (ISAPI `InputProxy/channels`) | 4 | already correct |
| `DahuaAdapter` (CGI `MaxRemoteInputChannels`) | 3 | already correct |
| `RtspAdapter` (explicit `channels=` count) | 1 | correct by construction |
| **`OnvifAdapter`** | **21** | **defective** |

**The defect.** `OnvifAdapter.enumerate_channels` read `profiles[0]`, treated
`profiles[1]` as its substream, and returned a single `ChannelInfo`. An NVR
publishes one media profile *per input per stream quality*, so a 16-channel
recorder answering `GetProfiles` with 32 profiles was onboarded as one camera.
`_load_profiles` never read `VideoSourceConfiguration` at all — the field that
distinguishes the inputs was parsed away.

**The correction.** One method, in the ONVIF base class that 21 adapters
inherit. Profiles now carry their video source token; `enumerate_channels`
groups by it and emits one channel per physical input, ordered numerically so
ch10 sorts after ch9. Consequences handled:

- Single-sensor cameras have one source group → still exactly one channel.
- Firmware omitting the binding raises `ONVIF_NO_VIDEO_SOURCE_TOKEN` and
  returns one channel — the ambiguity is surfaced through the existing quirk
  architecture rather than guessed at.
- A `GetStreamUri` failure on one input no longer aborts enumeration; that
  channel is returned streamless and visibly so.

**No adapter was rewritten, no vendor SDK added, no UDAL rewrite.** Verified
by reverting the grouping in place: 5 of the 15 new tests fail against the old
behaviour and all 15 pass against the fix.

## 7. Health worker changes (item 13)

**Investigation.** `HealthService` scores *sites* and diagnoses devices on
demand; `DeviceTelemetry` stores per-device time series; `EdgeNode` carries
`last_heartbeat_at`/`is_online`; `Device.state` was written only by edge
telemetry ingest, manual probe, or connectivity test. Nothing aged a device
out of `ACTIVE`, so a camera whose edge node went quiet stayed green
indefinitely next to a stale "last seen".

**Implementation.** `DeviceHealthService` reads stored observations only —
it never contacts a camera, because that path already exists through the edge
node and duplicating it would create a second device-communication channel.

- `for_device()` → reachability, monitored-by, latency, packet loss, storage,
  recording, channel availability. Metrics never measured read `unknown` with
  a reason; `online` is `bool | None`.
- `reconcile_device()` marks a device `OFFLINE` after 15 minutes without any
  observation — **only** when its edge node is currently checked in, so one
  WAN blip cannot fire a false "camera down" for every camera at a site. It
  never brings a device back online on its own, and never touches
  decommissioned or mid-onboarding devices.
- Worker: `python -m app.workers.device_health`, CronJob every 5 minutes,
  identical shape to metering / retention / predictions. **No new worker
  framework, no schema change, no migration.**

## 8. Security tests (item 15)

| Property | Test |
|---|---|
| Another tenant's discovery job is 404, contents not leaked | `test_discovery_job_of_another_tenant_is_not_found` |
| Another tenant's site job list refused | `test_job_listing_is_scoped_to_the_callers_site` |
| Another tenant's device capabilities 404 | `test_capabilities_of_another_tenants_device_are_not_served` |
| Another tenant's device health 404 | `test_health_endpoint_is_tenant_scoped` |
| Another tenant's connectivity test 404 | `test_connectivity_test_is_tenant_scoped` |
| Another tenant's devices absent from listings | `test_another_tenants_devices_never_appear_in_a_listing` |
| Viewer cannot onboard or scan | `test_a_viewer_cannot_onboard_a_camera` |
| Viewer cannot delete | `test_a_viewer_cannot_delete_a_camera` |
| Installer role *is* permitted (not a blanket denial) | `test_an_installer_role_can_reach_the_onboarding_surface` |
| Password never echoed in a response | `test_credential_check_without_an_edge_node_is_refused_not_faked`, `test_offline_edge_node_is_reported_as_an_edge_problem` |
| Ciphertext never in a listing | `test_device_list_never_includes_credential_material` |

## 9. Test results

```
pytest -q            220 passed, 2 skipped, exit 0
```

| Suite | Count |
|---|---|
| Baseline (milestone 2) | 164 (unchanged, none removed or weakened) |
| `test_nvr_channels.py` | 15 |
| `test_device_health.py` | 22 |
| `test_installer_api.py` | 19 |
| **New total** | **56** |

## 10. Build and verification results

| Check | Command | Result |
|---|---|---|
| Python tests | `pytest -q` | **220 passed, 2 skipped**, exit 0 |
| Lint (API) | `ruff check app tests` | clean |
| Lint (edge) | `ruff check agent` | clean |
| TypeScript | `npx tsc --noEmit` | exit 0 |
| Next.js build | `npx next build` | exit 0, **16 routes** |
| Migrations | `alembic heads` | single head `d4e92a6b7c15` |
| Migration round-trip | `upgrade head` → `downgrade base` | both exit 0 |
| Adapters | registry introspection | **29 adapters, 0 SDK-dependent** |
| k8s manifests | `scripts/check_manifests.py` | **21 resources valid** |
| Edge modules | `py_compile` on all `agent/*.py` | clean |
| OpenAPI | `app.openapi()` | 108 paths |
| Live smoke | uvicorn + `next dev`, real HTTP | see §11 |
| Android | — | **BLOCKED** (§13) |

## 11. Live smoke test

API and dashboard were actually started and exercised over HTTP:

- All four new routes returned **HTTP 200** and rendered installer copy.
- Scan with no edge node → **409** with
  `detail: "This site has no edge node, so there is nothing on the camera
  network that can run a scan."` plus two hints. This is what the UI shows —
  not a generic error.
- `verify-credentials` with no edge node → refused; **the submitted password
  did not appear anywhere in the response**.
- `ownership_affirmed: false` → **422**.
- `GET /devices/{id}/health` on a real row returned `online: true`, channels
  `3/4` with `state: warn`, and latency / packet loss / storage / recording all
  `unknown` with explanatory detail — no fabricated zeros.
- `GET /devices/{id}/capabilities` on an unprobed device returned
  **18 unknown / 0 unsupported**, `probe_performed: false`.

## 12. Remaining blockers and real-hardware limitations

- **No camera hardware was involved.** Discovery, credential verification,
  capability probing and stream testing have never been run against a real
  Hikvision, Dahua, CP Plus or Xiongmai unit. The NVR fix is verified against
  recorded ONVIF payloads shaped like those firmwares produce — that is a
  strong test of the grouping logic and **not** a substitute for a real
  16-channel recorder.
- **No edge node exists in this environment**, so every path that requires one
  was exercised only in its refusal branch. The success branches of
  `verify-credentials`, `onboard` and `test-connectivity` are covered by unit
  tests against the onboarding service, not by an end-to-end run.
- **`ONVIF_NO_VIDEO_SOURCE_TOKEN` frequency is unknown.** How many
  Indian-market DVRs omit the source binding can only be established on real
  hardware; the code surfaces the ambiguity rather than guessing.
- **Health metrics depend on what edge agents actually send.** Latency, packet
  loss and storage will read "Not reported" until agents populate those
  telemetry fields.
- Pre-existing and unchanged: mDNS absent; `SUBSCRIBE_EVENTS`, PTZ presets,
  playback and two-way audio raise `NotImplementedError` on several adapters;
  k8s `30-network-policy.yaml` intentionally blocks RFC1918 egress from the API.

## 13. Android status

**BLOCKED — nothing compiled, nothing verified.**

`sentrix/android/` has no Gradle wrapper, and this environment has no JDK, no
Android SDK and no Gradle. No `assembleDebug`, no lint, no unit tests were run.

What *was* done: the API contract in `docs/ANDROID_INSTALLER_API.md` was
checked against the live OpenAPI schema. All eight contract endpoints are
present, and `CapabilityMatrixOut` (9), `BrandIdentityOut` (10),
`VerifyCredentialsResult` (8), `OnboardDeviceResult` (10) and
`ConnectivityTestResult` (7) retain every field. **No breaking change.** The
new health endpoint was added to the contract with the two client rules that
matter: `online` is nullable, and `unknown` metrics must not render as zero.
No business logic was duplicated into Android.

## 14. Production readiness

| Area | State |
|---|---|
| Installer web UI | Functionally complete against the real API; **unvalidated with real cameras** |
| NVR/DVR enumeration | Fix verified by test; **needs one real multi-channel recorder to confirm** |
| Device health + worker | Production-safe (conservative, no invented data); metric coverage grows as agents report |
| Tenant isolation / RBAC | Tested at the API boundary |
| Credential handling | Never in browser storage, responses or logs |
| Android | Blocked on toolchain |

**Estimate: not production-ready until a field pilot.** Every code path is
tested and every command in §10 was actually executed, but the one thing that
would make this trustworthy — a real Indian site with a real NVR, a real edge
box and a real installer — has not happened. The correct next step is a
single-site pilot with a multi-channel recorder, specifically to confirm the
channel grouping and to find out how often the source-token quirk fires.
