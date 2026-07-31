# SentriX AI — Architecture

*A product of Gridvane AI Solutions.*

---

## 1. Principles

These are decision rules, not slogans. When a design choice is contested,
these settle it.

1. **The camera is a sensor we do not own.** Never assume write access, never
   assume a capability, never assume firmware quality. Probe, cache, degrade.
2. **Metadata goes up, video stays down.** Video crosses the WAN only on
   explicit human demand. This is a bandwidth constraint that becomes a cost
   moat.
3. **The edge is authoritative for detection; the cloud is authoritative for
   record.** A site with a dead link is still a working security system.
4. **Every heavy operation is gated by a cheap one.** The most expensive model
   must see the fewest frames.
5. **Tenant isolation is enforced by the database, not by careful coding.**
6. **Compliance is a runtime property, not a document.** Retention, redaction
   and audit are enforced by code.
7. **Boring where it doesn't differentiate.** Postgres, Redis, Kubernetes.
   Innovate on UDAL, the cascade and the Copilot — nowhere else.

---

## 2. System context

```
   Web / Android / Partner portal / 3rd-party API
                     │  HTTPS · JWT
                     ▼
        ┌────────────────────────────┐
        │  API (FastAPI)             │   control plane
        │  identity · devices · AI   │
        │  billing · compliance      │
        └──┬─────────┬────────────┬──┘
           │         │            │
     Postgres/    Redis      AI service
     Timescale               (cascade)
           ▲
           │ mTLS · outbound only
    ┌──────┴───────┐
    │  Edge node   │  on-premise inference
    │  UDAL · mux  │
    └──┬────┬───┬──┘
       │    │   │  RTSP / ONVIF / SDK  (LAN only)
     NVR   DVR  IP cameras — any brand
```

The edge makes **only outbound connections**. No port forwarding, no DDNS, no
inbound firewall rule — which removes the largest enterprise security
objection and the largest consumer support burden.

---

## 3. Deployment modes

| Mode | Description | Target |
|---|---|---|
| **M1 Edge-Lite** | Agent on the customer's existing PC, CPU only | ≤16 cameras |
| **M2 Edge-Standard** | Certified appliance, ~26 TOPS, 20 AI channels | **volume SKU** |
| **M3 Edge-Pro** | Rack server with discrete GPU, 64+ channels | Factory, hospital |
| **M4 Cloud-Direct** | No edge; event-mode only, ≤4 channels | Micro-sites |
| **M5 Hybrid** | Edge inference plus selective cloud escalation | Default for M2/M3 |
| **M6 Sovereign** | Full stack on customer premises | BFSI, defence-adjacent |

---

## 4. UDAL — Universal Device Abstraction Layer

The core platform contains **no brand-specific conditional logic**. Every
device family is reached through an adapter implementing one interface.

```
DeviceAdapter
├── get_device_info()        required
├── enumerate_channels()     required
├── get_stream_uri()         required
├── snapshot / ptz / storage / recording_index / reboot   optional
└── probe()                  tests every declared capability against real hardware
```

**Capability probing is the heart of it.** A device's declared capability is a
marketing claim; only a probed capability is real. `caps_effective` records
what actually worked, with latency, and the UI explains reduced functionality
instead of appearing broken.

**Quirk registry** — every entry observed on real hardware:
`onvif_auth_digest_only`, `rtsp_requires_tcp`, `concurrent_session_limit`,
`snapshot_returns_stale`, `subscription_renew_broken`, `substream_low_res`,
`ptz_absolute_unsupported`, `datetime_no_tz`.

**OEM lineage.** Many Indian brands resell OEM hardware. Detecting the true
manufacturer lets the right driver run while preserving the brand the customer
bought: CP Plus→Dahua, Prama→Hikvision, Secureye→Xiongmai, Godrej→Hikvision.

**Fallback guarantee.** Generic ONVIF and raw RTSP are always available. The
RTSP adapter brute-forces a pattern library when a device has no usable
documentation — which is what rescues the ₹1,500 no-name camera.

---

## 5. Inference cascade

