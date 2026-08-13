"""Device, channel, discovery and edge-node schemas."""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Any

from pydantic import Field, field_validator, model_validator

from app.schemas.common import SentrixModel


class StreamProfileOut(SentrixModel):
    uri: str | None = Field(
        default=None, description="Redacted unless caller holds device:credentials"
    )
    codec: str = "H264"
    width: int = 0
    height: int = 0
    fps: int = 0
    bitrate_kbps: int = 0
    is_substream: bool = False
    resolution: str | None = None
    meets_ai_minimum: bool = True


class CapabilitiesOut(SentrixModel):
    declared: list[str] = Field(default_factory=list, description="What the device claims.")
    effective: list[str] = Field(
        default_factory=list,
        description="What actually worked when probed. This is the authoritative set.",
    )
    probed_at: datetime | None = None
    quirks: list[str] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)
    probes: list[dict[str, Any]] = Field(default_factory=list)


class DeviceIdentityOut(SentrixModel):
    manufacturer: str | None = None
    model: str | None = None
    oem_lineage: str | None = Field(
        default=None, description="True hardware manufacturer where the unit is rebadged."
    )
    firmware: str | None = None
    serial: str | None = None
    mac: str | None = None


class AdapterInfo(SentrixModel):
    id: str
    version: str
    transport: str | None = None
    quirks: list[str] = Field(default_factory=list)


class ERCompliance(SentrixModel):
    """MeitY Essential Requirements posture. Advisory only.

    The April 2026 mandate governs the *sale* of cameras, not the continued
    operation of units already installed. We surface this to support
    procurement planning, never as an alarm.
    """

    status: str = "unknown"
    note: str | None = None
    checked_at: date | None = None


class DeviceCredentialsIn(SentrixModel):
    username: str = Field(min_length=1, max_length=128)
    password: str = Field(min_length=1, max_length=256)


class DeviceCreate(SentrixModel):
    site_id: uuid.UUID
    display_name: str = Field(min_length=1, max_length=255)
    kind: str = "ip_camera"
    ip_address: str
    ports: dict[str, int] = Field(default_factory=lambda: {"http": 80, "rtsp": 554})
    credentials: DeviceCredentialsIn | None = None
    manufacturer: str | None = None
    model: str | None = None
    adapter_id: str | None = Field(
        default=None, description="Auto-resolved from fingerprinting when omitted."
    )
    edge_node_id: uuid.UUID | None = None
    location_note: str | None = None
    auto_probe: bool = Field(default=True, description="Probe capabilities on creation.")
    ownership_affirmed: bool = Field(
        default=False,
        description="Caller affirms authority over this device. Recorded in the audit log.",
    )

    @model_validator(mode="after")
    def _require_affirmation(self) -> DeviceCreate:
        if self.credentials and not self.ownership_affirmed:
            raise ValueError(
                "You must affirm authority over this device before supplying credentials."
            )
        return self


class DeviceUpdate(SentrixModel):
    display_name: str | None = None
    location_note: str | None = None
    mount_height_m: float | None = Field(default=None, ge=0, le=50)
    warranty_expires: date | None = None
    edge_node_id: uuid.UUID | None = None


class StorageDisk(SentrixModel):
    id: str | None = None
    name: str | None = None
    capacity_gb: float = 0
    used_gb: float | None = None
    free_gb: float | None = None
    health: str = "unknown"
    predicted_failure_days: float | None = None
    smart_available: bool = False


class StorageStatusOut(SentrixModel):
    disks: list[StorageDisk] = Field(default_factory=list)
    total_gb: float = 0
    used_gb: float = 0
    used_pct: float = 0
    retention_days_actual: float | None = None
    retention_days_target: int | None = None
    recording_enabled: bool = True


