# SentriX AI — DPDP Compliance

*A product of Gridvane AI Solutions.*

---

## Role split

| Data | Gridvane's role | Customer's role |
|---|---|---|
| Video, events, biometric templates | **Data Processor** | **Data Fiduciary** |
| Account holders, users, billing | **Data Fiduciary** | Data Principal |

This split matters enormously: the customer owns the lawful-basis decision for
surveillance; we own the security safeguards. **We must never let a customer
believe that subscribing makes them compliant.** We give them the tools; they
hold the obligation. Marketing is bound by this.

---

## Timeline

| Date | What activates |
|---|---|
| 13 Nov 2025 | DPDP Rules notified; Data Protection Board constituted |
| 13 Nov 2026 | Consent Manager registration opens |
| **13 May 2027** | **All substantive obligations. No grace period.** |

Penalties: up to ₹250 crore for security-safeguard failures, ₹200 crore each
for breach-notification and children's-data failures. They stack.

---

## Gated skills

Face recognition, face attendance, ANPR and weapon detection require **all
seven** conditions before they can be enabled:

1. `skill:gated` permission (Owner role only)
2. `gated_allowed` flag on the membership, granted explicitly
3. MFA verified within the last 15 minutes
4. A legal attestation naming an accountable person and lawful basis
5. A completed DPIA
6. Two **distinct** administrator approvers on that DPIA
7. A DPIA review date that has not lapsed

Enforced in `app/api/deps.py::require_gated_skill_authorisation`. Attempting
to enable one without them returns `GATED_SKILL_NOT_AUTHORISED` with the exact
remediation steps.

### Prohibited by design

Not built, and will not be built:

- Emotion inference
- Demographic profiling
- Caste, religion or ethnicity inference
- Mass public-space identification outside the customer's own premises
- Automated adverse decisions without human review

Accepting the FRT Rider is a hard validation requirement on the attestation
endpoint — the request is rejected without it.

---

## Retention

| Data class | Default | Hard maximum |
|---|---|---|
| Raw video | 30 d | 365 d |
| Event clips | 90 d | 365 d |
| Embeddings | 90 d | 365 d |
| **Biometric templates** | **30 d** | **180 d — enforced in the schema** |
| Structured events | 365 d | 1095 d |
| Audit log | 1095 d | 2555 d |

The hourly retention worker deletes expired objects and writes a
`deletion_proof` — a SHA-256 receipt binding the object, its content hash and
the moment of deletion — which survives the media itself. Legal hold always
overrides the retention clock.

---

## Audit trail

Every authentication, permission change, configuration change, footage view,
export and search is recorded and hash-chained per organisation:

```
entry_hash = SHA256(prev_hash | canonical_json(entry))
```

`POST /api/v1/compliance/audit/verify` re-walks the chain and reports the
exact entry where integrity breaks. That is what makes the log evidentiary
rather than merely informative.

---

## Compliance posture

`GET /api/v1/compliance/posture` returns a weighted score with named gaps and
the specific endpoint that fixes each one:

| Component | Weight |
|---|---|
| Notice signage published | 25 |
| Retention configured | 20 |
| DPIA valid for enabled gated skills | 20 |
| Admin MFA coverage | 15 |
| No weak device credentials | 10 |
| No overdue data-principal requests | 10 |

This turns a legal obligation into a visible, fixable checklist — and it is
the strongest renewal hook in the product.

---

## STQC / Essential Requirements

Two distinct things, frequently conflated:

**The customer's cameras.** The April 2026 mandate governs the *sale* of new
cameras, not the operation of units already installed. ER status is therefore
reported as **advisory intelligence** for procurement planning, never as an
alarm. No competitor offers this.

**Our own appliance.** When a Gridvane-branded edge appliance ships it becomes
an internet-connected device in the surveillance chain, and we pursue STQC ER
certification for it. Until then we build to the same principles voluntarily:
secure boot, encrypted communication, no hardcoded credentials, signed
updates.

---

## Breach response

```
T+0h    Detection → severity assigned → IR commander named
T+1h    Containment: revoke tokens and certs, isolate, snapshot forensics
T+4h    Scope: which orgs, which principals, which data classes
T+12h   Preliminary root cause; holding notice to affected customers
T+24h   DPO drafts the Data Protection Board notification
T+72h   BOARD NOTIFICATION FILED · affected principals notified
T+7d    Full RCA published to affected customers
```

Rehearsed quarterly as a tabletop with a fresh scenario. An incident-response
plan that has never been executed is a document, not a capability.
