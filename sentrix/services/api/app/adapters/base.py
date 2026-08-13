"""UDAL — Universal Device Abstraction Layer.

The core platform NEVER contains brand-specific conditional logic. Every
device family is reached through an adapter implementing this interface.

Design rule learned the hard way: a device's *declared* capability is a
marketing claim. Only a *probed* capability is real. Indian-market devices
routinely advertise ONVIF conformance they do not honour, so every adapter
must support probing and graceful degradation.
"""

from __future__ import annotations

import abc
import asyncio
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any


class Capability(StrEnum):
    DISCOVER = "discover"
    AUTHENTICATE = "authenticate"
    ENUMERATE_CHANNELS = "enumerate_channels"
    GET_STREAM_URI = "get_stream_uri"
    SNAPSHOT = "snapshot"
    PTZ_CONTROL = "ptz_control"
    PTZ_PRESET = "ptz_preset"
    GET_DEVICE_INFO = "get_device_info"
    GET_STORAGE_STATUS = "get_storage_status"
    GET_RECORDING_INDEX = "get_recording_index"
    FETCH_RECORDED_SEGMENT = "fetch_recorded_segment"
    SUBSCRIBE_EVENTS = "subscribe_events"
    GET_TIME = "get_time"
    SET_TIME = "set_time"
    REBOOT = "reboot"
    GET_FIRMWARE = "get_firmware"
    LIST_USERS = "list_users"
    SET_CREDENTIALS = "set_credentials"
    GET_IMAGE_SETTINGS = "get_image_settings"
    GET_NETWORK_STATS = "get_network_stats"
    TWO_WAY_AUDIO = "two_way_audio"
    RELAY_OUTPUT = "relay_output"


class Quirk(StrEnum):
    """Named workarounds applied by device fingerprint.

    Every one of these was observed on real hardware. This registry is a
    large part of why a competitor cannot trivially replicate the platform.
    """

    ONVIF_AUTH_DIGEST_ONLY = "onvif_auth_digest_only"
    ONVIF_NO_WSSE = "onvif_no_wsse"
    RTSP_REQUIRES_TCP = "rtsp_requires_tcp"
    RTSP_NO_KEEPALIVE = "rtsp_no_keepalive"
    RTSP_PORT_NONSTANDARD = "rtsp_port_nonstandard"
    PTZ_ABSOLUTE_UNSUPPORTED = "ptz_absolute_unsupported"
    DATETIME_NO_TZ = "datetime_no_tz"
    SUBSCRIPTION_RENEW_BROKEN = "subscription_renew_broken"
    SNAPSHOT_RETURNS_STALE = "snapshot_returns_stale"
    SUBSTREAM_LOW_RES = "substream_low_res"
    CONCURRENT_SESSION_LIMIT = "concurrent_session_limit"
    REBOOT_LOSES_CONFIG = "reboot_loses_config"
    UTF8_UNSUPPORTED = "utf8_unsupported"
    PROFILE_G_PARTIAL = "profile_g_partial"
    H265_ONLY_MAIN = "h265_only_main"
    # The device returned ONVIF media profiles but bound none of them to a
    # video source, so the recorder's inputs cannot be told apart. Channel
    # enumeration falls back to a single channel and is reported as possibly
    # incomplete rather than silently under-counted.
    ONVIF_NO_VIDEO_SOURCE_TOKEN = "onvif_no_video_source_token"


@dataclass(slots=True)
class DeviceCredentials:
    username: str
    password: str

    def redacted(self) -> dict[str, str]:
        return {"username": self.username, "password": "***"}


@dataclass(slots=True)
class DeviceIdentity:
    manufacturer: str | None = None
    model: str | None = None
    firmware: str | None = None
    serial: str | None = None
    mac: str | None = None
    oem_lineage: str | None = None
    confidence: float = 0.0


@dataclass(slots=True)
class StreamProfile:
    uri: str
    codec: str = "H264"
    width: int = 0
    height: int = 0
    fps: int = 0
    bitrate_kbps: int = 0
    is_substream: bool = False
    transport: str = "tcp"

    @property
    def resolution(self) -> str:
        return f"{self.width}x{self.height}" if self.width else "unknown"

    @property
    def meets_ai_minimum(self) -> bool:
        """Below 640x360 the detector loses too much small-object recall."""
        return self.width >= 640 and self.height >= 360


@dataclass(slots=True)
class ChannelInfo:
    index: int
    name: str
    enabled: bool = True
    main_stream: StreamProfile | None = None
    sub_stream: StreamProfile | None = None
    is_ptz: bool = False
    has_audio: bool = False


