# Milestone 4 — Production Hardening

Base commit: `d5ca0ab` (Milestone 3, accepted)
Branch: `arena/019ff745-sentrix-ai`

This milestone was scoped by audit rather than by feature list: find what
would actually mislead an operator, leak a credential, or corrupt state in
production after M3, then fix those things and prove the fix with tests that
fail against the old code.

Five defects were found. All five are fixed. Nothing was rewritten.

---

## A. What was already present and preserved

Verified present at HEAD and left intact:

| Area | State found | Action |
|---|---|---|
| 29 UDAL adapters | Working, `requires_sdk=False` throughout | Untouched. Only `base.py` probe classification changed |
| Hikvision / Dahua / RTSP | Working, incl. M3 NVR channel fix | **Not modified** |
| AI cascade, auth/RBAC, billing, GST, payments, DPDP, predictive maintenance, Copilot | Working | Untouched |
| Edge command channel (`edge_commands.py`) | Durable, node-scoped, idempotent acks | Extended, not replaced |
| `DeviceHealthService` + worker + CronJob | Correct; `Forbid` concurrency, per-site rollback | **Reviewed, no change needed** |
| Installer UI (Next.js 15) | Working tri-state grid | Extended in place, no framework change |
| Credential cipher (AES-256-GCM, per-tenant KDF) | Correct | Untouched, now additionally tested |
| Alembic head `d4e92a6b7c15` | Single head, round-trips | No new migration required |
| Baseline test suite | 220 passed / 2 skipped | All still pass; none deleted or weakened |

**Reviewed and deliberately not changed:** the health worker and its
CronJob. `schedule: */5`, `concurrencyPolicy: Forbid`, `restartPolicy:
OnFailure`, per-site `try/commit/rollback` so one bad site cannot abort the
sweep. Overlap on slow runs is already prevented. Adding retry machinery here
would have been duplicated functionality.

---

## B. What actually changed

### Defect 1 — a timeout was reported to the installer as "Not available" (HIGH)

`AdapterBase.probe()` collapsed three unrelated situations into
`supported: False`:

* the adapter has no implementation for this capability (our gap),
* the request timed out or the socket dropped (we do not know),
* the device answered and refused (a real device limitation).

Only the third is evidence about the camera. The installer UI faithfully
rendered all three as red **"Not available"**, so an installer on a ladder
would tell a customer their camera cannot do motion detection when in truth
the probe timed out. That is exactly the tri-state honesty M3 was built to
guarantee, defeated one layer lower.

**Fix.** `probe()` now classifies every failure into an explicit outcome —
`ok` / `refused` / `adapter_gap` / `inconclusive` — carried on `ProbeResult`.
`capabilities.py` only condemns a feature when the outcome is a genuine
refusal; gaps and transport failures resolve to `unknown` with an honest
note. `NotImplementedError` raised with a real detail (e.g. `onvif.py:390`,
a true device limitation) still counts as a refusal; a bare base-class raise
is an adapter gap.

Legacy stored reports have no `outcome` field, so it defaults from
`supported` — historic matrices render exactly as before.

### Defect 2 — one branch's edge node could write health history for another branch (HIGH, security)

`POST /edge/telemetry` scoped the device lookup to `org_id` only. A node
token is a 90-day credential sitting in a shop's back office. A node stolen
or compromised at one branch could post `reachable: false` for a camera at a
different branch of the same customer and drive it OFFLINE — forging health
history for a site it cannot see, and plausibly suppressing an alarm.

**Fix.** The lookup now requires `org_id` **and** `site_id` to match, plus an
explicit `deleted_at is None` guard.

### Defect 3 — telemetry resurrected decommissioned cameras (MEDIUM)

The same handler took the last point in the batch and wrote device state from
it unconditionally. Two consequences:

* A batch of pure image-quality samples (blur score, no `reachable` field)
  read as `reachable = None` → falsy → device marked **OFFLINE**. A healthy
  camera reporting only image quality was declared down.
* A decommissioned camera, or one still mid-onboarding, was dragged into
  **ACTIVE** by a stale agent that had not caught up with the removal.

**Fix.** Only points that actually carry a reachability verdict may move
state, and devices in `TERMINAL_STATES` are never touched.

### Defect 4 — encrypted camera passwords were shipped in every heartbeat (MEDIUM, security)

`EdgeCommandService.to_wire()` serialised the raw command payload, which for
credentialled commands includes `password_enc`. The docstring on the
credentials endpoint claimed the opposite: *"never included in the heartbeat
response, so they do not end up in request logs."* It was.

The ciphertext is per-tenant AES-256-GCM, so this was not an immediate
compromise — but it put tenant-encrypted secrets into proxy logs, APM traces
and crash dumps on a 15-second cadence, for no benefit. The node never used
the field; it reads `credentials_via: "fetch"` and calls the single-use,
node-scoped, expiring credentials endpoint.

