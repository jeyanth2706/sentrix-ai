"""Milestone 4 — a failed probe is not automatically a refusal.

Milestone 3 shipped a tri-state matrix whose whole promise is that
``unsupported`` means *the device was asked and said no*. The probe layer
underneath it did not keep that promise: ``probe()`` recorded every failure
as ``supported: False``, so three very different events collapsed into one.

* the adapter has no implementation for the capability (says nothing at all
  about the hardware — 28 of the 29 adapters inherit the base raise for
  ``subscribe_events`` and ``get_recording_index``);
* the request timed out or the socket died (the device never answered);
* the device genuinely refused.

Only the third is evidence. These tests pin the classification at the point
it is produced, and pin the matrix's refusal to condemn a feature on the
strength of the other two.
"""

from __future__ import annotations

import asyncio

import pytest

from app.adapters.base import (
    OUTCOME_ADAPTER_GAP,
    OUTCOME_INCONCLUSIVE,
    OUTCOME_OK,
    OUTCOME_REFUSED,
    Capability,
    ChannelInfo,
    DeviceAdapter,
    DeviceIdentity,
    ProbeResult,
    StorageStatus,
    StreamProfile,
)
from app.services.capabilities import UNKNOWN, UNSUPPORTED, build_matrix


class _Adapter(DeviceAdapter):
    """A minimal real adapter; each test decides how storage misbehaves."""

    adapter_id = "test_probe"
    declared_capabilities = (
        Capability.GET_DEVICE_INFO,
        Capability.ENUMERATE_CHANNELS,
        Capability.GET_STREAM_URI,
        Capability.GET_STORAGE_STATUS,
    )

    def __init__(self, *a, storage_error: BaseException | None = None, **kw) -> None:
        super().__init__(*a, **kw)
        self._storage_error = storage_error

    async def get_device_info(self) -> DeviceIdentity:
        return DeviceIdentity(manufacturer="Test", model="T1")

    async def enumerate_channels(self) -> list[ChannelInfo]:
        return [ChannelInfo(index=0, name="Channel 1")]

    async def get_stream_uri(self, channel: int, substream: bool = False) -> StreamProfile:
        return StreamProfile(uri="rtsp://10.0.0.9:554/1", width=1920, height=1080)

    async def get_storage_status(self) -> StorageStatus:
        if self._storage_error is not None:
            raise self._storage_error
        return StorageStatus(total_gb=1000, used_gb=100)


def _outcome(report, capability: str) -> str:
    return next(p.outcome for p in report.probes if p.capability == capability)


# --------------------------------------------------------- classification
@pytest.mark.asyncio
async def test_an_unimplemented_capability_is_an_adapter_gap_not_a_refusal() -> None:
    """The base-class raise means *we* cannot ask, not that the device said no."""
    report = await _Adapter(
        "10.0.0.9", storage_error=NotImplementedError(Capability.GET_STORAGE_STATUS)
    ).probe()

    assert _outcome(report, Capability.GET_STORAGE_STATUS) == OUTCOME_ADAPTER_GAP


@pytest.mark.asyncio
async def test_a_device_reporting_the_feature_absent_is_a_real_refusal() -> None:
    """ONVIF raises NotImplementedError with detail when hardware truly lacks it."""
    report = await _Adapter(
        "10.0.0.9", storage_error=NotImplementedError("Device has no storage configuration")
    ).probe()

    assert _outcome(report, Capability.GET_STORAGE_STATUS) == OUTCOME_REFUSED


@pytest.mark.asyncio
async def test_a_timeout_is_inconclusive() -> None:
    report = await _Adapter("10.0.0.9", storage_error=TimeoutError()).probe()

    assert _outcome(report, Capability.GET_STORAGE_STATUS) == OUTCOME_INCONCLUSIVE


@pytest.mark.asyncio
async def test_a_dropped_connection_is_inconclusive() -> None:
    report = await _Adapter(
        "10.0.0.9", storage_error=ConnectionResetError("connection reset by peer")
    ).probe()

    assert _outcome(report, Capability.GET_STORAGE_STATUS) == OUTCOME_INCONCLUSIVE


@pytest.mark.asyncio
async def test_a_server_error_is_inconclusive_not_a_denial() -> None:
    """HTTP 500 is the firmware falling over, not the feature being absent."""
    report = await _Adapter(
        "10.0.0.9", storage_error=RuntimeError("SOAP fault: HTTP 500 Internal Server Error")
    ).probe()

    assert _outcome(report, Capability.GET_STORAGE_STATUS) == OUTCOME_INCONCLUSIVE


