"""Phase 4 — brand, OEM lineage and identification confidence.

The rule these tests defend: the brand the customer bought is a business
fact, and device fingerprinting is an engineering observation. When the two
disagree the observation is recorded, never substituted, because the invoice,
the AMC contract and the warranty claim all name the brand on the box.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.services.device_identity import (
    EVIDENCE_WEIGHT,
    apply_identity,
    resolve_identity,
)


def _device(**kw):
    """A stand-in for the Device row, with only the identity columns."""
    base = {
        "brand_purchased": None,
        "brand_detected": None,
        "oem_lineage": None,
        "manufacturer": None,
        "model": None,
        "adapter_id": None,
        "identification_confidence": None,
        "identification_evidence": None,
    }
    base.update(kw)
    return SimpleNamespace(**base)


# ------------------------------------------------------------- rebadging
def test_rebadged_unit_keeps_the_purchased_brand() -> None:
    """A Godrej camera built by Hikvision stays a Godrej camera on screen."""
    r = resolve_identity(
        purchased_brand="Godrej",
        detected_brand="Hikvision",
        evidence={"oem_lineage": "Hikvision", "device_reported": "Hikvision"},
        adapter_id="hikvision",
        model="DS-2CD1043G0",
    )

    assert r["brand_purchased"] == "Godrej"
    assert r["brand_detected"] == "Hikvision"
    assert r["oem_lineage"] == "Hikvision"
    # What the customer is shown.
    assert r["manufacturer"] == "Godrej"
    # A known rebadge is not a conflict.
    assert r["brand_conflict"] is False
    assert r["adapter_id"] == "hikvision"


def test_unexpected_brand_is_flagged_but_never_overwrites() -> None:
    """Detection disagreeing with the purchase record is surfaced, not applied."""
    r = resolve_identity(
        purchased_brand="Godrej",
        detected_brand="Dahua",
        evidence={"device_reported": "Dahua"},
        adapter_id="dahua",
    )

    assert r["manufacturer"] == "Godrej", "the recorded brand must survive detection"
    assert r["brand_detected"] == "Dahua"
    assert r["brand_conflict"] is True
    assert r["notes"], "a conflict must be explained to the installer"


def test_detected_brand_is_used_when_nothing_was_purchased_on_record() -> None:
    r = resolve_identity(
        purchased_brand=None,
        detected_brand="CP Plus",
        evidence={"device_reported": "CP Plus"},
        adapter_id="cpplus",
    )
    assert r["manufacturer"] == "CP Plus"
    assert r["brand_conflict"] is False


# ------------------------------------------------------------ confidence
def test_confidence_follows_the_strength_of_the_evidence() -> None:
    """A device that told us its own name beats a MAC prefix guess."""
    strong = resolve_identity(
        purchased_brand=None,
        detected_brand="Hikvision",
        evidence={"device_reported": "Hikvision"},
        adapter_id="hikvision",
    )
    weak = resolve_identity(
        purchased_brand=None,
        detected_brand="Hikvision",
        evidence={"mac_oui": "Hikvision"},
        adapter_id="hikvision",
    )

    assert strong["identification_confidence"] > weak["identification_confidence"]
    assert strong["identification_confidence"] == EVIDENCE_WEIGHT["device_reported"]


def test_no_evidence_yields_low_confidence_not_none() -> None:
    """Falling back to the generic adapter is a guess and must read as one."""
    r = resolve_identity(
        purchased_brand=None,
        detected_brand=None,
        evidence={},
        adapter_id="onvif_generic",
    )
    assert r["identification_confidence"] <= EVIDENCE_WEIGHT["adapter"]


# ------------------------------------------------------------ persistence
def test_apply_identity_never_blanks_an_existing_value() -> None:
    """A re-probe that learns less must not erase what was already known."""
    d = _device(
        brand_purchased="Godrej",
        manufacturer="Godrej",
        model="DS-2CD1043G0",
        oem_lineage="Hikvision",
    )
    resolved = resolve_identity(
        purchased_brand=None,
        detected_brand=None,
        evidence={},
        adapter_id="onvif_generic",
        model=None,
    )

    apply_identity(d, resolved)

    assert d.brand_purchased == "Godrej"
    assert d.model == "DS-2CD1043G0"
    assert d.oem_lineage == "Hikvision"


def test_apply_identity_merges_evidence_instead_of_replacing_it() -> None:
    """Each probe adds to the identification record; history is not discarded."""
    d = _device(identification_evidence={"mac_oui": "Hikvision", "first_seen": "2026-01-01"})
    resolved = resolve_identity(
        purchased_brand=None,
        detected_brand="Hikvision",
        evidence={"device_reported": "Hikvision"},
        adapter_id="hikvision",
    )

    apply_identity(d, resolved)

    assert d.identification_evidence["first_seen"] == "2026-01-01"
    assert d.identification_evidence["device_reported"] == "Hikvision"


@pytest.mark.parametrize("purchased", ["Prama", "EZVIZ", "Imou", "Trueview"])
def test_indian_market_rebadges_resolve_without_losing_the_brand(purchased: str) -> None:
    """The rebadged brands this market actually sells."""
    r = resolve_identity(
        purchased_brand=purchased,
        detected_brand="Hikvision",
        evidence={"oem_lineage": "Hikvision"},
        adapter_id="hikvision",
    )
    assert r["manufacturer"] == purchased
    assert r["oem_lineage"] == "Hikvision"