@dataclass(slots=True)
class StorageStatus:
    disks: list[dict[str, Any]] = field(default_factory=list)
    total_gb: float = 0.0
    used_gb: float = 0.0
    retention_days_actual: float | None = None
    recording_enabled: bool = True

    @property
    def used_pct(self) -> float:
        return (self.used_gb / self.total_gb * 100) if self.total_gb else 0.0


# Why a probe failed. ``supported: False`` alone cannot distinguish "the
# device said no" from "we never got an answer", and the difference decides
# whether the product may show a feature as unsupported or must show unknown.
OUTCOME_OK = "ok"
#: The device was asked and refused. Real negative evidence.
OUTCOME_REFUSED = "refused"
#: This adapter has no implementation for the capability. Says nothing at all
#: about the hardware — a Hikvision NVR may well support playback even though
#: our adapter cannot ask for it yet.
OUTCOME_ADAPTER_GAP = "adapter_gap"
#: Timed out or the transport failed. The device never answered, so the
#: question remains open.
OUTCOME_INCONCLUSIVE = "inconclusive"


@dataclass(slots=True)
class ProbeResult:
    """Outcome of testing one capability against real hardware.

    ``supported`` is kept for compatibility with stored reports, but
    ``outcome`` is what downstream logic must branch on: only
    ``OUTCOME_REFUSED`` is evidence that a device lacks a feature.
    """

    capability: str
    supported: bool
    latency_ms: float | None = None
    note: str | None = None
    outcome: str = ""

    def __post_init__(self) -> None:
        if not self.outcome:
            self.outcome = OUTCOME_OK if self.supported else OUTCOME_REFUSED


#: Transport-level failures. The device never gave an answer, so nothing was
#: learnt about the capability itself.
_INCONCLUSIVE_EXC = (
    "timeout",
    "connect",
    "connection",
    "network",
    "unreachable",
    "reset",
    "eof",
    "ssl",
    "certificate",
    "dns",
    "protocol",
    "closed",
)


def _classify_failure(exc: BaseException) -> str:
    """Decide whether an exception is a refusal or merely a lost answer.

    A camera that returns "unsupported operation" has told us something. A
    socket that timed out has not. Guessing "unsupported" from a dropped
    connection is how a working feature gets sold as missing, so anything
    that smells like transport trouble stays inconclusive.
    """
    name = type(exc).__name__.lower()
    text = f"{name} {exc}".lower()
    if isinstance(exc, TimeoutError | ConnectionError | OSError):
        return OUTCOME_INCONCLUSIVE
    if any(token in text for token in _INCONCLUSIVE_EXC):
        return OUTCOME_INCONCLUSIVE
    # HTTP 5xx is the server failing, not the feature being absent.
    if any(code in text for code in ("500", "502", "503", "504")):
        return OUTCOME_INCONCLUSIVE
    return OUTCOME_REFUSED


@dataclass(slots=True)
class CapabilityReport:
    declared: list[str] = field(default_factory=list)
    effective: list[str] = field(default_factory=list)
    probes: list[ProbeResult] = field(default_factory=list)
    quirks: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    probed_at: datetime = field(default_factory=lambda: datetime.now(UTC))

    def as_dict(self) -> dict[str, Any]:
        return {
            "declared": self.declared,
            "effective": self.effective,
            "probed_at": self.probed_at.isoformat(),
            "quirks": self.quirks,
            "notes": self.notes,
            "probes": [
                {
                    "capability": p.capability,
                    "supported": p.supported,
                    "latency_ms": p.latency_ms,
                    "note": p.note,
                    "outcome": p.outcome,
                }
                for p in self.probes
            ],
        }


@dataclass(slots=True)
class DiscoveredDevice:
    ip: str
    port: int = 80
    mac: str | None = None
    manufacturer_guess: str | None = None
    model_guess: str | None = None
    onvif_url: str | None = None
    open_ports: list[int] = field(default_factory=list)
    confidence: float = 0.0
    raw: dict[str, Any] = field(default_factory=dict)


