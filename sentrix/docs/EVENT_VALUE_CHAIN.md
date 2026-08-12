# SentriX Production Event Value Chain — Implementation Report

Branch `arena/019ff745-sentrix-ai` · base commit `bd360e30` · head `53e97d7`
Milestone: a detection at the edge becomes an incident an operator can see, be
told about, and close.

---

## 1. Files created and modified

**Created (20)**

| Path | Purpose |
|---|---|
| `services/api/app/services/correlation.py` | Event→Incident correlation |
| `services/api/app/services/tracks.py` | Event→Track indexing |
| `services/api/app/services/notifications.py` | Notification decisioning |
| `services/api/app/services/delivery.py` | Provider-abstracted dispatch |
| `services/api/app/services/incidents.py` | Lifecycle + timeline |
| `services/api/app/api/v1/endpoints/notifications.py` | Inbox endpoints |
| `services/api/app/schemas/notification.py` | Notification schemas |
| `services/api/app/core/metrics.py` | Prometheus registry |
| `services/api/app/workers/notifications.py` | Delivery worker |
| `services/api/alembic/versions/b7c14e2f9a03_event_value_chain.py` | Migration |
| `services/api/tests/test_event_chain.py` | 32 tests |
| `web/app/incidents/page.tsx`, `web/app/incidents/[id]/page.tsx`, `web/app/notifications/page.tsx` | Dashboard |
| `android/.../ui/incidents/{IncidentsViewModel,IncidentsScreen,IncidentDetailScreen,NotificationsViewModel,NotificationsScreen}.kt` | Android |
| `infra/k8s/13-notification-worker.yaml` | Dispatcher workload |

**Modified (15)** — `endpoints/ai.py`, `api/v1/router.py`, `core/config.py`,
`models/ai.py`, `models/partner.py`, `schemas/ai.py`, `services/audit.py`,
`services/search.py`, `web/lib/api.ts`, `web/components/Nav.tsx`,
`web/next.config.js`, `android/MainActivity.kt`, `android/data/api/SentrixApi.kt`,
`infra/k8s/30-network-policy.yaml`, `docker-compose.yml`.

Total: **35 files, +5842 / −77**.

## 2. API endpoints added

| Method | Path |
|---|---|
| GET | `/api/v1/incidents` (`state, severity, site_id, channel_id, since, until, cursor, limit`) |
| GET | `/api/v1/incidents/{id}` · `/events` · `/timeline` · `/comments` |
| PATCH | `/api/v1/incidents/{id}` — state, assignee, severity, resolution, legal hold |
| GET | `/api/v1/notifications` (`unread_only, severity, channel, incident_id, cursor, limit`) |
| GET | `/api/v1/notifications/counts` · `/notifications/{id}` |
| POST | `/api/v1/notifications/{id}/read` · `/notifications/read-all` |

OpenAPI: **98 paths, 114 operations, schema valid.**

## 3. Services created

`correlation` · `tracks` · `notifications` · `delivery` · `incidents` — all
plain async functions over `AsyncSession`, callable from endpoint, worker or
test. No business logic was left in the endpoint; `ai.py` orchestrates only.

## 4. Workers

`app/workers/notifications.py` — `drain_once(limit, *, session_factory)` and a
continuous `main()`; `python -m app.workers.notifications [--once]`. Deployed as
a **Deployment**, not a CronJob: a one-minute cron floor would add a minute of
latency to a critical alert. NetworkPolicy `notification-worker-policy` grants
egress to Postgres, Redis, DNS and 443 **excluding RFC1918**, so a tenant-supplied
webhook URL cannot be aimed at an internal service.

## 5. Migration

`b7c14e2f9a03_event_value_chain.py` — adds `tracks.event_id` (unique, FK CASCADE),
notification delivery columns (`status, provider, attempts, last_attempt_at,
next_retry_at, dedupe_key`), unique `uq_notifications_dedupe`, and dispatch index
`ix_notifications_dispatch(status, next_retry_at)`. `batch_alter_table` for SQLite.
No table added; the 45-table schema was inspected first and reused.

## 6. Correlation behaviour

Same camera within **300 s**, or another camera at the same site within **120 s**,
provided the candidate shares `skill_id` and is in `{new, acknowledged,
investigating}`. Severity **ratchets up only**. `last_event_at` and `event_count`
advance; every event is linked. Events below the configured floor (informational)
correlate but do not create incidents. Reasons are explicit:
`already_linked | below_min_severity | window_match | new_incident`.

> Note: the `Incident` model has no `last_activity_at`; the equivalent existing
> column `last_event_at` is used rather than adding a duplicate.

## 7. Track indexing

Populated **only** from real event data: org, site, channel, timestamps, duration,
class, attributes, colour, direction, confidence, zone, dwell, evidence ref,
quality, skill, model ids. Unknown direction is dropped rather than guessed;
missing class becomes `"unknown"`. Nothing is invented.

## 8. Notification behaviour

Ordered suppression: `already_notified → below_channel_severity_floor →
channel_suppressed → alert_budget_exhausted → quiet_hours → no_eligible_recipients
→ duplicate`. Critical is exempt from quiet hours and budget. Recipients are
resolved through existing RBAC, site scope and camera deny-list. `in_app` is
always written so nothing is silently lost.

## 9. Delivery