```
S0 sampling      adaptive 1–15 fps by scene state
S1 motion gate   ~0.02 ms   → 8–20% pass
S2 detector      ~4–9 ms    → INT8, RF-DETR default
S3 tracker       ~1–2 ms    → BoT-SORT + appearance embedding
S4 skill logic   ~0.1 ms    → zones, tripwires, dwell, counting
S5 specialist    ~8–25 ms   → fire / PPE / pose / plate  (~2%)
S6 VLM verify    ~250–1200ms → high-severity only        (<1%)
```

A 26-TOPS appliance sustains ~20 AI channels at 6 analysed fps under this
cascade. With the VLM on every frame it would sustain 0.4. **CI fails the
build if the VLM rate exceeds 5%** — the unit economics depend on it.

Adaptive sampling cuts average compute per channel by roughly half versus a
fixed 10 fps, and puts main-stream resolution where it matters (the 30 seconds
around a confirmed event).

---

## 6. Data model

45 tables across five domains: tenancy, device, ai, billing, compliance,
partner. Notable choices:

- **UUIDv7 primary keys** — time-ordered, so index locality holds on
  write-heavy tables.
- **`UTCDateTime` TypeDecorator** — always returns timezone-aware UTC.
  SQLite returns naive datetimes, which silently breaks comparisons and any
  hash computed over an ISO timestamp.
- **Money in integer paise.** Never floats for currency.
- **`Track` table backs NL search.** Written at detection time with a
  `quality.colour_reliable` flag, so search can *explain* rather than mislead
  when a camera was in infrared.
- **Hash-chained `audit_log`.** Each entry binds to its predecessor;
  tampering breaks the chain and is detectable by re-walking it.

Hot tables (`events`, `tracks`, `device_telemetry`, `audit_log`) become
TimescaleDB hypertables via `scripts/init-timescale.sh` after migration, with
compression and retention policies.

---

## 7. Security model

| Layer | Control |
|---|---|
| Transport | TLS 1.3, HSTS, mTLS for edge↔cloud |
| Auth | OAuth 2.1 + PKCE, 15-min access tokens, rotating refresh with reuse detection |
| Passwords | bcrypt cost 12, SHA-256 pre-hash so >72-byte passwords don't collide |
| Device credentials | AES-256-GCM, per-tenant PBKDF2-derived key, never returned by any API |
| Tenancy | Implicit in the token; no `org_id` in any path |
| RBAC | 10 roles, 45 permissions, site scope plus camera deny-list |
| Gated skills | 7 conditions: permission, membership flag, MFA, attestation, DPIA, two approvers, review date |
| Audit | Every auth, config change, footage view, export and search — hash-chained |
| Containers | Non-root, read-only rootfs, dropped capabilities, seccomp |
| Network | Default-deny NetworkPolicy; egress allow-listed |

**Refresh-token reuse detection**: presenting an already-used token revokes
the entire family. Both the web client and the Android authenticator
single-flight their refresh calls, because concurrent refreshes would
otherwise trigger that revocation and sign the user out for no reason.

---

## 8. Compliance architecture

| DPDP obligation | Implementation |
|---|---|
| Notice to data principals | Signage generator, 8 languages, pre-filled |
| Retention limitation | Per-class policies + hourly worker + signed deletion proofs |
| Security safeguards | Section 7 above |
| Data-principal rights | Request intake, identity verification, SLA timer |
| Breach notification | 72-hour runbook with in-product tracking |
| Children's data | Education mode: shorter retention, gated skills blocked |
| Data residency | India by default; deploy pipeline enforces the region |

Model-training consent is **off by default**, revocable, and recorded
separately from ordinary profile edits.

---

## 9. Scaling

| Dimension | Now | Target |
|---|---|---|
| Sites | 200 | 50,000 |
| Connected channels | 5,000 | 1,000,000 |
| Events/day | 60 K | 40 M |

Above ~50,000 sites, move to cell-based isolation: each cell a complete stack
serving a bounded tenant set, with a thin routing layer. The tenant→cell
mapping is worth designing in early even while there is one cell.