class DeviceAdapter(abc.ABC):
    """Base class every brand adapter implements.

    Adapters are hot-loadable and independently versioned. Adding a brand
    must never require a core platform change.
    """

    adapter_id: str = "base"
    display_name: str = "Base Adapter"
    version: str = "1.0.0"
    manufacturers: tuple[str, ...] = ()
    requires_sdk: bool = False
    sdk_license_note: str | None = None
    # Capabilities the adapter *claims*. Always verified by probing.
    declared_capabilities: tuple[str, ...] = ()
    default_ports: dict[str, int] = {"http": 80, "rtsp": 554}
    rtsp_patterns: tuple[str, ...] = ()

    def __init__(
        self,
        host: str,
        credentials: DeviceCredentials | None = None,
        *,
        ports: dict[str, int] | None = None,
        quirks: list[str] | None = None,
        timeout: float = 8.0,
    ) -> None:
        self.host = host
        self.credentials = credentials
        self.ports = {**self.default_ports, **(ports or {})}
        self.quirks: set[str] = set(quirks or [])
        self.timeout = timeout

    # ------------------------------------------------------------- required
    @abc.abstractmethod
    async def get_device_info(self) -> DeviceIdentity: ...

    @abc.abstractmethod
    async def enumerate_channels(self) -> list[ChannelInfo]: ...

    @abc.abstractmethod
    async def get_stream_uri(self, channel: int, substream: bool = False) -> StreamProfile: ...

    # -------------------------------------------------- optional (override)
    async def authenticate(self) -> bool:
        try:
            await self.get_device_info()
            return True
        except Exception:
            return False

    async def snapshot(self, channel: int) -> bytes:
        raise NotImplementedError(Capability.SNAPSHOT)

    async def get_storage_status(self) -> StorageStatus:
        raise NotImplementedError(Capability.GET_STORAGE_STATUS)

    async def ptz_control(
        self, channel: int, pan: float = 0, tilt: float = 0, zoom: float = 0
    ) -> bool:
        raise NotImplementedError(Capability.PTZ_CONTROL)

    async def reboot(self) -> bool:
        raise NotImplementedError(Capability.REBOOT)

    async def get_recording_index(
        self, channel: int, start: datetime, end: datetime
    ) -> list[dict[str, Any]]:
        raise NotImplementedError(Capability.GET_RECORDING_INDEX)

    async def subscribe_events(self) -> Any:
        raise NotImplementedError(Capability.SUBSCRIBE_EVENTS)

    async def get_time(self) -> datetime:
        raise NotImplementedError(Capability.GET_TIME)

    async def set_credentials(self, username: str, password: str) -> bool:
        raise NotImplementedError(Capability.SET_CREDENTIALS)

    # ------------------------------------------------------------- probing
    async def probe(self) -> CapabilityReport:
        """Test each declared capability against the real device.

        This is the heart of UDAL. We record what actually worked, with
        latency, and derive quirks from the failure modes observed.
        """
        report = CapabilityReport(declared=list(self.declared_capabilities))

        async def _try(cap: str, coro_factory: Any) -> None:
            start = asyncio.get_event_loop().time()
            try:
                await asyncio.wait_for(coro_factory(), timeout=self.timeout)
                ms = (asyncio.get_event_loop().time() - start) * 1000
                report.effective.append(cap)
                report.probes.append(ProbeResult(cap, True, round(ms, 1)))
            except NotImplementedError as exc:
                # Two very different things arrive here. The adapter may have
                # no implementation at all (base class raise), or it may have
                # asked the device and learnt the feature is absent — the
                # ONVIF adapter raises this when a camera reports no PTZ
                # configuration. Only the latter is evidence about hardware.
                detail = str(exc).strip()
                device_answered = bool(detail) and detail != str(cap)
                report.probes.append(
                    ProbeResult(
                        cap,
                        False,
                        note=detail if device_answered else "not implemented by adapter",
                        outcome=OUTCOME_REFUSED if device_answered else OUTCOME_ADAPTER_GAP,
                    )
                )
                if not device_answered:
                    report.notes.append(f"{cap}: not implemented by this adapter (not tested)")
            except TimeoutError:
                # No answer is not a "no".
                report.probes.append(
                    ProbeResult(cap, False, note="timed out", outcome=OUTCOME_INCONCLUSIVE)
                )
                report.notes.append(f"{cap}: timed out after {self.timeout}s")
            except Exception as exc:
                msg = str(exc)[:200]
                report.probes.append(
                    ProbeResult(cap, False, note=msg, outcome=_classify_failure(exc))
                )
                report.notes.append(f"{cap}: {msg}")

        await _try(Capability.GET_DEVICE_INFO, lambda: self.get_device_info())
        await _try(Capability.ENUMERATE_CHANNELS, lambda: self.enumerate_channels())
        await _try(Capability.GET_STREAM_URI, lambda: self.get_stream_uri(0))
        if Capability.SNAPSHOT in self.declared_capabilities:
            await _try(Capability.SNAPSHOT, lambda: self.snapshot(0))
        if Capability.GET_STORAGE_STATUS in self.declared_capabilities:
            await _try(Capability.GET_STORAGE_STATUS, lambda: self.get_storage_status())
        if Capability.PTZ_CONTROL in self.declared_capabilities:
            await _try(Capability.PTZ_CONTROL, lambda: self.ptz_control(0, 0, 0, 0))
        if Capability.GET_TIME in self.declared_capabilities:
            await _try(Capability.GET_TIME, lambda: self.get_time())
        if Capability.GET_RECORDING_INDEX in self.declared_capabilities:
            now = datetime.now(UTC)
            await _try(
                Capability.GET_RECORDING_INDEX,
                lambda: self.get_recording_index(0, now, now),
            )

        report.quirks = sorted(self.quirks)
        # Devices that claim far more than they deliver get flagged so the
        # UI can explain reduced functionality instead of appearing broken.
        if report.declared and len(report.effective) < len(report.declared) * 0.6:
            report.notes.append(
                "Device claims significantly more capability than it delivers; "
                "operating in degraded mode with verified capabilities only."
            )
        return report

    # -------------------------------------------------------------- helpers
    def build_rtsp_url(self, pattern: str, channel: int, substream: bool = False) -> str:
        creds = ""
        if self.credentials:
            from urllib.parse import quote

            creds = (
                f"{quote(self.credentials.username, safe='')}:"
                f"{quote(self.credentials.password, safe='')}@"
            )
        return pattern.format(
            creds=creds,
            host=self.host,
            port=self.ports.get("rtsp", 554),
            channel=channel + 1,
            channel0=channel,
            stream=1 if substream else 0,
            substream=1 if substream else 0,
        )

    async def tcp_check(self, port: int, timeout: float = 2.0) -> bool:
        try:
            _, writer = await asyncio.wait_for(
                asyncio.open_connection(self.host, port), timeout=timeout
            )
            writer.close()
            await writer.wait_closed()
            return True
        except Exception:
            return False

    @staticmethod
    def normalise_mac(value: str | None) -> str | None:
        if not value:
            return None
        clean = re.sub(r"[^0-9a-fA-F]", "", value)
        if len(clean) != 12:
            return None
        return ":".join(clean[i : i + 2] for i in (0, 2, 4, 6, 8, 10)).lower()

    def __repr__(self) -> str:
        return f"<{self.__class__.__name__} host={self.host} v{self.version}>"