class DeviceOut(SentrixModel):
    id: uuid.UUID
    org_id: uuid.UUID
    site_id: uuid.UUID
    edge_node_id: uuid.UUID | None = None
    display_name: str
    kind: str
    identity: DeviceIdentityOut
    ip_address: str | None = None
    ports: dict[str, int] = Field(default_factory=dict)
    adapter: AdapterInfo | None = None
    capabilities: CapabilitiesOut | None = None
    state: str
    last_seen_at: datetime | None = None
    channel_count: int = 0
    cred_is_weak: bool = False
    compliance: ERCompliance | None = None
    storage: StorageStatusOut | None = None
    installed_at: date | None = None
    warranty_expires: date | None = None
    location_note: str | None = None
    created_at: datetime


class ChannelUpdate(SentrixModel):
    display_name: str | None = None
    zone_label: str | None = None
    building: str | None = None
    floor: str | None = None
    floorplan_x: float | None = Field(default=None, ge=0, le=1)
    floorplan_y: float | None = Field(default=None, ge=0, le=1)
    bearing_deg: int | None = Field(default=None, ge=0, le=359)
    fov_deg: int | None = Field(default=None, ge=1, le=360)
    analysis_fps: int | None = Field(default=None, ge=1, le=30)
    privacy_masks: list[dict[str, Any]] | None = None
    is_restricted: bool | None = None


class ChannelOut(SentrixModel):
    id: uuid.UUID
    org_id: uuid.UUID
    site_id: uuid.UUID
    device_id: uuid.UUID
    channel_index: int
    display_name: str
    zone_label: str | None = None
    building: str | None = None
    floor: str | None = None
    main_stream: StreamProfileOut | None = None
    sub_stream: StreamProfileOut | None = None
    is_ptz: bool = False
    has_audio: bool = False
    ai_enabled: bool = False
    analysis_fps: int = 4
    calibration_until: datetime | None = Field(
        default=None,
        description="AI arms only after the 48h learning window. Prevents day-one alert floods.",
    )
    privacy_masks: list[dict[str, Any]] = Field(default_factory=list)
    is_restricted: bool = False
    health_score: int | None = None
    last_frame_at: datetime | None = None
    skill_count: int = 0
    floorplan_x: float | None = None
    floorplan_y: float | None = None
    bearing_deg: int | None = None
    fov_deg: int | None = None


# --------------------------------------------------------------- discovery
class DiscoveryRequest(SentrixModel):
    subnets: list[str] | None = Field(
        default=None, description="CIDR blocks. Defaults to the edge node's local subnets."
    )
    use_ws_discovery: bool = True
    port_scan: bool = True
    ownership_affirmed: bool = Field(
        description="Required. You must be authorised to scan this network."
    )
    credentials: list[DeviceCredentialsIn] | None = Field(
        default=None,
        max_length=5,
        description="Optional credential set to trial. Rate-limited and lockout-aware.",
    )

    @field_validator("ownership_affirmed")
    @classmethod
    def _must_affirm(cls, v: bool) -> bool:
        if not v:
            raise ValueError(
                "Network discovery requires an explicit affirmation that you are "
                "authorised to scan the target network."
            )
        return v


class DiscoveredDeviceOut(SentrixModel):
    ip: str
    port: int = 80
    mac: str | None = None
    manufacturer_guess: str | None = None
    model_guess: str | None = None
    onvif_url: str | None = None
    open_ports: list[int] = Field(default_factory=list)
    confidence: float = 0
    suggested_adapter: str | None = None
    already_managed: bool = False
    evidence: dict[str, Any] = Field(default_factory=dict)


class DiscoveryJobOut(SentrixModel):
    job_id: uuid.UUID
    site_id: uuid.UUID
    status: str
    started_at: datetime
    finished_at: datetime | None = None
    scanned_hosts: int = 0
    found: list[DiscoveredDeviceOut] = Field(default_factory=list)
    error: str | None = None


