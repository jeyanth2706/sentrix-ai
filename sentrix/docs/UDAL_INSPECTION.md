# UDAL Inspection — Milestone 2 Scoping

**Universal CCTV Device Onboarding & Connectivity**

Read-only inspection. **No repository code was modified.** Every statement below was
verified by reading files or executing code in this checkout; findings that could not be
verified are labelled as such.

- Repository state: `5217257` on `arena/019ff745-sentrix-ai`, working tree clean
- Verification at time of writing: **86 passed / 2 skipped**
- Method: files read directly; adapter list produced by importing the live registry, not by grepping

---

## 0. Working state preserved

The sandbox was reset between milestones. The local clone came back at the base commit
`bd360e30` with all milestone-1 work present as uncommitted changes, and the previous
commit objects absent from the local object store.

Recovery performed (git operations only, no source edits):

1. Confirmed via `git reflog` that the local clone was fresh, and that commits
   `58c7f41 … 5217257` were not valid objects locally.
2. Confirmed all milestone-1 files were intact in the working tree.
3. Fetched `origin/arena/019ff745-sentrix-ai` — **the remote still had the full 7-commit
   history**, and `git diff FETCH_HEAD HEAD` was empty, proving the remote tree is
   byte-identical to the recovered working tree.
4. Reset onto the remote history to keep the granular commits rather than a squash.

**Nothing was lost, and no work was redone.** HEAD is `5217257`; `git status` is clean.

---

## 1. Production-gap assessment at HEAD

The event value chain (milestone 1) is production-ready subject to the five blockers
already recorded in `EVENT_VALUE_CHAIN.md`. Carried forward unchanged:

| # | Gap | Severity | Note |
|---|-----|----------|------|
| 1 | No external notification provider configured | High | Delivery reports `provider_not_configured` honestly; needs real credentials |
| 2 | Android never compiled | High | No JDK/SDK/Gradle in this environment — **build status unknown, not "passing"** |
| 3 | No Postgres load test | Medium | All testing on SQLite; index behaviour under concurrency unproven |
| 4 | `yolo26-s-in-2026.06` not cleared for commercial use | **Blocking for revenue** | Reported by `check_cascade.py`; a licensing decision, not a code fix |
| 5 | Webhook signing secret unset | Medium | Signing code correct; secret must come from a real secret store |

None of these are caused by milestone 2, and none are resolved by it.

---

## 2. UDAL inspection

### 2.1 Architecture

Four files, 2,031 lines, in `services/api/app/adapters/`:

| File | Lines | Role |
|------|-------|------|
| `base.py` | 413 | `DeviceAdapter` ABC, capability/quirk enums, dataclasses, `AdapterRegistry` |
| `onvif.py` | 523 | `OnvifAdapter` + `RtspAdapter` + OEM fingerprinting |
| `brands.py` | 655 | 27 brand adapters |
| `discovery.py` | 388 | WS-Discovery, port scan, HTTP/MAC fingerprint, `auto_configure` |

The design intent is stated in the module docstring and is honoured in the code:

> *"The core platform NEVER contains brand-specific conditional logic."*
> *"A device's declared capability is a marketing claim. Only a probed capability is real."*

I checked this claim rather than trusting it. The core (`endpoints/devices.py`,
`services/health.py`) contains **no brand conditionals** — brand knowledge is confined to
the adapter package. This is genuinely good architecture and directly answers your
"must not depend on Hik-Connect" requirement.

### 2.2 All 29 adapters (enumerated from the live registry)

`registry.manifest()` returns 29 entries. **`requires_sdk` is `False` for all 29** — no
adapter depends on a vendor SDK or cloud service. There is no Hik-Connect dependency, no
Dahua P2P dependency, nothing that can be withdrawn by a vendor.

**Universal fallbacks (2)** — `onvif_generic` (9 caps), `rtsp_generic` (3 caps)

**Indian market (14)** — `prama`, `godrej`, `cpplus`, `imou`, `ezviz`, `matrix`, `sparsh`,
`secureye`, `trueview`, `zicom`, `videocon`, `hifocus`, `qubo`, `tvt`

**Global OEM parents (5)** — `hikvision` (+hiwatch, annke), `dahua` (+amcrest, lechange),
`uniview`, `xiongmai` (+netsurveillance), `tiandy`

**International premium (8)** — `axis` (13 caps, richest), `bosch`, `hanwha` (+wisenet,
samsung techwin), `honeywell`, `panasonic` (+i-pro), `sony`, `reolink`, `tplink_vigi`
(+tapo)

Brand coverage for the Indian market is **strong and unusually well-targeted** — CP Plus,
Prama, Godrej, Hi-Focus, Secureye, Trueview, Zicom and the Xiongmai no-name segment are
exactly the installed base, and the Xiongmai docstring shows real field knowledge
("the ₹1,500 units that make up a large share of the Indian installed base").