**Fix.** `to_wire()` now redacts through the existing
`DeviceProvisioningService.redact()`. `credentials_via` survives redaction,
so **no edge-agent change was required** — verified against `agent.py:767`.

### Defect 5 — the operator command view returned HTTP 500 (MEDIUM)

`list_node_commands` called `DeviceProvisioningService.redact(item.payload)`,
but `EdgeCommandOut` had no `payload` field. Every call raised
`AttributeError` → 500. This is the endpoint an operator opens when an
installer reports "the scan did nothing" — dead on arrival, and never covered
by a test.

**Fix.** Added the redacted `payload` field to `EdgeCommandOut`. The
diagnostic information (which IP, which ports) is now actually served, with
credential material stripped.

### Installer UI — "not tested" vs "no answer"

`unknown` now covers two distinct situations, and an installer needs to tell
them apart: nothing was ever asked (**"Not tested"**) versus the check ran and
the device did not answer (**"No answer"** — retry, check the network).
`capabilityLabel(state, source)` renders the distinction; both stay in the
neutral grey tone and neither is ever allowed to read as "Not available".

---

## C. Files created / modified

**Modified (7)**

| File | Change |
|---|---|
| `services/api/app/adapters/base.py` | `OUTCOME_*` constants; `ProbeResult.outcome` + back-compat `__post_init__`; failure classification in `probe()` |
| `services/api/app/services/capabilities.py` | `REFUSAL_OUTCOMES`; inconclusive notes; `_verdict` refusal/inconclusive branches; `build_matrix` outcome parsing with legacy fallback |
| `services/api/app/api/v1/endpoints/edge.py` | Telemetry site-scoping + `deleted_at` guard; reachability-only state moves; terminal-state guard |
| `services/api/app/services/edge_commands.py` | `to_wire()` redacts credential material |
| `services/api/app/schemas/device.py` | `EdgeCommandOut.payload` (redacted) |
| `web/lib/installer.ts` | `capabilityLabel(state, source)` |
| `web/components/installer/CapabilityGrid.tsx` | Uses `capabilityLabel` |

**Created (3 test files, 52 tests)**

* `tests/test_probe_outcomes.py` — 14
* `tests/test_health_transitions.py` — 19
* `tests/test_edge_command_lifecycle.py` — 16

---

## D. APIs added / changed

No endpoints added, removed or renamed. OpenAPI path count unchanged at
**108**.

One response schema changed, additively:

* `GET /api/v1/edge/nodes/{node_id}/commands` — `EdgeCommandOut` gains
  `payload: dict` (redacted). Previously this endpoint always returned 500,
  so no working client can regress.

Two response *contents* changed without schema change:

* `POST /api/v1/edge/heartbeat` — queued command `params` no longer contain
  `password_enc`. Agent verified unaffected.
* `GET /api/v1/devices/{id}/capabilities` — features that previously read
  `unsupported` after a timeout or adapter gap now correctly read `unknown`
  with `source: "inconclusive"` and an explanatory note. Stored legacy
  reports are unchanged.

---

## E. Database migrations

**None.** No schema change was required. Head remains `d4e92a6b7c15`.

Verified anyway: `alembic upgrade head` → EXIT 0, `downgrade base` → EXIT 0,
`alembic heads` → single head.

---

## F. Security fixes

| # | Issue | Class | Severity |
|---|---|---|---|
| 2 | Telemetry ingest scoped to org, not site — cross-site health forgery | BOLA / IDOR | High |
| 4 | Encrypted device passwords in every heartbeat response | Credential exposure in logs | Medium |
| 3 | Soft-deleted devices accepted telemetry | Missing tombstone check | Low |

Re-audited and found **already correct** (no change made): `get_for_node` is
node-scoped, not org-scoped; the credentials endpoint is single-use,
expiry-checked and node-owned; discovery jobs are tenant-scoped
(`test_discovery_security.py`); HTTPS-only webhook behaviour untouched;
device lists never carry credential material.

Now covered by new tests: encryption at rest under the tenant-derived key,
cross-tenant decrypt failure, no credential material in the heartbeat, none
in the operator view, unreadable after completion, unreadable after expiry,
and `max_attempts=1` on credentialled commands so a wrong password is not
retried into a camera-side account lockout.

---

## G. Tests added

**52 new tests, all failing-first verified against the pre-fix code.**

I temporarily reverted each fix and confirmed the tests actually catch the
defect rather than merely passing:

* revert Defect 1 → 3 failures in `test_probe_outcomes.py`
* revert Defects 2+3 → 3 failures in `test_health_transitions.py`
* Defects 4+5 were **discovered by** the new tests failing on first run

One test was found vacuous during that check (a device starting OFFLINE also
ended OFFLINE under the buggy code) and was strengthened to start ACTIVE.

