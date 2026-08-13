"""Normalised, tri-state capability matrix.

UDAL's ``CapabilityReport`` answers "which adapter methods worked". That is
the right question for the adapter layer and the wrong one for an installer
standing in front of a camera, who needs to know whether *this device* can
do PTZ, keep recordings, or feed the AI pipeline.

The translation matters most in what it refuses to do. Three states, never
two:

``supported``
    A probe actually succeeded against the hardware.
``unsupported``
    A probe actually ran and the device said no.
``unknown``
    Not tested, not testable without credentials, timed out, or the adapter
    does not implement the check.

Collapsing ``unknown`` into ``unsupported`` is the tempting simplification
and it is the one that burns customers: a camera whose PTZ was never probed
gets sold as fixed, or an NVR whose playback timed out once is written off as
having none. The opposite error is worse still — reporting ``supported``
because port 554 is open, then handing an installer a stream that never
opens. So a feature only becomes ``supported`` on positive evidence, and only
becomes ``unsupported`` on negative evidence. Everything else stays honest
about being unknown.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

SUPPORTED = "supported"
UNSUPPORTED = "unsupported"
UNKNOWN = "unknown"

# Product-level features mapped to the UDAL capabilities that evidence them.
# Order matters for display; grouping matches how an installer thinks about a
# site rather than how the protocol is structured.
FEATURES: dict[str, dict[str, Any]] = {
    "live_stream": {
        "label": "Live view",
        "group": "streaming",
        "any_of": ["get_stream_uri"],
        "essential": True,
    },
    "rtsp": {
        "label": "RTSP streaming",
        "group": "streaming",
        "any_of": ["get_stream_uri"],
        "essential": True,
    },
    "onvif": {
        "label": "ONVIF control",
        "group": "protocol",
        "any_of": ["get_device_info", "enumerate_channels"],
    },
    "snapshots": {
        "label": "Snapshots",
        "group": "streaming",
        "any_of": ["snapshot"],
    },
    "events": {
        "label": "Device events",
        "group": "analytics",
        "any_of": ["subscribe_events"],
    },
    "motion_detection": {
        "label": "Motion detection",
        "group": "analytics",
        "any_of": ["subscribe_events"],
        # The device may do motion on-box, but SentriX runs its own detection
        # on the edge regardless, so a "no" here is not a loss of function.
        "note_when_absent": "SentriX performs motion detection on the edge node "
        "instead of relying on the camera.",
    },
    "person_detection": {
        "label": "Person detection",
        "group": "analytics",
        "any_of": [],
        "platform_provided": True,
    },
    "vehicle_detection": {
        "label": "Vehicle detection",
        "group": "analytics",
        "any_of": [],
        "platform_provided": True,
    },
    "audio": {
        "label": "Audio",
        "group": "streaming",
        "any_of": ["two_way_audio"],
        "channel_hint": "has_audio",
    },
    "two_way_audio": {
        "label": "Two-way audio",
        "group": "streaming",
        "any_of": ["two_way_audio"],
    },
    "ptz": {
        "label": "PTZ control",
        "group": "control",
        "any_of": ["ptz_control", "ptz_preset"],
        "channel_hint": "is_ptz",
    },
    "playback": {
        "label": "Recorded playback",
        "group": "recording",
        "any_of": ["get_recording_index", "fetch_recorded_segment"],
    },
    "recording": {
        "label": "On-device recording",
        "group": "recording",
        "any_of": ["get_recording_index", "get_storage_status"],
    },
    "storage": {
        "label": "Storage health",
        "group": "recording",
        "any_of": ["get_storage_status"],
    },
    "health_metrics": {
        "label": "Health metrics",
        "group": "maintenance",
        "any_of": ["get_network_stats", "get_device_info"],
    },
    "configuration": {
        "label": "Remote configuration",
        "group": "maintenance",
        "any_of": ["set_time", "set_credentials", "get_image_settings"],
    },
    "reboot": {
        "label": "Remote reboot",
        "group": "maintenance",
        "any_of": ["reboot"],
    },
    "ai_inference": {
        "label": "AI analytics",
        "group": "analytics",
        "any_of": ["get_stream_uri"],
        "platform_provided": True,
        "requires_stream": True,
    },
}


#: Probe outcomes that count as the device genuinely refusing a capability.
#: Everything else leaves the question open. Reports written before outcomes
#: were recorded carry no ``outcome`` key; those fall back to the old
#: ``supported`` boolean so historic matrices keep their meaning.
REFUSAL_OUTCOMES = frozenset({"refused"})

_INCONCLUSIVE_LABEL = {
    "adapter_gap": "SentriX cannot test this on this device model yet.",
    "inconclusive": "The device did not respond to this check.",
}


def _inconclusive_note(caps: list[str], notes_by_cap: dict[str, str]) -> str:
    """Explain *why* a feature is unknown, in installer language."""
    reasons = {notes_by_cap.get(c, "inconclusive") for c in caps}
    if reasons == {"adapter_gap"}:
        return _INCONCLUSIVE_LABEL["adapter_gap"]
    return _INCONCLUSIVE_LABEL["inconclusive"]


def _verdict(
    feature: str,
    spec: dict[str, Any],
    effective: set[str],
    declared: set[str],
    probed: dict[str, bool],
    refusals: dict[str, bool],
    notes_by_cap: dict[str, str],
) -> tuple[str, str, str | None]:
    """Return (state, source, note) for one feature."""
    caps = spec.get("any_of") or []

    # Features SentriX itself provides, given a usable stream. Their state
    # follows from whether the stream works, not from what the camera claims.
    if spec.get("platform_provided"):
        stream_ok = "get_stream_uri" in effective
        if stream_ok:
            return SUPPORTED, "platform", "Provided by SentriX AI on the edge node."
        if refusals.get("get_stream_uri"):
            return (
                UNSUPPORTED,
                "platform",
                "Requires a working video stream, which this device did not provide.",
            )
        return UNKNOWN, "platform", "Depends on a video stream that has not been verified yet."

    if not caps:
        return UNKNOWN, "none", None

    # Positive evidence: a probe succeeded.
    if any(c in effective for c in caps):
        return SUPPORTED, "probe", None

    # Negative evidence: every relevant capability was *asked* and refused.
    # A probe that timed out, or that only proved our adapter has no
    # implementation, is not a refusal — the device never said no, so the
    # feature stays unknown rather than being written off.
    tested = [c for c in caps if c in probed]
    refused = [c for c in caps if refusals.get(c)]
    if len(refused) == len(caps) and caps:
        return UNSUPPORTED, "probe", spec.get("note_when_absent")

    inconclusive = [c for c in tested if c not in refused]
    if inconclusive and len(tested) == len(caps):
        return (
            UNKNOWN,
            "inconclusive",
            _inconclusive_note(inconclusive, notes_by_cap),
        )

    # Declared but unproven. The adapter believes the device can do this; no
    # probe confirmed it. That is precisely `unknown`, not `supported`.
    if any(c in declared for c in caps):
        return UNKNOWN, "declared", "The adapter expects this to work but it was not verified."

    if tested:
        return UNKNOWN, "partial", "Only some of the required checks completed."

    return UNKNOWN, "not_probed", None


def build_matrix(
    report: dict[str, Any] | None,
    *,
    channels: list[dict[str, Any]] | None = None,
    adapter_id: str | None = None,
) -> dict[str, Any]:
    """Turn a UDAL capability report into the product-level matrix.

    ``report`` is ``CapabilityReport.as_dict()``. ``None`` means nothing has
    been probed, which yields an all-``unknown`` matrix — the correct answer
    for a device discovered but not yet credentialled.
    """
    report = report or {}
    declared = set(report.get("declared") or [])
    effective = set(report.get("effective") or [])
    probed: dict[str, bool] = {}
    # Only outcomes in REFUSAL_OUTCOMES may drive a feature to `unsupported`.
    refusals: dict[str, bool] = {}
    notes_by_cap: dict[str, str] = {}
    for p in report.get("probes") or []:
        cap = p.get("capability")
        if not cap:
            continue
        supported = bool(p.get("supported"))
        probed[cap] = supported
        outcome = p.get("outcome")
        if outcome is None:
            # Legacy report: preserve the original semantics exactly.
            outcome = "ok" if supported else "refused"
        notes_by_cap[cap] = str(outcome)
        refusals[cap] = (not supported) and outcome in REFUSAL_OUTCOMES

    channels = channels or []
    features: dict[str, Any] = {}
    counts = {SUPPORTED: 0, UNSUPPORTED: 0, UNKNOWN: 0}

    for name, spec in FEATURES.items():
        state, source, note = _verdict(
            name, spec, effective, declared, probed, refusals, notes_by_cap
        )

        # Channel metadata is corroborating evidence, never a downgrade. An
        # ONVIF profile advertising a PTZ node is real evidence; its absence
        # is not proof of a fixed camera.
        hint = spec.get("channel_hint")
        if hint and state != SUPPORTED and any(c.get(hint) for c in channels):
            state, source = SUPPORTED, "channel_metadata"
            note = "Reported by the device's own channel configuration."

        counts[state] += 1
        features[name] = {
            "label": spec["label"],
            "group": spec["group"],
            "state": state,
            "source": source,
            "note": note,
            "essential": bool(spec.get("essential")),
        }

    unmet = [n for n, f in features.items() if f["essential"] and f["state"] == UNSUPPORTED]

    return {
        "features": features,
        "summary": {
            "supported": counts[SUPPORTED],
            "unsupported": counts[UNSUPPORTED],
            "unknown": counts[UNKNOWN],
            "total": len(FEATURES),
        },
        "usable_for_ai": not unmet and features["live_stream"]["state"] == SUPPORTED,
        "blocking_gaps": unmet,
        "quirks": list(report.get("quirks") or []),
        "notes": list(report.get("notes") or []),
        "adapter_id": adapter_id,
        "probed_at": report.get("probed_at") or datetime.now(UTC).isoformat(),
        "probe_performed": bool(report),
    }


def unknown_matrix(adapter_id: str | None = None) -> dict[str, Any]:
    """Matrix for a device that has not been probed at all."""
    return build_matrix(None, adapter_id=adapter_id)
