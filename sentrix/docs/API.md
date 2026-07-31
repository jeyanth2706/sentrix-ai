# SentriX AI — API Reference

Base URL: `https://api.sentrix.gridvane.in/api/v1`
Interactive documentation: `/docs` · Schema: `/openapi.json`

**89 operations across 75 paths.**

---

## Authentication

Tenancy is carried by the bearer token. There is no `org_id` in any path, so
cross-tenant access is a token-forgery problem rather than a path-manipulation
problem.

```bash
# Password
curl -X POST $API/auth/login \
  -H 'Content-Type: application/json' \
  -d '{"email":"owner@example.in","password":"..."}'

# Mobile OTP — the primary path in India
curl -X POST $API/auth/otp/request -d '{"phone":"+919876543210"}'
curl -X POST $API/auth/otp/verify  -d '{"phone":"+919876543210","code":"123456"}'
```

Access tokens live 15 minutes. Refresh tokens rotate and carry **reuse
detection**: presenting an already-used token revokes the whole family.

API keys are also supported via `X-API-Key: sx_live_…`.

---

## Errors — RFC 9457 Problem Details

```json
{
  "type": "https://docs.gridvane.in/errors/gated-skill-not-authorised",
  "title": "Gated skill not authorised",
  "status": 403,
  "code": "GATED_SKILL_NOT_AUTHORISED",
  "detail": "This skill processes biometric or identifying data and requires a legal attestation, a completed DPIA, two-person authorisation and recent MFA.",
  "request_id": "01J8X…",
  "hints": [
    "Complete the DPIA at POST /api/v1/compliance/dpia",
    "Record the legal attestation at POST /api/v1/compliance/attestation",
    "Re-authenticate with MFA within the last 15 minutes"
  ]
}
```

`hints` carry the operator's next action, not just a restatement of failure.

| Code | Status | Meaning |
|---|---|---|
| `UNAUTHENTICATED` | 401 | Missing or invalid token |
| `MFA_REQUIRED` | 401 | Step-up authentication needed |
| `FORBIDDEN` | 403 | Insufficient permission |
| `CAMERA_RESTRICTED` | 403 | Camera on the caller's deny-list |
| `GATED_SKILL_NOT_AUTHORISED` | 403 | Attestation or DPIA missing |
| `PLAN_LIMIT_EXCEEDED` | 402 | Upgrade required |
| `VALIDATION_FAILED` | 422 | Per-field errors included |
| `RATE_LIMITED` | 429 | With `Retry-After` |
| `DEVICE_UNREACHABLE` | 503 | Device did not respond |
| `CAPABILITY_UNSUPPORTED` | 501 | Probing proved the device cannot do this |

---

## Key flows

### Onboard a mixed-brand site

```bash
# 1. Discover — ownership affirmation is mandatory and audited
POST /sites/{site_id}/discovery
{"ownership_affirmed": true, "use_ws_discovery": true,
 "subnets": ["192.168.1.0/24"]}

# 2. Auto-configure: fingerprint → resolve adapter (following OEM lineage)
#    → enumerate channels → probe real capabilities
POST /devices/auto-configure
{"site_id":"…","ip_address":"192.168.1.64",
 "credentials":{"username":"admin","password":"…"},
 "ownership_affirmed": true}
```

### Arm a skill — simulation first

```bash
# Predicts daily alert volume BEFORE the camera goes live.
POST /channels/{id}/skills/zone.intrusion/simulate
{"config":{"zones":[{"name":"Strong Room",
 "polygon":[[0.1,0.2],[0.9,0.2],[0.9,0.9],[0.1,0.9]]}]},"hours":48}

→ {"predicted_alerts_per_day": 2.3, "alert_budget": 40,
   "within_budget": true,
   "recommendation": "About 2 alerts per day. Comfortably within budget — safe to arm."}

PUT /channels/{id}/skills/zone.intrusion
```

A configuration predicted to exceed the alert budget is **rejected** unless
explicitly overridden. An operator who mutes notifications is a churned
customer.

### Natural-language search

```bash
POST /search/natural
{"query": "இன்று மாலை 6 மணிக்கு பிறகு வந்தவர்களை காட்டு"}
```

Returns the parsed interpretation (so a misparse can be corrected), ranked
results, and `caveats` stating what could **not** be evaluated.

### Billing

```bash
GET  /billing/plans                    # two meters: site fee + AI channel
GET  /billing/estimate                 # CGST/SGST vs IGST split explained
POST /billing/invoices/generate        # GST-compliant tax invoice
POST /billing/payments/intent          # provider-agnostic
POST /billing/mandates                 # UPI AutoPay / NACH
```

---

## Rate limits

| Tier | Read | Write | Search | Copilot |
|---|---:|---:|---:|---:|
| Free | 60/min | 10/min | 5/day | 5/day |
| Business | 600/min | 120/min | 200/day | 100/day |
| Professional | 3,000/min | 600/min | 2,000/day | 1,000/day |
| Enterprise | 12,000/min | 2,400/min | fair use | fair use |

---

## Idempotency

All non-GET requests accept `Idempotency-Key`. Edge event ingestion requires
a client-generated key per event, so a store-and-forward replay after
reconnection cannot create duplicates.