### 2.3 Inheritance = OEM lineage (a real strength)

Adapters inherit from their true OEM parent, so a rebadge inherits working transport code:

```
OnvifAdapter
├── HikvisionAdapter → PramaAdapter, GodrejAdapter, EzvizAdapter
├── DahuaAdapter     → CPPlusAdapter, ImouAdapter
├── SecureyeAdapter  → TrueviewAdapter, ZicomAdapter, VideoconAdapter
└── (Axis, Bosch, Hanwha, Uniview, Matrix, Sparsh, TVT, Tiandy, …)
```

Adding a new rebrand is a ~6-line subclass. **Do not restructure this.**

### 2.4 Protocols supported

| Protocol | Status |
|----------|--------|
| ONVIF SOAP (Profile S/G/T) | Implemented — `GetDeviceInformation`, `GetProfiles`, `GetStreamUri`, `GetSnapshotUri`, `GetSystemDateAndTime`, `ContinuousMove`, `SystemReboot`, `GetStorageConfigurations` |
| WS-Discovery multicast | Implemented — real UDP socket to `239.255.255.250:3702`, parses `XAddrs` + `Scopes` |
| RTSP | Implemented — raw `OPTIONS` banner grab and `DESCRIBE` validation over asyncio sockets |
| HTTP/HTTPS device APIs | Partial — used for fingerprinting and snapshots; brand REST APIs (ISAPI/CGI) largely not implemented |
| mDNS | **Claimed in the endpoint docstring, not implemented** — see 2.11 |

Authentication is handled properly: WS-Security `UsernameToken`/`PasswordDigest` **with
automatic fallback to HTTP Digest on 401**, and the fallback sets `ONVIF_AUTH_DIGEST_ONLY`
on the instance so later calls skip the failed path. That is correct real-world behaviour.
The SHA-1 use is correctly annotated as mandated by WS-Security, not a password hash.

### 2.5 Capability probing

`DeviceAdapter.probe()` is the strongest part of UDAL. It executes each declared capability
against the device with `asyncio.wait_for`, records latency, and distinguishes
`NotImplementedError` / `TimeoutError` / other exceptions into per-capability
`ProbeResult`s. `declared` vs `effective` are stored separately, and if effective drops
below 60% of declared the report is annotated so the UI can explain degraded mode instead
of appearing broken.

This is the correct answer to lying ONVIF implementations and it already works.

### 2.6 Quirk registry

15 named quirks (`ONVIF_AUTH_DIGEST_ONLY`, `RTSP_REQUIRES_TCP`, `SUBSTREAM_LOW_RES`,
`CONCURRENT_SESSION_LIMIT`, `SNAPSHOT_RETURNS_STALE`, `PTZ_ABSOLUTE_UNSUPPORTED`,
`REBOOT_LOSES_CONFIG`, …). Quirks are applied three ways: statically per adapter
(Xiongmai pre-loads four), dynamically at runtime (a 401 adds `ONVIF_AUTH_DIGEST_ONLY`;
a sub-stream under 640px adds `SUBSTREAM_LOW_RES`), and persisted on `Device.quirks`.

### 2.7 OEM lineage handling

`detect_oem_lineage()` uses a 21-entry `_REBRAND_MAP` (cp plus→Dahua, prama→Hikvision,
godrej→Hikvision, secureye/trueview/zicom/videocon→Xiongmai, hi-focus→TVT, ezviz→Hikvision,
imou→Dahua…) plus 6 signature families matched across manufacturer+model+firmware.

Best behaviour in the codebase: in `identify_device()`, when a device self-reports a
rebrand, the system **switches to the OEM parent's adapter while preserving the brand the
customer actually bought**, and records `adapter_switched_reason` in the evidence trail.
That is exactly right commercially and forensically.

### 2.8 Discovery pipeline

`scan → fingerprint → resolve adapter → probe → persist`, with three fingerprint sources
tried in confidence order: WS-Discovery scopes → MAC OUI (33 prefixes) → HTTP signatures
(24 regexes). Port scanning covers the CCTV-relevant set `(80, 554, 8000, 8080, 8899,
37777, 34567, 2020, 88, 443)`, bounded at 64 concurrent with a `/20` cap and an explicit
comment that bounded concurrency "keeps cheap switches alive" — again, field-informed.

`auto_configure()` chains the whole pipeline and, if `enumerate_channels` fails, falls back
to brute-forcing a 10-pattern RTSP library via `discover_pattern()`. Every stage collects
errors instead of aborting.

### 2.9 Existing models — already sufficient

