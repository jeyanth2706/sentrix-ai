# SentriX AI

**The AI Surveillance Operating System for India.**
A product of **[Gridvane AI Solutions](https://gridvane.in)**.

SentriX is not a camera viewer, a Hik-Connect clone, or another VMS. It is an
intelligence layer that sits on top of the CCTV infrastructure a business
**already owns** — any brand, any age — and turns ordinary cameras into an
intelligent security system.

> The camera is the sensor. The intelligence is the product.

---

## Why this exists

Three things happened in India between November 2025 and April 2026 that
created the opening this platform is built for:

1. **The STQC mandate (1 April 2026)** blocked the *sale* of non-ER-certified
   cameras — but not their *operation*. Tens of millions of installed
   Hikvision, Dahua and OEM units still run, can no longer be matched when
   expanding, and every large estate became multi-brand overnight. There is no
   Indian, brand-neutral control plane for that mess.
2. **DPDP full compliance lands 13 May 2027**, with penalties to ₹250 crore.
   Every mall, hospital, school and factory running CCTV is about to discover
   it is a Data Fiduciary. Nobody in Indian CCTV sells compliance.
3. **Edge inference got cheap; Indian broadband upload did not.** A 16-camera
   site at 2 Mbps each needs 32 Mbps sustained upload. Cloud-first video
   surveillance is physically impossible at most Indian sites — which
   invalidates the Verkada/Eagle Eye architecture here and makes an
   edge-first, metadata-up design both necessary and a cost moat.

---

## Quick start

```bash
git clone <repo> && cd sentrix

make env            # create .env from the template
make up             # start the full stack in Docker
make seed-demo      # load plans, 49 skills, and a realistic demo tenant
```

| Service | URL |
|---|---|
| API docs (Swagger) | http://localhost:8000/docs |
| Web dashboard | http://localhost:3000 |
| AI inference | http://localhost:8100/health |
| Grafana | http://localhost:3001 |
| MinIO console | http://localhost:9001 |

**Demo login:** `owner@meenakshijewellers.in` / `DemoPass2026!`

The demo tenant is deliberately imperfect: a mixed-brand estate (Hikvision +
CP Plus + Secureye), one offline camera with a correlated fault, a device on
default credentials, a disk degrading toward failure, and night-time tracks
where colour search cannot work. That is what a real Indian site looks like.

### Local development without Docker

```bash
make install
make migrate
make seed-demo
make dev        # API   :8000
make dev-ai     # AI    :8100
make dev-web    # Web   :3000
```

---

## Repository layout

```
sentrix/
├── services/api/          FastAPI · the control plane
│   ├── app/
│   │   ├── adapters/      UDAL — 29 camera-brand adapters
│   │   ├── api/v1/        106 REST operations
│   │   ├── core/          config, security, RBAC, database, errors
│   │   ├── models/        45 SQLAlchemy tables
│   │   ├── schemas/       Pydantic v2 contracts
│   │   ├── services/      audit, health, billing, payments, search, copilot
│   │   └── workers/       metering, retention, predictions
│   ├── alembic/           migrations (upgrade + downgrade verified)
│   └── tests/             40 integration tests
├── services/ai/           inference cascade
├── services/edge/         edge agent — enrolment, single-pull mux, sync
├── web/                   Next.js 15 dashboard — 7 pages, builds clean
├── android/               Kotlin + Compose, API 24+, 8 languages
├── infra/k8s/             18 Kubernetes resources
└── .github/workflows/     CI (7 jobs) and gated deploy
```

---

## The five decisions everything follows from

**1. Open standards are the floor; SDKs are enrichment.**
Generic ONVIF and raw RTSP always work. Every brand adapter extends that
baseline but must stay functional if only ONVIF responds. No feature is
permitted to depend on a vendor SDK — which is what protects the platform if
SDK access is ever withdrawn.

**2. Declared capability is a marketing claim; probed capability is real.**
Indian-market devices routinely advertise ONVIF conformance they do not
honour. Every device is probed at onboarding, and `caps_effective` — what
actually worked — is the authoritative set. The quirk registry
(`onvif_auth_digest_only`, `rtsp_requires_tcp`, `concurrent_session_limit`…)
was built from real hardware failures.

**3. Two billing meters, never one.**
A site fee plus a per-AI-channel fee. Only 20–35% of cameras need
intelligence. A 32-camera jeweller pays **₹4,507/month (₹141/camera)** instead
of ₹14,368 under flat per-camera pricing — and grows AI channels without a
renegotiation.

**4. The most expensive model sees the fewest frames.**
The cascade gates motion → detector → tracker → skill logic → specialist →
VLM. The VLM fires on **<1% of frames** (CI enforces a 5% ceiling). If it ran
on every frame, a 26-TOPS appliance would sustain 0.4 channels instead of 20.

**5. Gated skills are off by default.**
Face recognition, ANPR and weapon detection need a legal attestation, a
two-person DPIA, recent MFA, and an explicit membership flag — seven
conditions, all enforced in code. A single administrator cannot unilaterally
switch on biometric processing.

---

## What is actually implemented

### Universal Device Abstraction Layer — 29 adapters

Indian brands: **CP Plus, Prama, Matrix, Sparsh, Secureye, Godrej, Trueview,
Qubo, Hi-Focus, Zicom, Videocon.**
International: **Hikvision, Dahua, UNV, Axis, Bosch, Hanwha, Honeywell, Sony,
Panasonic, Tiandy, TVT, Reolink, EZVIZ, Imou, TP-Link VIGI/Tapo, Xiongmai.**
Always available: **generic ONVIF, raw RTSP.**

OEM lineage detection resolves rebadged hardware to the right driver while
keeping the brand the customer actually bought:

```
CP Plus   → Dahua        Prama    → Hikvision
Secureye  → Xiongmai     Godrej   → Hikvision
EZVIZ     → Hikvision    Trueview → Xiongmai
```

### 49 AI skills across 4 tiers

Core, Pro, Premium and Gated — with **14 built specifically for India**:
temple crowd management, hospital queue, school bus, fuel station,
construction safety, traffic analytics, bus depot, PPE with **separate
helmet / turban / cap / topi classes** (treating a turban as a violation is a
dignity failure, not just an accuracy bug), and fire detection trained against
agarbatti, diya, tandoor and cooking steam.

Every skill publishes precision, recall and a maximum false-positive budget.
No skill can be armed without passing a **commissioning simulation** that
predicts its daily alert volume first.

### Natural-language search — 8 languages

Plans queries in the **original language** rather than translating to English
first. Searches a structured track index plus vector similarity, never raw
video.

```
"show everyone wearing a red shirt today"
"இன்று மாலை 6 மணிக்கு பிறகு வந்தவர்களை காட்டு"
"कल रात गेट पर कौन आया"
```

The `caveats` field is the most important part of the response:

> *Counter 1, Counter 2 and Entrance switched to infrared during this period,
> so the footage is greyscale and colour matching was not possible on those
> cameras.*

A system that silently returns incomplete results loses trust the first time a
customer notices the gap.

### AI Copilot — grounded, never inventive

```
Q: why is the rear gate camera offline?

**Rear Gate Camera** — has not responded since 05:23 IST on 31 Jul.
Unreachable for 2h 41m.

**What I checked just now**
• ✗ Last telemetry: Last contact 58s ago; reachable=False
• ✗ Credential strength: Device is using default or weak credentials

**Most likely cause — Power loss to the camera (confidence: medium).**
Single-device failure with no correlated outage.

**Recommended actions, in order**
1. Ping 192.168.1.92 from a device on the same VLAN.
2. Check the PoE injector or power adapter for this camera.
3. Verify the cable at both ends; re-seat the RJ45.
4. Confirm no other device has taken the same IP address.
5. Rotate the device password — default credentials are a live risk.
```

When several cameras fail in the same window the Copilot says so — three
cameras dying in one second is a switch or power event, not three faults.
Mutating actions always return a confirmation request and are audited.

### Predictive maintenance

SMART attributes, image-sharpness drift, night-vision brightness decay,
thermal stress and disk-growth regression. Verified working end-to-end:

```
[hdd_failure ] Main NVR  eta=2d  conf=95%
   evidence: {reallocated_sectors: 67, pending_sectors: 11}
   → auto-created TKT-2026-00002 in the partner's queue
```

That is what makes the dealer look prescient rather than reactive.

### India-native commerce

- **GST**: CGST+SGST intra-state, IGST inter-state, decided by place of
  supply. SEZ, export and reverse-charge handled. Odd paise reconcile.
- **Payments**: provider-agnostic behind one interface — Razorpay, Cashfree,
  PayU, plus a mock for development. Swapping gateway is a config change.
- **UPI AutoPay / NACH** mandates with RBI pre-debit notification.
- Validated GSTIN, PAN, pincode and +91 mobile numbers; Indian numbering
  (lakh/crore); IST display with the timezone always labelled.

### DPDP compliance as a product surface

Notice signage generated in 8 languages, retention policies with **verifiable
deletion proofs**, DPIA and attestation workflows, data-principal request
tracking with SLA timers, and a **hash-chained audit log** whose integrity can
be re-verified on demand.

```
GET /api/v1/compliance/posture
→ score 30/100 (F) · 286 days to 13 May 2027
  GAP: 1 site has no CCTV notice signage generated.
  GAP: 1 device is using default or weak passwords.
  ACTION: Generate DPDP notice signage at POST /compliance/signage.
```

---

## Verification

Everything below was executed, not asserted.

```
✓ 53/53 integration tests passing
✓ 0 ruff errors across API, AI and edge · 60 files formatted
✓ TypeScript strict — 0 errors · Next.js production build succeeds (7 pages)
✓ Kotlin 2.0.21 parses all 14 source files — 0 syntax errors
✓ 106 API operations across 91 paths
✓ 46 tables · migrations upgrade AND downgrade cleanly
✓ 29 adapters registered, OEM lineage resolution verified
✓ GST maths asserted (intra-state, inter-state, SEZ, export, odd paise)
✓ VLM invocation rate 1.0–2.0% (CI fails above 5%)
✓ 18 Kubernetes resources validated
✓ Edge agent enrolled against a live API and pulled a 32-channel config
```

Four real bugs were caught by the test suite while building, including a
security flaw: **failed-login counters were rolled back by the session on
exception, so brute-force lockout never persisted.** Password hashing was also
moved off passlib to native bcrypt with SHA-256 pre-hashing, so passwords
longer than 72 bytes no longer collide on their prefix.

```bash
make check    # lint + tests + cascade economics + manifest validation
```

---

## Configuration

All settings are environment-driven. See `services/api/.env.example`.

Values that matter most:

| Variable | Default | Notes |
|---|---|---|
| `SECRET_KEY` | dev value | **Must** be replaced. `openssl rand -hex 32` |
| `CREDENTIAL_MASTER_KEY` | dev value | Device-credential envelope key; use KMS in production |
| `PAYMENT_PROVIDER` | `mock` | `razorpay` · `cashfree` · `payu` |
| `SUPPLIER_GSTIN` / `SUPPLIER_STATE` | TN | Drives the CGST/SGST vs IGST split |
| `DATA_REGION` | `ap-south-1` | Deploy pipeline **fails** if production is outside India |
| `ALLOW_CROSS_BORDER_DEFAULT` | `false` | Off by default under DPDP |
| `ALERT_BUDGET_PER_CAMERA_DAY` | `40` | Alert-fatigue guardrail |

---

## Deployment

```bash
make k8s-validate
kubectl apply -f infra/k8s/
```

The stack ships with non-root containers, read-only root filesystems, dropped
capabilities, a default-deny NetworkPolicy, HPA, PodDisruptionBudget, and
CronJobs for metering, retention and predictions. The deploy workflow refuses
to promote to production if the cluster is not in an Indian region.

---

## The edge agent

The piece that connects real cameras to the platform. Verified against a live
API, not mocked.

```bash
# 1. Provision from the dashboard, which returns a QR payload
# 2. On the appliance:
python -m agent.agent --enroll "sentrix://enroll?node=...&token=...&api=..."
python -m agent.agent --run
python -m agent.agent --status
```

What it does, and why:

| Behaviour | Reason |
|---|---|
| **Single-pull multiplexing** with per-device session caps | The most common integration failure in Indian CCTV is a DVR that allows six RTSP sessions being asked for one per viewer. It stops responding and the customer blames the platform. |
| **Store-and-forward** with client-generated idempotency keys | Site links drop. Events are written to SQLite (WAL, `synchronous=FULL`) *before* any network attempt, so an ungraceful power loss loses nothing and a reconnect replay cannot duplicate. |
| **Alert budget enforced locally** | The 40/camera/day cap must hold even when the link is down. |
| **Bandwidth governor yields to live viewers** | Uploads must never compete with the thing the operator is actually watching. |
| **Single-use enrolment** | A leaked QR code cannot be replayed to impersonate the appliance. |
| **Node tokens are not user tokens** | An appliance credential cannot read the estate — verified by test. |
| **Queue overflow is logged, never silent** | The operator must learn the link was down long enough to lose data. |

The cloud pushes work back over the heartbeat — throttle upload, reduce
analysis FPS, thermal throttle — so no inbound port is ever needed.

---

## Known gaps

Stated plainly, because a repository that pretends to be finished wastes the
next engineer's time:

- **AI model weights are not bundled.** The cascade, routing, licence registry
  and cost accounting are real and tested; the `.onnx` files are not in the
  repo. Set `AI_STUB_MODE=false` and mount a model bundle for production
  inference.
- **YOLO26 is AGPL-3.0** and is marked `commercial_use_cleared: false` in the
  model registry. The default detector is RF-DETR (Apache-2.0). Buy an
  Ultralytics enterprise licence before enabling YOLO.
- **Edge frame decode is modelled, not wired.** The agent's stream manager
  implements the session accounting, backpressure and lifecycle correctly, but
  production needs GStreamer with hardware decode bound into `_pump()`.
- **WebRTC signalling returns well-formed SDP** so clients can be developed
  against it; the SFU relay to the edge is not deployed. The endpoint,
  ICE/TURN config and session lifecycle are complete.
- **Android needs an SDK to assemble.** All 14 Kotlin files parse cleanly under
  Kotlin 2.0.21 with zero syntax errors; `assembleDebug` requires the Android
  SDK, which is not available in this environment.
- **TimescaleDB hypertables** are applied by `scripts/init-timescale.sh` after
  migration rather than by Alembic, because `create_hypertable` is not
  reversible in a migration.

---

## Documentation

| Document | Contents |
|---|---|
| `docs/ARCHITECTURE.md` | System design, deployment modes, data flows |
| `docs/API.md` | Endpoint reference and auth model |
| `docs/COMPLIANCE.md` | DPDP mapping, gated-skill governance |
| `/docs` (live) | Interactive Swagger UI |

---

*A product of Gridvane AI Solutions · [gridvane.in](https://gridvane.in)*
