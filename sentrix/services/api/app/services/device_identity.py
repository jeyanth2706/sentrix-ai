"""Brand, OEM lineage, and adapter selection — recorded, never guessed away.

A large share of the Indian CCTV market is rebadged hardware. A customer buys
"Prama", "CP Plus", "Godrej", or "Trueview"; inside is a Hikvision, Dahua, or
Secureye board. UDAL already resolves this correctly at the protocol layer —
``detect_oem_lineage()`` picks the OEM parent's adapter so the device actually
works. This module is about what gets *persisted* afterwards.

Four facts are kept apart deliberately:

* **brand_purchased** — what the customer believes they own. Sourced from
  what the installer typed, and authoritative for display and invoices.
* **brand_detected** — what the device reported about itself.
* **oem_lineage** — the true manufacturer behind a rebadge.
* **adapter_id** — the driver actually in use.

The rule enforced here: *never silently overwrite the customer's brand.* If an
installer records "Godrej" and the device answers "Hikvision", both are kept,
the discrepancy is recorded as evidence, and the display name stays Godrej.
Overwriting it would mean a customer opening their dashboard to find
equipment they never bought — which reads as a bug or a swap, and generates a
support call every single time.
"""

from __future__ import annotations

from typing import Any

# Confidence attached to each kind of evidence, strongest first. These are
# ordering weights for explaining a decision, not probabilities.
EVIDENCE_WEIGHT = {
    "device_reported": 0.95,  # the device answered a credentialled query
    "oem_lineage": 0.90,  # known rebadge mapping confirmed by the device
    "ws_discovery": 0.75,  # ONVIF scope advertised on the network
    "http_signature": 0.60,  # login page fingerprint
    "mac_oui": 0.55,  # OUI registry lookup
    "user_supplied": 0.50,  # what the installer typed
    "adapter": 0.30,  # fallback resolution only
}


def _norm(v: str | None) -> str | None:
    return v.strip() if isinstance(v, str) and v.strip() else None


def _same_brand(a: str | None, b: str | None) -> bool:
    if not a or not b:
        return False
    return a.strip().casefold() == b.strip().casefold()


def resolve_identity(
    *,
    purchased_brand: str | None,
    detected_brand: str | None,
    evidence: dict[str, Any] | None,
    adapter_id: str | None,
    model: str | None = None,
    oem_lineage: str | None = None,
) -> dict[str, Any]:
    """Decide what to persist for a device's brand identity.

    Returns the fields to write plus a human-readable explanation. Nothing is
    discarded: where the purchased and detected brands disagree, both survive.
    """
    evidence = dict(evidence or {})
    purchased = _norm(purchased_brand)
    detected = _norm(detected_brand) or _norm(evidence.get("device_reported"))
    # UDAL reports lineage on the identity record; the adapter-switch
    # evidence carries it too. Either is authoritative.
    lineage = _norm(oem_lineage) or _norm(evidence.get("oem_lineage"))

    # Confidence comes from the strongest piece of evidence present.
    confidence = 0.0
    for key, weight in EVIDENCE_WEIGHT.items():
        if evidence.get(key):
            confidence = max(confidence, weight)
    if detected and not confidence:
        confidence = EVIDENCE_WEIGHT["device_reported"]
    if purchased and not detected and not confidence:
        confidence = EVIDENCE_WEIGHT["user_supplied"]

    notes: list[str] = []
    conflict = False

    if purchased and detected and not _same_brand(purchased, detected):
        if lineage and _same_brand(detected, lineage):
            # The expected, benign case: a known rebadge.
            notes.append(
                f"{purchased} units of this model are manufactured by {lineage}. "
                f"SentriX uses the {lineage} adapter to talk to it and continues "
                f"to show it as {purchased}."
            )
        else:
            conflict = True
            notes.append(
                f"This device identifies itself as {detected}, but it was recorded "
                f"as {purchased}. Both have been kept — the recorded brand is "
                f"unchanged. Confirm the unit if this is unexpected."
            )
            evidence["brand_conflict"] = {"recorded": purchased, "reported": detected}

    if lineage and not _same_brand(lineage, detected or ""):
        notes.append(f"OEM lineage: {lineage}.")

    if reason := evidence.get("adapter_switched_reason"):
        notes.append(str(reason))

    # Display brand: the customer's, always, when they gave one.
    display_brand = purchased or detected or lineage

    return {
        "brand_purchased": purchased,
        "brand_detected": detected,
        "oem_lineage": lineage,
        "manufacturer": display_brand,
        "model": _norm(model) or _norm(evidence.get("model")),
        "adapter_id": adapter_id,
        "identification_confidence": round(confidence, 2),
        "identification_evidence": evidence,
        "brand_conflict": conflict,
        "notes": notes,
    }


def apply_identity(device: Any, resolved: dict[str, Any]) -> None:
    """Write a resolved identity onto a Device, preserving what is known.

    Never clears an existing value with ``None``: a re-probe that fails to
    read the model number must not erase the model recorded at onboarding.
    """
    for field in (
        "brand_purchased",
        "brand_detected",
        "oem_lineage",
        "manufacturer",
        "model",
        "adapter_id",
        "identification_confidence",
    ):
        value = resolved.get(field)
        if value is not None:
            setattr(device, field, value)

    # Evidence accumulates across probes rather than being replaced, so the
    # trail of how a device was identified stays intact.
    merged = dict(device.identification_evidence or {})
    merged.update(resolved.get("identification_evidence") or {})
    device.identification_evidence = merged