`models/device.py` has `DeviceModel` (a **shared per-model knowledge base**: verified caps,
known quirks, RTSP patterns, ER status), `Device` (69 columns incl. `adapter_id`,
`adapter_version`, `quirks`, `caps_declared`, `caps_effective`, `caps_probed_at`,
`cred_ciphertext`, `state`, `last_seen_at`), `Channel` (streams as JSON, PTZ, audio,
privacy masks, restricted approvers), and `EdgeNode`.

**The schema for milestone 2 already exists.** I found no need for new tables, and per your
standing instruction I would not add any.

### 2.10 Credentials — genuinely production-grade

`CredentialCipher` is AES-256-GCM with a per-tenant key derived via PBKDF2-HMAC-SHA256 at
120,000 iterations, with `tenant_id` bound as AAD. A leaked ciphertext cannot be decrypted
without both the master key and the tenant id. `cred_ciphertext` is in the logging redaction
list, and `DeviceCredentials.redacted()` exists. Ownership affirmation is required and
audited before any scan. This is better than most commercial VMS products.

### 2.11 What is NOT production-ready

These are the real findings.

**(a) Discovery jobs live in a module-level dict, with a cross-tenant read.**
`_discovery_jobs: dict[str, dict[str, Any]] = {}` (`devices.py:68`). Three consequences:
jobs vanish on restart/deploy; they are invisible to other replicas, so with >1 API pod
polling usually 404s; and **`get_discovery()` takes `org_id` but never compares it against
the job's org — any authenticated user who knows a job UUID reads another tenant's network
topology.** This is a tenant-isolation defect (your concern 19) and the most serious finding
in this inspection. `_export_jobs` in `media.py:50` has the same shape.

**(b) The cloud API cannot reach customer cameras — by design.**
`30-network-policy.yaml` egress for both the API and worker is
`0.0.0.0/0 except 10.0.0.0/8, 172.16.0.0/12, 192.168.0.0/16`. RFC1918 is deliberately
excluded. So `ws_discover()`, `scan_subnet()` and `auto_configure()` **cannot function when
called from a cloud pod against a customer LAN** — they only work from inside the network.
This is correct security posture, but it means discovery must run on the **edge agent**, and
today it does not: `grep` over `services/edge/agent/agent.py` shows **no discovery, ONVIF,
adapter or probe usage at all**. The agent does RTSP pulls, heartbeat, telemetry and commands
only. **This is the single biggest architectural gap for universal onboarding.**

**(c) No connection-health monitoring loop.** `Device.last_seen_at` is written only on
manual probe/auto-configure and from edge telemetry; `is_online` is maintained for
`EdgeNode` but there is no equivalent poller for devices. There are four workers
(metering, notifications, predictions, retention) and **no device-health worker**. So
"camera offline" is not detected unless an edge node happens to report it (your concerns
11 and 12).

**(d) Capability probing is never re-run automatically.** `caps_probed_at` exists but only
the manual `POST /devices/{id}/probe` updates it. Firmware upgrades silently invalidate the
capability map.

**(e) Thin adapter/device test coverage.** Across 86 tests only **6** touch this area, and
they are shallow (brand coverage, ownership affirmation, 404 shape). There are **zero**
tests for `probe()`, quirk application, OEM lineage switching, RTSP pattern discovery, or
ONVIF SOAP parsing — all of which are pure functions or easily faked over `httpx`
transports. The riskiest code has the least coverage.

**(f) Advertised-but-absent capabilities.** The discovery endpoint docstring promises
"ONVIF WS-Discovery, mDNS and targeted port probes" — **mDNS is not implemented**.
`SUBSCRIBE_EVENTS` is declared by ONVIF-family adapters but the base method raises
`NotImplementedError`, so no adapter receives native motion/IO events; PTZ presets, recording
playback (`GET_RECORDING_INDEX`/`FETCH_RECORDED_SEGMENT`) and two-way audio are likewise
declared-but-unimplemented. Probing correctly reports these as ineffective, so nothing
*lies* to the user — but concerns 13 and 14 are not met.

**(g) No installer onboarding UI.** `web/app/` has a `devices` page but no discovery/
onboarding flow; `android/…/ui/` has **no onboarding package at all** (alerts, ask,
dashboard, incidents, live, theme). Concern 18 is entirely unbuilt.

**(h) No AI-capability detection and no per-device billing meter.** Metering counts
`channels_connected` and `channels_ai` at site level only (concerns 15, 21).

### 2.12 Concern-by-concern verdict