@pytest.mark.asyncio
async def test_an_explicit_unsupported_operation_is_a_refusal() -> None:
    report = await _Adapter(
        "10.0.0.9", storage_error=RuntimeError("ter:ActionNotSupported")
    ).probe()

    assert _outcome(report, Capability.GET_STORAGE_STATUS) == OUTCOME_REFUSED


@pytest.mark.asyncio
async def test_a_successful_probe_is_ok_and_effective() -> None:
    report = await _Adapter("10.0.0.9").probe()

    assert _outcome(report, Capability.GET_STORAGE_STATUS) == OUTCOME_OK
    assert Capability.GET_STORAGE_STATUS in report.effective


@pytest.mark.asyncio
async def test_a_slow_capability_times_out_rather_than_hanging_the_probe() -> None:
    """The probe must bound itself; an installer cannot wait on a dead socket."""

    async def _hang() -> StorageStatus:
        await asyncio.sleep(30)
        raise AssertionError("should never complete")

    adapter = _Adapter("10.0.0.9")
    adapter.timeout = 0.05
    adapter.get_storage_status = _hang  # type: ignore[method-assign]

    report = await asyncio.wait_for(adapter.probe(), timeout=5)

    assert _outcome(report, Capability.GET_STORAGE_STATUS) == OUTCOME_INCONCLUSIVE


# ------------------------------------------------- effect on the product
@pytest.mark.asyncio
async def test_an_adapter_gap_never_reaches_the_installer_as_unsupported() -> None:
    """The regression this whole change exists to prevent."""
    report = await _Adapter(
        "10.0.0.9", storage_error=NotImplementedError(Capability.GET_STORAGE_STATUS)
    ).probe()

    matrix = build_matrix(report.as_dict(), channels=[], adapter_id="test_probe")

    assert matrix["features"]["storage"]["state"] == UNKNOWN
    assert matrix["summary"]["unsupported"] == 0, (
        "a capability our own adapter cannot test must never be reported as "
        "a limitation of the customer's hardware"
    )


@pytest.mark.asyncio
async def test_a_timed_out_probe_leaves_the_feature_unknown() -> None:
    report = await _Adapter("10.0.0.9", storage_error=TimeoutError()).probe()

    matrix = build_matrix(report.as_dict(), channels=[], adapter_id="test_probe")

    assert matrix["features"]["storage"]["state"] == UNKNOWN
    assert matrix["summary"]["unsupported"] == 0


@pytest.mark.asyncio
async def test_a_genuine_refusal_still_reaches_the_installer_as_unsupported() -> None:
    """The fix must not make the matrix uselessly vague."""
    report = await _Adapter(
        "10.0.0.9", storage_error=RuntimeError("ter:ActionNotSupported")
    ).probe()

    matrix = build_matrix(report.as_dict(), channels=[], adapter_id="test_probe")

    assert matrix["features"]["storage"]["state"] == UNSUPPORTED


def test_an_unknown_feature_explains_why_it_is_unknown() -> None:
    """"Not tested" is only useful to an installer if it says who failed to test."""
    gap = build_matrix(
        {
            "declared": ["get_storage_status"],
            "effective": [],
            "probes": [
                {
                    "capability": "get_storage_status",
                    "supported": False,
                    "outcome": OUTCOME_ADAPTER_GAP,
                }
            ],
        }
    )["features"]["storage"]

    unreachable = build_matrix(
        {
            "declared": ["get_storage_status"],
            "effective": [],
            "probes": [
                {
                    "capability": "get_storage_status",
                    "supported": False,
                    "outcome": OUTCOME_INCONCLUSIVE,
                }
            ],
        }
    )["features"]["storage"]

    assert gap["state"] == unreachable["state"] == UNKNOWN
    assert gap["note"] != unreachable["note"]
    assert "SentriX" in gap["note"]


# ----------------------------------------------------------- compatibility
def test_a_report_stored_before_outcomes_existed_keeps_its_meaning() -> None:
    """Matrices already in the database must not silently change verdict."""
    legacy = build_matrix(
        {
            "declared": ["ptz_control", "ptz_preset"],
            "effective": [],
            # No `outcome` key: written by the previous release.
            "probes": [
                {"capability": "ptz_control", "supported": False},
                {"capability": "ptz_preset", "supported": False},
            ],
        },
        channels=[{"index": 0, "is_ptz": False}],
    )

    assert legacy["features"]["ptz"]["state"] == UNSUPPORTED


def test_probe_results_default_their_outcome_from_the_boolean() -> None:
    assert ProbeResult("x", True).outcome == OUTCOME_OK
    assert ProbeResult("x", False).outcome == OUTCOME_REFUSED
    assert ProbeResult("x", False, outcome=OUTCOME_ADAPTER_GAP).outcome == OUTCOME_ADAPTER_GAP