class AutoConfigureRequest(SentrixModel):
    site_id: uuid.UUID
    ip_address: str
    credentials: DeviceCredentialsIn
    ports: dict[str, int] | None = None
    display_name: str | None = None
    ownership_affirmed: bool

    @field_validator("ownership_affirmed")
    @classmethod
    def _must_affirm(cls, v: bool) -> bool:
        if not v:
            raise ValueError("You must affirm authority over this device.")
        return v


class AutoConfigureResult(SentrixModel):
    device_id: uuid.UUID | None = None
    ip: str
    manufacturer: str
    adapter_id: str
    adapter_version: str
    identity: DeviceIdentityOut | None = None
    channels_found: int = 0
    channels: list[dict[str, Any]] = Field(default_factory=list)
    capabilities: CapabilitiesOut | None = None
    quirks: list[str] = Field(default_factory=list)
    evidence: dict[str, Any] = Field(default_factory=dict)
    errors: list[str] = Field(default_factory=list)
    elapsed_ms: int = 0


# -------------------------------------------------------------- edge nodes
class EdgeNodeCreate(SentrixModel):
    site_id: uuid.UUID
    name: str = Field(min_length=1, max_length=128)
    sku: str = Field(default="E2", pattern=r"^E[0-4]$")


class EdgeNodeOut(SentrixModel):
    id: uuid.UUID
    org_id: uuid.UUID
    site_id: uuid.UUID
    name: str
    sku: str
    hardware: dict[str, Any] = Field(default_factory=dict)
    agent_version: str | None = None
    model_bundle_version: str | None = None
    ai_channel_capacity: int = 0
    ai_channels_used: int = 0
    is_online: bool = False
    last_heartbeat_at: datetime | None = None
    queue_depth: int = 0
    cpu_pct: float | None = None
    mem_pct: float | None = None
    disk_pct: float | None = None
    temperature_c: float | None = None
    created_at: datetime


class EdgeEnrollment(SentrixModel):
    node_id: uuid.UUID
    enrollment_token: str
    bootstrap_url: str
    qr_payload: str = Field(description="Encode as QR for 3-tap installer provisioning.")


class CapabilityFeatureOut(SentrixModel):
    """One row of the capability matrix."""

    label: str
    group: str
    state: str = Field(description="supported | unsupported | unknown. Never inferred from a port.")
    source: str = Field(description="What produced the verdict: probe, platform, channel_metadata…")
    note: str | None = None
    essential: bool = False


class CapabilityMatrixOut(SentrixModel):
    features: dict[str, CapabilityFeatureOut]
    summary: dict[str, int]
    usable_for_ai: bool
    blocking_gaps: list[str] = Field(default_factory=list)
    quirks: list[str] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)
    adapter_id: str | None = None
    probed_at: str | None = None
    probe_performed: bool = Field(
        default=False,
        description="False means nothing was tested. Every feature reads 'unknown', "
        "which is not the same as unsupported.",
    )


class BrandIdentityOut(SentrixModel):
    """Brand as bought, brand as detected, and the OEM behind a rebadge."""

    brand_purchased: str | None = None
    brand_detected: str | None = None
    oem_lineage: str | None = None
    manufacturer: str | None = Field(default=None, description="What the customer is shown.")
    model: str | None = None
    adapter_id: str | None = None
    identification_confidence: float | None = None
    identification_evidence: dict[str, Any] = Field(default_factory=dict)
    brand_conflict: bool = False
    notes: list[str] = Field(default_factory=list)


class VerifyCredentialsRequest(SentrixModel):
    """Test credentials against a discovered device before onboarding it."""

    site_id: uuid.UUID
    ip_address: str
    credentials: DeviceCredentialsIn
    ports: dict[str, int] | None = None
    node_id: uuid.UUID | None = Field(
        default=None, description="Defaults to the site's edge node."
    )


class VerifyCredentialsResult(SentrixModel):
    verified: bool
    ip_address: str
    identity: BrandIdentityOut | None = None
    capabilities: CapabilityMatrixOut | None = None
    channels_found: int = 0
    channels: list[dict[str, Any]] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)
    message: str