`test_probe_outcomes.py` (14) — adapter gap / timeout / connection reset /
HTTP 500 → `unknown`; genuine `ter:ActionNotSupported` and "no storage
configuration" → `unsupported`; legacy reports without `outcome` preserve
their verdict; probe hang under timeout.

`test_health_transitions.py` (19) — staleness transition to OFFLINE; boundary
non-transition; transition fires exactly once; a quiet edge node does not
condemn its cameras (no 16 false alarms on a WAN blip); recovery never
inferred from silence; five non-in-service states never marked offline;
DEGRADED can still fall offline; site sweep tallies; soft-deleted devices
excluded; sweep idempotent across worker restarts; the four telemetry ingest
guards.

`test_edge_command_lifecycle.py` (19) — queue → heartbeat → claim → result;
no double dispatch; re-arm after dispatch timeout; abandonment instead of
infinite retry; expiry before dispatch; replayed result is idempotent and a
late failure retry cannot undo a recorded success; cross-site result
rejected; unknown command 404; plus the seven credential-security tests.

---

## H. Verification results (all executed)

| Gate | Command | Result |
|---|---|---|
| Python tests | `pytest -q` | **272 passed, 2 skipped, 0 failed** (was 220/2) |
| Lint | `ruff check app tests` | **All checks passed** |
| TypeScript | `npx tsc --noEmit` | **0 errors** |
| Next.js build | `npx next build` | **Success, 16 routes** |
| Migration up | `alembic upgrade head` | **EXIT 0** |
| Migration down | `alembic downgrade base` | **EXIT 0** |
| Migration heads | `alembic heads` | **`d4e92a6b7c15` (single head)** |
| Kubernetes | `scripts/check_manifests.py` | **21 resources valid** |
| Edge agent | AST parse of `agent/agent.py` | **OK** |
| OpenAPI | `app.openapi()` | **108 paths** |
| Android build | — | **BLOCKED — no JDK, SDK or Gradle in this environment** |

Test count by new file confirmed individually: 14 + 19 + 19 = 52.

---

## I. Remaining blockers

1. **No camera hardware.** Every device-facing path is exercised against the
   adapter layer, not against a real Hikvision or Dahua unit. Real-device
   compatibility is **not** claimed. The honest boundary is unchanged from
   M3: the edge agent genuinely executes auth and connectivity, and the API
   never reports "connected" without an edge confirmation — but that has not
   been run against physical hardware.
2. **Android: BLOCKED.** No JDK, Android SDK or Gradle wrapper is present.
   Nothing was compiled and no build success is claimed. The Kotlin sources
   and `docs/ANDROID_INSTALLER_API.md` remain contract-level only.
3. **`subscribe_events` (28 adapters), `get_recording_index` (28), PTZ
   presets, playback, two-way audio remain unimplemented.** This is now
   *honestly represented* rather than fixed: they surface as `unknown` with
   "SentriX cannot test this on this device model yet", not as
   "Not available". Implementing them safely requires vendor hardware to
   observe real behaviour; faking them was explicitly out of scope.
4. **Multi-node sites.** `_expire_stale` and `claim_for_node` are correct for
   one node per site. Concurrent heartbeats from replicas of the *same* node
   rely on transaction isolation rather than `SELECT ... FOR UPDATE SKIP
   LOCKED`; under Postgres with a genuinely duplicated node identity a
   command could be double-dispatched. Not reachable in the current
   one-token-per-node enrolment model.
5. **`edge_config` remains org-scoped** at `edge.py:387`. It returns channel
   config filtered by `node.site_id`, so the data is correctly scoped; the
   node lookup itself was left as found because changing it has no security
   effect here.

---

## J. Production readiness

**7.5 / 10** — up from roughly 6.5 at the end of M3.

What that means concretely. The control plane, tenant isolation, credential
handling, command durability and health semantics are now in a state I would
be willing to run for a paying customer: 272 tests, no known IDOR, no
credential leakage path, no state corruption path, and clean lint/type/build
/migration gates.

What holds it below 9. Nothing in this repository has ever spoken to a real
camera. Five defects were found in a codebase that had already passed three
accepted milestones — two of them security-relevant and one a hard 500 on a
diagnostic endpoint — purely by writing tests for paths nobody had tested.
That rate suggests the untested surface still holds defects, and the largest
untested surface is precisely the one that needs hardware. Android is
unbuilt. Until a pilot site runs real cameras through this for a week, a
higher score would be a guess presented as a measurement.

---

## K. Commit

`c7a6e3ee945f7df1c57ebe89ce6e8df18891d829` on `arena/019ff745-sentrix-ai`

Parent: `d5ca0ab` (Milestone 3). 11 files changed: 5 source files, 1 schema,
2 web files, 3 new test files, 1 report. No migration.
