"""Phase 6 — the tri-state capability matrix.

The distinction the whole feature rests on: *unsupported* means we tried and
the device refused; *unknown* means we never got a straight answer. Collapsing
the second into the first is how a customer ends up told their camera cannot
do something it does perfectly well — and how a support call becomes an
argument. These tests pin that separation in place.
"""

from __future__ import annotations

import pytest

from app.services.capabilities import (
    FEATURES,
    SUPPORTED,
    UNKNOWN,
    UNSUPPORTED,
    build_matrix,
    unknown_matrix,
)


def _report(**kw) -> dict:
    base = {
        "declared": [],
        "effective": [],
        "probes": [],
        "quirks": [],
        "notes": [],
        "probed_at": "2026-08-13T09:00:00+00:00",
    }
    base.update(kw)
    return base


def _states(matrix: dict) -> dict[str, str]:
    return {k: v["state"] for k, v in matrix["features"].items()}


# ----------------------------------------------------------------- nothing
def test_an_unprobed_device_is_all_unknown_and_never_unsupported() -> None:
    m = unknown_matrix("hikvision")

    assert m["summary"]["unknown"] == m["summary"]["total"] == len(FEATURES)
    assert m["summary"]["unsupported"] == 0
    assert m["summary"]["supported"] == 0
    assert m["probe_performed"] is False
    assert m["usable_for_ai"] is False, "nothing proven means nothing promised"


def test_no_report_is_treated_as_unknown_not_as_a_dead_device() -> None:
    m = build_matrix(None, channels=[], adapter_id="onvif_generic")
    assert set(_states(m).values()) == {UNKNOWN}
    assert m["summary"]["unsupported"] == 0


# -------------------------------------------------------------- positive
def test_a_successful_probe_marks_the_feature_supported() -> None:
    m = build_matrix(
        _report(
            declared=["get_stream_uri", "snapshot"],
            effective=["get_stream_uri", "snapshot"],
            probes=[
                {"capability": "get_stream_uri", "supported": True},
                {"capability": "snapshot", "supported": True},
            ],
        ),
        channels=[{"index": 0}],
        adapter_id="hikvision",
    )
    states = _states(m)

    assert states["live_stream"] == SUPPORTED
    assert states["snapshots"] == SUPPORTED
    assert m["features"]["live_stream"]["source"] == "probe"
    assert m["usable_for_ai"] is True


def test_a_failed_probe_marks_the_feature_unsupported() -> None:
    """PTZ tested and refused on every route is a real negative."""
    m = build_matrix(
        _report(
            declared=["ptz_control", "ptz_preset"],
            effective=[],
            probes=[
                {"capability": "ptz_control", "supported": False},
                {"capability": "ptz_preset", "supported": False},
            ],
        ),
        channels=[{"index": 0, "is_ptz": False}],
        adapter_id="hikvision",
    )
    assert _states(m)["ptz"] == UNSUPPORTED
    assert m["features"]["ptz"]["source"] == "probe"


# ------------------------------------------------------ the critical rule
def test_a_declared_but_untested_capability_stays_unknown() -> None:
    """A vendor's claim is not evidence. It is also not a denial."""
    m = build_matrix(
        _report(declared=["subscribe_events"], effective=[], probes=[]),
        channels=[{"index": 0}],
        adapter_id="hikvision",
    )
    assert _states(m)["events"] == UNKNOWN
    assert m["summary"]["unsupported"] == 0


def test_a_partially_probed_feature_does_not_become_unsupported() -> None:
    """One failed route out of several is not proof the feature is missing."""
    m = build_matrix(
        _report(
            declared=["get_recording_index", "fetch_recorded_segment"],
            effective=["get_recording_index"],
            probes=[
                {"capability": "get_recording_index", "supported": True},
                # fetch_recorded_segment never tested
            ],
        ),
        channels=[{"index": 0}],
        adapter_id="dahua",
    )
    assert _states(m)["playback"] in (SUPPORTED, UNKNOWN)
    assert _states(m)["playback"] != UNSUPPORTED


def test_an_empty_effective_set_does_not_condemn_every_feature() -> None:
    """A probe that timed out proves nothing about the hardware."""
    m = build_matrix(
        _report(declared=["get_stream_uri", "snapshot", "ptz_control"], effective=[], probes=[]),
        channels=[],
        adapter_id="onvif_generic",
    )
    assert m["summary"]["unsupported"] == 0
    assert m["summary"]["unknown"] == len(FEATURES)


# ------------------------------------------------------ channel metadata
def test_channel_metadata_can_confirm_ptz_and_audio() -> None:
    m = build_matrix(
        _report(effective=["get_stream_uri"], probes=[{"capability": "get_stream_uri", "supported": True}]),
        channels=[{"index": 0, "is_ptz": True, "has_audio": True}],
        adapter_id="hikvision",
    )
    states = _states(m)
    assert states["ptz"] == SUPPORTED
    assert states["audio"] == SUPPORTED


def test_channel_metadata_never_downgrades_a_probed_success() -> None:
    """A dome that answered a PTZ command is PTZ, whatever the flag says."""
    m = build_matrix(
        _report(
            effective=["ptz_control"],
            probes=[{"capability": "ptz_control", "supported": True}],
        ),
        channels=[{"index": 0, "is_ptz": False, "has_audio": False}],
        adapter_id="hikvision",
    )
    assert _states(m)["ptz"] == SUPPORTED


# ------------------------------------------------------------ AI gating
def test_ai_is_not_offered_without_a_working_stream() -> None:
    """Billing a customer for analysis of video we cannot fetch is indefensible."""
    m = build_matrix(
        _report(
            declared=["get_stream_uri"],
            effective=[],
            probes=[{"capability": "get_stream_uri", "supported": False}],
        ),
        channels=[{"index": 0}],
        adapter_id="onvif_generic",
    )
    assert m["usable_for_ai"] is False
    assert m["blocking_gaps"], "the installer must be told why AI is unavailable"


def test_every_feature_row_is_fully_described() -> None:
    """The app renders these directly, so no field may be missing."""
    m = build_matrix(
        _report(effective=["get_stream_uri"], probes=[{"capability": "get_stream_uri", "supported": True}]),
        channels=[{"index": 0}],
        adapter_id="hikvision",
    )
    for name, row in m["features"].items():
        assert row["state"] in (SUPPORTED, UNSUPPORTED, UNKNOWN), name
        assert row["label"] and row["group"], name
        assert row["source"], name


@pytest.mark.parametrize(
    "feature",
    [
        "live_stream",
        "rtsp",
        "onvif",
        "snapshots",
        "events",
        "motion_detection",
        "person_detection",
        "vehicle_detection",
        "audio",
        "ptz",
        "playback",
        "recording",
        "storage",
        "health_metrics",
        "configuration",
        "ai_inference",
    ],
)
def test_every_capability_named_in_the_brief_is_reported(feature: str) -> None:
    assert feature in FEATURES
    assert feature in unknown_matrix("hikvision")["features"]