class OnboardDeviceRequest(SentrixModel):
    """Create a device from a completed, credential-verified probe."""

    site_id: uuid.UUID
    ip_address: str
    credentials: DeviceCredentialsIn
    display_name: str | None = None
    purchased_brand: str | None = Field(
        default=None,
        description="The brand the customer bought. Never overwritten by detection.",
    )
    ports: dict[str, int] | None = None
    node_id: uuid.UUID | None = None
    channel_indexes: list[int] | None = Field(
        default=None, description="Subset of channels to enable. All when omitted."
    )
    enable_ai: bool = False
    ownership_affirmed: bool

    @field_validator("ownership_affirmed")
    @classmethod
    def _must_affirm(cls, v: bool) -> bool:
        if not v:
            raise ValueError(
                "Confirm you are authorised to connect this device before onboarding it."
            )
        return v


class OnboardDeviceResult(SentrixModel):
    device_id: uuid.UUID
    display_name: str
    state: str
    identity: BrandIdentityOut
    capabilities: CapabilityMatrixOut
    channels: list[ChannelOut] = Field(default_factory=list)
    channels_created: int = 0
    billing_synced: bool = False
    credential_weak: bool = False
    warnings: list[str] = Field(default_factory=list)


class HealthMetricOut(SentrixModel):
    """One health reading, or an honest statement that there is none."""

    label: str
    state: str = Field(
        description="ok | warn | bad | unknown. 'unknown' means never measured — "
        "it is not a failure and must not be rendered as one."
    )
    value: Any = None
    unit: str | None = None
    detail: str | None = None


class DeviceHealthOut(SentrixModel):
    """Device health assembled from stored observations only.

    Nothing here is synthesised. ``online`` is deliberately nullable: when the
    owning edge node is not checked in, the platform genuinely does not know
    whether the camera is up, and says so rather than guessing.
    """

    device_id: uuid.UUID
    display_name: str
    state: str
    online: bool | None = Field(
        default=None, description="null means unknown — not offline."
    )
    last_seen_at: datetime | None = None
    last_seen_human: str | None = None
    checked_at: datetime
    source: str = Field(description="What the verdict was derived from.")
    metrics: dict[str, HealthMetricOut] = Field(default_factory=dict)
    channels_total: int = 0
    channels_with_stream: int = 0
    notes: list[str] = Field(default_factory=list)


class ConnectivityTestResult(SentrixModel):
    device_id: uuid.UUID
    reachable: bool
    checked_at: datetime
    channels_tested: int = 0
    channels_ok: int = 0
    details: list[dict[str, Any]] = Field(default_factory=list)
    message: str


class EdgeCommandResult(SentrixModel):
    """An edge node reporting the outcome of a queued command.

    Posted back over the node-token-authenticated result endpoint. The agent
    never returns credentials here — only what it observed.
    """

    command_id: uuid.UUID
    ok: bool
    result: dict[str, Any] = Field(default_factory=dict)
    error: str | None = Field(default=None, max_length=1000)
    duration_ms: int | None = None


class EdgeCommandOut(SentrixModel):
    id: uuid.UUID
    node_id: uuid.UUID
    kind: str
    status: str
    job_id: uuid.UUID | None = None
    attempts: int = 0
    created_at: datetime
    dispatched_at: datetime | None = None
    completed_at: datetime | None = None
    error: str | None = None
    # What the node was asked to do (which IP, which ports). An operator
    # diagnosing "the scan did nothing" needs this. It is always passed
    # through DeviceProvisioningService.redact() first, so no credential
    # material — plaintext or ciphertext — reaches this field.
    payload: dict[str, Any] = Field(default_factory=dict)