`InApp | Push | SMS | WhatsApp | Email | Webhook` behind one `Provider` protocol.
Statuses: `queued, sent, delivered, failed, provider_not_configured`. **An
unconfigured provider records `provider_not_configured` — never a fake success.**
Retry with exponential backoff and jitter, capped attempts, `dedupe_key` unique
index for exactly-once. Webhooks are HTTPS-only and signed
`X-Sentrix-Signature: sha256=<hmac>`.

## 10. Android (see §18 for build status)

Real Retrofit calls on the existing DI/auth stack: incident list, detail with
timeline, acknowledge/investigate/resolve/dismiss, notification inbox. No fake
local data. Wired into `MainActivity` as a tabbed Alerts hub plus an
`incident/{id}` route.

## 11. Web

`/incidents` (severity, status, site, camera, time filters), `/incidents/[id]`
(full event→incident→notification→action→resolution timeline) and
`/notifications`. All API-backed; **no mock data**.

Two deployment defects were found and fixed: the client had `http://localhost:8000`
baked into the bundle (works only on a developer laptop — broken behind nginx or
any real domain; now a relative `/api` path that nginx already routes), and
`X-Frame-Options: DENY` admitted no allow-list (default unchanged; `FRAME_ANCESTORS`
opts in a named parent via CSP).

## 12. Security

Cross-tenant reads return **404, not 403** — existence is not disclosed. Verified
live: foreign incident GET/PATCH `404`, foreign incident list empty, inbox private
per recipient, event ingest onto another org's camera `rejected=1, accepted=0`.
Camera deny-list and site scope are honoured in recipient resolution.

## 13. Metrics

Nine series on the **existing** registry, confirmed in `generate_latest` output:
`events_ingested_total`, `incidents_created_total`, `incidents_correlated_total`,
`tracks_indexed_total`, `notifications_created_total`, `notifications_sent_total`,
`notifications_failed_total`, `event_processing_latency`,
`notification_delivery_latency` (plus duplicate/suppressed counters).

## 14. Tests added

32 in `tests/test_event_chain.py`, covering all 23 required cases: ingest chain,
informational, correlation window and gap, severity precedence and total ordering,
replay and intra-batch duplicates, track population and honest nulls, the four
search regressions, lifecycle and illegal transitions, timeline, contributing
events, inbox and read-all, unconfigured provider honesty, genuine in-app delivery,
dispatch idempotency, dedupe keys, repeat drain safety, three cross-tenant cases,
unauthenticated refusal, metrics, audit.

## 15. Full test result

**86 passed, 2 skipped** (baseline 52 passed / 2 skipped). Zero failures, zero
existing tests deleted or weakened. The 2 skips are pre-existing.

## 16. Lint

`ruff check .` → **4 errors, all pre-existing**, proved by running ruff against a
`git worktree` of `bd360e30`: identical output. Zero new lint errors.

## 17. Web build

`npx tsc --noEmit` clean · `npx next build` succeeded, **12 routes**, 102 kB shared JS.

## 18. Migration verification

`upgrade head → downgrade -1 → upgrade head` on a clean database:
`b7c14e2f9a03 → aa38bff1b1cb → b7c14e2f9a03`. Clean both ways.

## 19. Android verification status

**BLOCKED — not compiled.** No JDK, no Android SDK and no Gradle wrapper in this
environment; the toolchain was probed and is absent. Sources were checked for
delimiter balance and import correctness only. **No claim of a successful Android
build is made.** It must be compiled on a machine with the SDK before release.

## 20. Remaining limitations

- Android unbuilt (§19).
- Push/SMS/WhatsApp/Email have no credentials here, so only the
  `provider_not_configured` path is exercised end to end; the transport code
  itself is untested against live providers.
- Correlation windows are heuristic time/skill/site rules — no re-identification
  or cross-camera tracking.
- Verified on SQLite; Postgres/TimescaleDB behaviour under concurrency (notably
  the dedupe unique index under parallel dispatchers) is unproven at load.
- Single dispatcher replica; horizontal scale needs row-level claim locking.

## 21. Production blockers

1. Configure at least one external provider (FCM or SMS) and verify real delivery.
2. Compile and smoke-test the Android app.
3. Load-test ingest→correlate→notify on Postgres with realistic camera counts.
4. Replace `yolo26-s-in-2026.06` — the cascade check reports it is **not cleared
   for commercial use**.
5. Set the webhook signing secret and rotate it through the existing secret store.

## 22. Completion

The event value chain moved from **absent** to **functionally complete and tested**.
Ingest, correlation, track indexing, notification decisioning, provider-abstracted
delivery, lifecycle, audit, metrics, inbox APIs, dashboard and Android client all
exist and are exercised by tests and by a live end-to-end run.

Remaining work is integration and hardening — real providers, an Android build,
and load validation — not missing functionality.

---

### Live end-to-end run (not simulated)

Against a real server on a migrated database:

```
ingest 10 detections  → accepted=10 duplicates=0 rejected=0
                        incidents_created=5 incidents_correlated=5
                        tracks_indexed=10 notifications_queued=20
replay same batch     → accepted=0  duplicates=10  (nothing duplicated)
worker --once         → attempted=32 sent=16 not_configured=16 failed=0
                        in_app  → delivered
                        push    → provider_not_configured   (honest)
lifecycle             → new → acknowledged → investigating → resolved
illegal transition    → 422 VALIDATION_FAILED
cross-tenant          → 404 on GET/PATCH; foreign ingest rejected
```