# ----------------------------------------------------------------- registry
class AdapterRegistry:
    """Hot-loadable adapter registry with brand and OEM-lineage resolution."""

    def __init__(self) -> None:
        self._adapters: dict[str, type[DeviceAdapter]] = {}
        self._by_manufacturer: dict[str, str] = {}

    def register(self, adapter_cls: type[DeviceAdapter]) -> type[DeviceAdapter]:
        self._adapters[adapter_cls.adapter_id] = adapter_cls
        for mfr in adapter_cls.manufacturers:
            self._by_manufacturer[mfr.lower()] = adapter_cls.adapter_id
        return adapter_cls

    def get(self, adapter_id: str) -> type[DeviceAdapter] | None:
        return self._adapters.get(adapter_id)

    def resolve(self, manufacturer: str | None) -> type[DeviceAdapter]:
        """Map a manufacturer string to an adapter, defaulting to ONVIF.

        The generic ONVIF adapter is always a valid fallback — that is the
        contractual guarantee that no feature depends on a vendor SDK.
        """
        if manufacturer:
            aid = self._by_manufacturer.get(manufacturer.lower().strip())
            if aid and (cls := self._adapters.get(aid)):
                return cls
        return self._adapters["onvif_generic"]

    def all(self) -> dict[str, type[DeviceAdapter]]:
        return dict(self._adapters)

    def manifest(self) -> list[dict[str, Any]]:
        return [
            {
                "adapter_id": c.adapter_id,
                "display_name": c.display_name,
                "version": c.version,
                "manufacturers": list(c.manufacturers),
                "requires_sdk": c.requires_sdk,
                "sdk_license_note": c.sdk_license_note,
                "capabilities": list(c.declared_capabilities),
                "default_ports": c.default_ports,
            }
            for c in sorted(self._adapters.values(), key=lambda x: x.adapter_id)
        ]


registry = AdapterRegistry()