class EdgeDiscoveryRequest(SentrixModel):
    """Ask an edge node to scan the camera network it sits on.

    The cloud cannot reach RFC1918 address space at a customer site, so this
    is the only discovery path that works in production. ``node_id`` is
    optional: with one node at the site the choice is unambiguous.
    """

    node_id: uuid.UUID | None = None
    subnets: list[str] | None = Field(
        default=None,
        max_length=4,
        description="CIDR blocks. Defaults to the node's own local subnets.",
    )
    targets: list[str] | None = Field(
        default=None,
        max_length=256,
        description="Explicit IPs or hostnames, for sites where scanning is not permitted.",
    )
    use_ws_discovery: bool = True
    port_scan: bool = True
    probe_capabilities: bool = Field(
        default=True,
        description="Run real UDAL capability probes rather than inferring from open ports.",
    )
    ownership_affirmed: bool = Field(
        description="Required. You must be authorised to scan this network."
    )

    @field_validator("ownership_affirmed")
    @classmethod
    def _must_affirm(cls, v: bool) -> bool:
        if not v:
            raise ValueError(
                "Network discovery requires an explicit affirmation that you are "
                "authorised to scan the target network."
            )
        return v

    @model_validator(mode="after")
    def _needs_a_target(self) -> EdgeDiscoveryRequest:
        if not self.use_ws_discovery and not self.subnets and not self.targets:
            raise ValueError(
                "Provide subnets or targets, or enable WS-Discovery — otherwise "
                "there is nothing to scan."
            )
        return self


class EdgeHeartbeat(SentrixModel):
    agent_version: str
    model_bundle_version: str | None = None
    cpu_pct: float | None = None
    mem_pct: float | None = None
    disk_pct: float | None = None
    temperature_c: float | None = None
    queue_depth: int = 0
    ai_channels_active: int = 0
    uptime_s: int | None = None


# ------------------------------------------------------------- diagnostics
class DiagnosticCheck(SentrixModel):
    name: str
    passed: bool
    detail: str
    latency_ms: float | None = None


class ProbableCause(SentrixModel):
    cause: str
    confidence: str = Field(pattern="^(low|medium|high)$")
    evidence: str


class DiagnosticOut(SentrixModel):
    """Grounded fault explanation — never generic advice."""

    device_id: uuid.UUID
    device_name: str
    symptom: str
    since: datetime | None = None
    duration_human: str | None = None
    checks: list[DiagnosticCheck] = Field(default_factory=list)
    probable_causes: list[ProbableCause] = Field(default_factory=list)
    recommended_actions: list[str] = Field(default_factory=list)
    correlated_devices: list[str] = Field(
        default_factory=list,
        description="Other devices failing simultaneously — usually the real clue.",
    )


class TelemetryPoint(SentrixModel):
    ts: datetime
    reachable: bool | None = None
    rtt_ms: float | None = None
    packet_loss_pct: float | None = None
    stream_fps: float | None = None
    stream_bitrate_kbps: float | None = None
    blur_score: float | None = None
    disk_used_pct: float | None = None
    temperature_c: float | None = None
    ir_active: bool | None = None
    recording_ok: bool | None = None


class TelemetryBatch(SentrixModel):
    device_id: uuid.UUID
    channel_id: uuid.UUID | None = None
    points: list[TelemetryPoint] = Field(max_length=1000)


class MaintenancePredictionOut(SentrixModel):
    id: uuid.UUID
    device_id: uuid.UUID
    device_name: str | None = None
    channel_id: uuid.UUID | None = None
    prediction_type: str
    predicted_at: datetime
    eta_days: float | None = None
    confidence: float
    evidence: dict[str, Any] = Field(default_factory=dict)
    recommended_action: str
    est_cost_rupees: float | None = None
    state: str = "open"


class CompatibilityEntry(SentrixModel):
    manufacturer: str
    model: str
    oem_lineage: str | None = None
    kind: str
    adapter_id: str
    verified_caps: list[str] = Field(default_factory=list)
    known_quirks: list[str] = Field(default_factory=list)
    er_status: str = "unknown"
    last_tested_at: date | None = None
    notes: str | None = None
