"""UDAL adapter package. Importing registers every adapter."""

from app.adapters import brands, onvif  # noqa: F401  side-effect registration
from app.adapters.base import (
    AdapterRegistry,
    Capability,
    CapabilityReport,
    ChannelInfo,
    DeviceAdapter,
    DeviceCredentials,
    DeviceIdentity,
    DiscoveredDevice,
    ProbeResult,
    Quirk,
    StorageStatus,
    StreamProfile,
    registry,
)
from app.adapters.discovery import (
    auto_configure,
    fingerprint_http,
    fingerprint_mac,
    identify_device,
    scan_host,
    scan_subnet,
    ws_discover,
)
from app.adapters.onvif import detect_oem_lineage

__all__ = [
    "AdapterRegistry",
    "Capability",
    "CapabilityReport",
    "ChannelInfo",
    "DeviceAdapter",
    "DeviceCredentials",
    "DeviceIdentity",
    "DiscoveredDevice",
    "ProbeResult",
    "Quirk",
    "StorageStatus",
    "StreamProfile",
    "auto_configure",
    "detect_oem_lineage",
    "fingerprint_http",
    "fingerprint_mac",
    "identify_device",
    "registry",
    "scan_host",
    "scan_subnet",
    "ws_discover",
]