| # | Concern | Verdict |
|---|---------|---------|
| 1 | UDAL adapter architecture | **Production-ready** — do not touch |
| 2 | ONVIF discovery | Implemented; **unreachable from cloud** |
| 3 | RTSP capability detection | **Production-ready** (banner + DESCRIBE + 10-pattern brute force) |
| 4 | HTTP/HTTPS device APIs | Partial — fingerprinting only |
| 5 | 29 adapters | **Verified: 29, zero SDK deps** |
| 6 | OEM/rebrand identification | **Production-ready** — best-in-class |
| 7 | Capability probing | **Production-ready**; never auto-refreshed |
| 8 | Camera/channel discovery | Works; single-channel bias in ONVIF path |
| 9 | NVR/DVR discovery | **Weak** — `enumerate_channels()` returns one channel; multi-channel recorders under-enumerated |
| 10 | Credentials / secure onboarding | **Production-ready** (AES-256-GCM per tenant) |
| 11 | Connection health | **Missing** — no poller |
| 12 | Stream availability | **Missing** — no continuous verification |
| 13 | PTZ | ONVIF ContinuousMove only; no presets |
| 14 | Recording/playback | Declared, not implemented |
| 15 | AI capability detection | **Missing** |
| 16 | Edge-agent compatibility | Agent exists but **has no UDAL integration** |
| 17 | Indian brands/OEM variants | **Production-ready** — strongest asset |
| 18 | Installer Android onboarding | **Missing** |
| 19 | Tenant isolation | **Defect** — cross-tenant discovery-job read |
| 20 | Audit trail | Good — ownership affirmation audited |
| 21 | Billing/device metering | Site-level only |

### 2.13 Reuse vs. build

**Reuse unchanged:** all 29 adapters; `probe()`; quirk registry; `detect_oem_lineage()`;
`identify_device()`/`auto_configure()`; `CredentialCipher`; `Device`/`Channel`/`DeviceModel`/
`EdgeNode`; `AuditService`; `app.core.metrics.REGISTRY`; the `delivery.py` provider-protocol
pattern (the right template for pluggable transports); the worker + Deployment +
NetworkPolicy pattern from `13-notification-worker.yaml`.

**Build:** durable+tenant-scoped discovery jobs; edge-side discovery so scans run where the
cameras are; a device-health/reachability worker; multi-channel NVR enumeration; periodic
capability refresh; installer onboarding UI (Android + web); adapter unit tests.

---

## 3. Proposed smallest production-safe sequence

Ordered by risk-reduction per unit of change. Each step is independently shippable,
additive, and touches no working adapter code.

**Step 1 — Fix the tenant-isolation defect (small, urgent).**
Persist discovery jobs with an `org_id` and enforce it in `get_discovery()`. Smallest
correct fix; same treatment for `_export_jobs`. Add cross-tenant regression tests mirroring
the milestone-1 security tests. *Ship this first regardless of the rest.*

**Step 2 — Adapter test coverage (no production code change).**
Unit-test `detect_oem_lineage()`, quirk application, `probe()` degraded-mode logic, RTSP
pattern building and ONVIF XML parsing against fixtures/mock transports. This is pure risk
reduction and makes steps 3–5 safe.

**Step 3 — Device-health worker.**
A fifth worker reusing the existing worker + Deployment + NetworkPolicy pattern: periodic
reachability, `last_seen_at`, state transitions, metrics on the existing `REGISTRY`, and
incidents through the existing correlation path. Closes concerns 11/12 with no new
technology.

**Step 4 — Multi-channel NVR/DVR enumeration.**
Extend `enumerate_channels()` in the Hikvision/Dahua/Xiongmai families to walk channels
instead of returning one. Additive per-adapter overrides; the ONVIF base path is untouched.
Closes concern 9 — the highest-value functional gap for commercial sites.

**Step 5 — Edge-side discovery.**
Add a discovery command to the existing heartbeat command channel and have the agent run the
already-written `discovery.py` locally, returning results via the existing telemetry path.
This is the structural fix for (b) and requires **no new adapter code** — it relocates
execution to where the cameras actually are.

**Step 6 — Installer onboarding UI.** Only after 1–5, since it depends on all of them.

Deferred as separate decisions: periodic capability refresh (small, do with step 3), PTZ
presets/playback/event subscription (large, per-brand, low urgency), AI-capability detection
and per-device metering (needs a product/pricing decision first).

---

## 4. Recommendation

UDAL is the strongest asset in this repository and needs **no rewrite**. Its brand coverage,
probe-don't-trust philosophy, OEM lineage switching and credential handling are genuinely
production-grade and are a real competitive moat for the Indian market.

The gaps are not in the adapters — they are in **where adapter code runs** (cloud pods that
cannot reach customer LANs), **whether it keeps running** (no health loop), and **one
tenant-isolation defect**. Steps 1 and 2 are small and should proceed regardless. Step 5 is
the architectural decision worth your explicit approval, because it changes discovery from a
cloud responsibility to an edge one.

**No repository code was modified. Awaiting approval before implementing.**
