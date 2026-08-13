"""Phase 9 regression guard — the UDAL layer this milestone builds on.

Milestone 2 extends the adapter layer; it must not quietly shrink it. These
tests pin the properties the rest of the stack assumes: every adapter stays
registered, resolution never dead-ends, rebadge lineage still routes to the
OEM parent, and no adapter has acquired a vendor SDK dependency.
"""

from __future__ import annotations

import pytest

from app.adapters import registry
from app.adapters.onvif import detect_oem_lineage

# The adapter count at the start of milestone 2. Adding adapters is fine and
# this number should be raised deliberately; losing one is a regression.
BASELINE_ADAPTER_COUNT = 29


def _adapters() -> dict:
    return dict(registry._adapters)


def test_every_adapter_is_still_registered() -> None:
    assert len(_adapters()) >= BASELINE_ADAPTER_COUNT, (
        f"adapter count fell below the {BASELINE_ADAPTER_COUNT} present at the "
        "start of this milestone — an adapter was dropped"
    )


def test_no_adapter_requires_a_vendor_sdk() -> None:
    """A vendor SDK would break the pure-Python edge image."""
    offenders = [aid for aid, a in _adapters().items() if getattr(a, "requires_sdk", False)]
    assert offenders == []


def test_unknown_hardware_falls_back_to_generic_onvif() -> None:
    """An unrecognised camera must still be operable, never unresolvable."""
    adapter = registry.resolve("no-such-brand-9000")
    assert adapter is not None
    assert adapter.adapter_id == "onvif_generic"


@pytest.mark.parametrize(
    ("brand", "oem"),
    [
        ("Prama", "Hikvision"),
        ("Godrej", "Hikvision"),
        ("EZVIZ", "Hikvision"),
        ("CP Plus", "Dahua"),
        ("Imou", "Dahua"),
        ("Trueview", "Xiongmai"),
        ("Zicom", "Xiongmai"),
        ("Hi-Focus", "TVT"),
    ],
)
def test_rebadged_brands_still_resolve_to_their_oem_parent(brand: str, oem: str) -> None:
    """The lineage table is what makes Indian-market rebadges work at all."""
    assert detect_oem_lineage(brand, None) == oem


def test_a_first_party_brand_has_no_lineage() -> None:
    """Hikvision is not a rebadge of itself; a false lineage would mis-route."""
    assert detect_oem_lineage("Hikvision", None) is None
    assert detect_oem_lineage("Matrix", None) is None


def test_every_adapter_exposes_the_contract_the_edge_calls() -> None:
    """The edge runner calls these by name on whatever adapter resolution picks."""
    required = ("get_device_info", "enumerate_channels", "get_stream_uri")
    for adapter_id, adapter in _adapters().items():
        for method in required:
            assert callable(getattr(adapter, method, None)), (
                f"{adapter_id} is missing {method}()"
            )


def test_every_adapter_has_a_stable_identity() -> None:
    for adapter_id, adapter in _adapters().items():
        assert adapter.adapter_id, f"{adapter_id} has no adapter_id"
        assert getattr(adapter, "version", None), f"{adapter_id} has no version"
