"""Devices, channels, edge nodes and the brand compatibility matrix."""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Any

from sqlalchemy import (
    Boolean,
    Date,
    Float,
    ForeignKey,
    Index,
    Integer,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import (
    GUID,
    Base,
    JSONBType,
    SoftDeleteMixin,
    TimestampMixin,
    UTCDateTime,
    UUIDMixin,
)
from app.models.enums import DeviceKind, DeviceState, EdgeCommandStatus, ERStatus


class DeviceModel(Base, UUIDMixin, TimestampMixin):
    """Shared compatibility matrix — brand × model → verified capabilities.

    Not tenant-scoped: this is reference data built from the device lab and
    from real-world onboarding. It is the compounding moat.
    """

    __tablename__ = "device_models"

    manufacturer: Mapped[str] = mapped_column(String(64), nullable=False)
    model: Mapped[str] = mapped_column(String(128), nullable=False)
    oem_lineage: Mapped[str | None] = mapped_column(String(64))
    kind: Mapped[str] = mapped_column(String(20), nullable=False)
    adapter_id: Mapped[str] = mapped_column(String(64), nullable=False)

    verified_caps: Mapped[list[str]] = mapped_column(JSONBType, default=list)
    known_quirks: Mapped[list[str]] = mapped_column(JSONBType, default=list)
    rtsp_patterns: Mapped[list[str]] = mapped_column(JSONBType, default=list)
    default_ports: Mapped[dict[str, Any]] = mapped_column(JSONBType, default=dict)

    er_status: Mapped[str] = mapped_column(String(20), default=ERStatus.UNKNOWN, nullable=False)
    er_checked_at: Mapped[date | None] = mapped_column(Date)
    last_tested_at: Mapped[date | None] = mapped_column(Date)
    notes: Mapped[str | None] = mapped_column(Text)

    __table_args__ = (
        UniqueConstraint("manufacturer", "model", name="uq_device_model"),
        Index("ix_device_models_mfr", "manufacturer"),
        Index("ix_device_models_adapter", "adapter_id"),
    )


class EdgeNode(Base, UUIDMixin, TimestampMixin):
    """On-premise compute running the inference cascade."""

    __tablename__ = "edge_nodes"

    org_id: Mapped[uuid.UUID] = mapped_column(
        GUID(), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )
    site_id: Mapped[uuid.UUID] = mapped_column(
        GUID(), ForeignKey("sites.id", ondelete="CASCADE"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    sku: Mapped[str] = mapped_column(String(8), default="E2", nullable=False)
    hardware: Mapped[dict[str, Any]] = mapped_column(JSONBType, default=dict)

    agent_version: Mapped[str | None] = mapped_column(String(32))
    model_bundle_version: Mapped[str | None] = mapped_column(String(32))
    cert_fingerprint: Mapped[str | None] = mapped_column(String(128), unique=True)
    enrollment_token: Mapped[str | None] = mapped_column(String(128))

    ai_channel_capacity: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    ai_channels_used: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

    last_heartbeat_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    is_online: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    queue_depth: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    cpu_pct: Mapped[float | None] = mapped_column(Float)
    mem_pct: Mapped[float | None] = mapped_column(Float)
    disk_pct: Mapped[float | None] = mapped_column(Float)
    temperature_c: Mapped[float | None] = mapped_column(Float)

    provisioned_at: Mapped[datetime | None] = mapped_column(UTCDateTime())

    devices: Mapped[list[Device]] = relationship(back_populates="edge_node")

    __table_args__ = (
        Index("ix_edge_nodes_org", "org_id"),
        Index("ix_edge_nodes_site", "site_id"),
        Index("ix_edge_nodes_online", "is_online", "last_heartbeat_at"),
    )


class Device(Base, UUIDMixin, TimestampMixin, SoftDeleteMixin):
    """A physical NVR / DVR / IP camera reached through a UDAL adapter."""

    __tablename__ = "devices"

    org_id: Mapped[uuid.UUID] = mapped_column(
        GUID(), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )
    site_id: Mapped[uuid.UUID] = mapped_column(
        GUID(), ForeignKey("sites.id", ondelete="CASCADE"), nullable=False
    )
    edge_node_id: Mapped[uuid.UUID | None] = mapped_column(
        GUID(), ForeignKey("edge_nodes.id", ondelete="SET NULL")
    )
    device_model_id: Mapped[uuid.UUID | None] = mapped_column(
        GUID(), ForeignKey("device_models.id", ondelete="SET NULL")
    )

    display_name: Mapped[str] = mapped_column(String(255), nullable=False)
    kind: Mapped[str] = mapped_column(String(20), default=DeviceKind.IP_CAMERA, nullable=False)

    # identity (from fingerprinting)
    manufacturer: Mapped[str | None] = mapped_column(String(64))
    model: Mapped[str | None] = mapped_column(String(128))
    oem_lineage: Mapped[str | None] = mapped_column(String(64))
    firmware: Mapped[str | None] = mapped_column(String(64))
    serial_number: Mapped[str | None] = mapped_column(String(128))
    mac_address: Mapped[str | None] = mapped_column(String(17))

    # network
    ip_address: Mapped[str | None] = mapped_column(String(45))
    hostname: Mapped[str | None] = mapped_column(String(255))
    ports: Mapped[dict[str, Any]] = mapped_column(JSONBType, default=dict)

    # adapter binding
    adapter_id: Mapped[str | None] = mapped_column(String(64))
    adapter_version: Mapped[str | None] = mapped_column(String(32))
    transport: Mapped[str | None] = mapped_column(String(20))
    quirks: Mapped[list[str]] = mapped_column(JSONBType, default=list)

    # capability: declared vs actually verified by probing
    caps_declared: Mapped[list[str]] = mapped_column(JSONBType, default=list)
    caps_effective: Mapped[list[str]] = mapped_column(JSONBType, default=list)
    caps_probed_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    caps_notes: Mapped[list[str]] = mapped_column(JSONBType, default=list)
    # Tri-state matrix: feature -> supported | unsupported | unknown, with the
    # evidence behind each verdict. Distinct from caps_effective, which is a
    # flat list and cannot express "we never managed to test this".
    caps_matrix: Mapped[dict[str, Any]] = mapped_column(JSONBType, default=dict)

    # --- brand and OEM identity -------------------------------------------
    # Three separate fields on purpose. A customer who bought a "Prama" camera
    # must keep seeing Prama on their invoice and dashboard even though the
    # unit is a Hikvision OEM and is driven by the Hikvision adapter. Merging
    # these into one column is how platforms end up telling a customer they
    # bought something they did not.
    brand_purchased: Mapped[str | None] = mapped_column(String(64))
    brand_detected: Mapped[str | None] = mapped_column(String(64))
    identification_confidence: Mapped[float | None] = mapped_column(Float)
    identification_evidence: Mapped[dict[str, Any]] = mapped_column(JSONBType, default=dict)

    # credentials — AES-256-GCM envelope, per-tenant derived key
    cred_ciphertext: Mapped[str | None] = mapped_column(Text)
    cred_username: Mapped[str | None] = mapped_column(String(128))
    cred_rotated_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    cred_is_weak: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)

    state: Mapped[str] = mapped_column(String(20), default=DeviceState.DISCOVERED, nullable=False)
    state_changed_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    last_seen_at: Mapped[datetime | None] = mapped_column(UTCDateTime())

    # asset management
    installed_by: Mapped[uuid.UUID | None] = mapped_column(GUID(), ForeignKey("users.id"))
    installed_at: Mapped[date | None] = mapped_column(Date)
    warranty_expires: Mapped[date | None] = mapped_column(Date)
    location_note: Mapped[str | None] = mapped_column(Text)
    mount_height_m: Mapped[float | None] = mapped_column(Float)

    er_status: Mapped[str] = mapped_column(String(20), default=ERStatus.UNKNOWN, nullable=False)

    site: Mapped[Site] = relationship(back_populates="devices")  # noqa: F821
    edge_node: Mapped[EdgeNode | None] = relationship(back_populates="devices")
    channels: Mapped[list[Channel]] = relationship(
        back_populates="device", cascade="all, delete-orphan"
    )

    __table_args__ = (
        Index("ix_devices_org_site", "org_id", "site_id"),
        Index("ix_devices_state", "state"),
        Index("ix_devices_edge", "edge_node_id"),
        Index("ix_devices_weak_cred", "org_id", "cred_is_weak"),
        UniqueConstraint("site_id", "mac_address", name="uq_device_site_mac"),
    )

    @property
    def channel_count(self) -> int:
        return len([c for c in self.channels if not c.is_deleted])


class Channel(Base, UUIDMixin, TimestampMixin, SoftDeleteMixin):
    """A single video stream. A 16-ch NVR is one Device with 16 Channels."""

    __tablename__ = "channels"

    org_id: Mapped[uuid.UUID] = mapped_column(
        GUID(), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )
    site_id: Mapped[uuid.UUID] = mapped_column(
        GUID(), ForeignKey("sites.id", ondelete="CASCADE"), nullable=False
    )
    device_id: Mapped[uuid.UUID] = mapped_column(
        GUID(), ForeignKey("devices.id", ondelete="CASCADE"), nullable=False
    )
    channel_index: Mapped[int] = mapped_column(Integer, nullable=False)

    display_name: Mapped[str] = mapped_column(String(255), nullable=False)
    zone_label: Mapped[str | None] = mapped_column(String(128))
    building: Mapped[str | None] = mapped_column(String(128))
    floor: Mapped[str | None] = mapped_column(String(64))

    main_stream: Mapped[dict[str, Any] | None] = mapped_column(JSONBType)
    sub_stream: Mapped[dict[str, Any] | None] = mapped_column(JSONBType)

    floorplan_x: Mapped[float | None] = mapped_column(Float)
    floorplan_y: Mapped[float | None] = mapped_column(Float)
    bearing_deg: Mapped[int | None] = mapped_column(SmallInteger)
    fov_deg: Mapped[int | None] = mapped_column(SmallInteger)

    is_ptz: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    has_audio: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)

    # AI binding — this flag is the primary billing meter
    ai_enabled: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    ai_enabled_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    analysis_fps: Mapped[int] = mapped_column(SmallInteger, default=4, nullable=False)
    calibration: Mapped[dict[str, Any] | None] = mapped_column(JSONBType)
    calibration_until: Mapped[datetime | None] = mapped_column(UTCDateTime())

    # privacy — masks are enforced at ingest on the edge, before storage
    privacy_masks: Mapped[list[dict[str, Any]]] = mapped_column(JSONBType, default=list)
    is_restricted: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    restricted_approvers: Mapped[list[str]] = mapped_column(JSONBType, default=list)

    health_score: Mapped[int | None] = mapped_column(SmallInteger)
    last_frame_at: Mapped[datetime | None] = mapped_column(UTCDateTime())

    device: Mapped[Device] = relationship(back_populates="channels")
    skills: Mapped[list[ChannelSkill]] = relationship(  # noqa: F821
        back_populates="channel", cascade="all, delete-orphan"
    )

    __table_args__ = (
        UniqueConstraint("device_id", "channel_index", name="uq_channel_device_index"),
        Index("ix_channels_org_site", "org_id", "site_id"),
        Index("ix_channels_ai", "org_id", "ai_enabled"),
        Index("ix_channels_device", "device_id"),
    )


class DeviceTelemetry(Base, UUIDMixin):
    """Health time-series. On Postgres this becomes a TimescaleDB hypertable."""

    __tablename__ = "device_telemetry"

    ts: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    org_id: Mapped[uuid.UUID] = mapped_column(GUID(), nullable=False)
    site_id: Mapped[uuid.UUID] = mapped_column(GUID(), nullable=False)
    device_id: Mapped[uuid.UUID] = mapped_column(GUID(), nullable=False)
    channel_id: Mapped[uuid.UUID | None] = mapped_column(GUID())

    reachable: Mapped[bool | None] = mapped_column(Boolean)
    rtt_ms: Mapped[float | None] = mapped_column(Float)
    packet_loss_pct: Mapped[float | None] = mapped_column(Float)
    stream_fps: Mapped[float | None] = mapped_column(Float)
    stream_bitrate_kbps: Mapped[float | None] = mapped_column(Float)
    decode_errors: Mapped[int | None] = mapped_column(Integer)
    snapshot_ms: Mapped[float | None] = mapped_column(Float)
    temperature_c: Mapped[float | None] = mapped_column(Float)
    uptime_s: Mapped[int | None] = mapped_column(Integer)

    # image quality
    blur_score: Mapped[float | None] = mapped_column(Float)
    brightness: Mapped[float | None] = mapped_column(Float)
    contrast: Mapped[float | None] = mapped_column(Float)
    obstruction_pct: Mapped[float | None] = mapped_column(Float)
    scene_change: Mapped[float | None] = mapped_column(Float)
    ir_active: Mapped[bool | None] = mapped_column(Boolean)

    # storage
    disk_used_pct: Mapped[float | None] = mapped_column(Float)
    disk_smart: Mapped[dict[str, Any] | None] = mapped_column(JSONBType)
    write_errors: Mapped[int | None] = mapped_column(Integer)
    recording_ok: Mapped[bool | None] = mapped_column(Boolean)

    __table_args__ = (
        Index("ix_telemetry_device_ts", "device_id", "ts"),
        Index("ix_telemetry_org_ts", "org_id", "ts"),
        Index("ix_telemetry_site_ts", "site_id", "ts"),
    )


class MaintenancePrediction(Base, UUIDMixin, TimestampMixin):
    """Predictive maintenance output with evidence and recommended action."""

    __tablename__ = "maintenance_predictions"

    org_id: Mapped[uuid.UUID] = mapped_column(
        GUID(), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )
    site_id: Mapped[uuid.UUID] = mapped_column(GUID(), nullable=False)
    device_id: Mapped[uuid.UUID] = mapped_column(
        GUID(), ForeignKey("devices.id", ondelete="CASCADE"), nullable=False
    )
    channel_id: Mapped[uuid.UUID | None] = mapped_column(GUID())

    prediction_type: Mapped[str] = mapped_column(String(40), nullable=False)
    predicted_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    eta_days: Mapped[float | None] = mapped_column(Float)
    confidence: Mapped[float] = mapped_column(Float, nullable=False)
    evidence: Mapped[dict[str, Any]] = mapped_column(JSONBType, default=dict)
    recommended_action: Mapped[str] = mapped_column(Text, nullable=False)
    est_cost_paise: Mapped[int | None] = mapped_column(Integer)

    state: Mapped[str] = mapped_column(String(20), default="open", nullable=False)
    outcome: Mapped[str | None] = mapped_column(String(20))
    resolved_at: Mapped[datetime | None] = mapped_column(UTCDateTime())

    __table_args__ = (
        Index("ix_predictions_org_state", "org_id", "state"),
        Index("ix_predictions_device", "device_id"),
    )


class EdgeCommand(Base, UUIDMixin, TimestampMixin):
    """A unit of work queued for an edge node.

    The heartbeat has always been the command channel, but the commands it
    returned were recomputed from live telemetry on every call and never
    stored. That is fine for advisory backpressure hints ("throttle upload")
    and useless for work that must actually happen: a discovery scan issued
    while the node is mid-restart simply evaporated, and nothing recorded
    whether the node ever ran it.

    These rows are the durable half of that channel. They are deliberately
    **not** in the shared KV store: deployed Redis runs ``allkeys-lru`` and
    may drop any key, whereas an installer standing in a shop waiting for a
    scan needs the request to survive. Ephemeral scan *progress* still lives
    in the KV store; the command and its result live here.
    """

    __tablename__ = "edge_commands"

    org_id: Mapped[uuid.UUID] = mapped_column(
        GUID(), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )
    site_id: Mapped[uuid.UUID] = mapped_column(GUID(), nullable=False)
    node_id: Mapped[uuid.UUID] = mapped_column(
        GUID(), ForeignKey("edge_nodes.id", ondelete="CASCADE"), nullable=False
    )

    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(
        String(16), default=EdgeCommandStatus.PENDING, nullable=False
    )
    # Command arguments. Never holds a plaintext credential — the payload
    # carries a reference and the agent fetches secrets over its own
    # authenticated channel.
    payload: Mapped[dict[str, Any]] = mapped_column(JSONBType, default=dict)
    result: Mapped[dict[str, Any] | None] = mapped_column(JSONBType)
    error: Mapped[str | None] = mapped_column(Text)

    # Correlates a command with the discovery job the installer is polling.
    job_id: Mapped[uuid.UUID | None] = mapped_column(GUID())
    requested_by: Mapped[uuid.UUID | None] = mapped_column(GUID())

    attempts: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    max_attempts: Mapped[int] = mapped_column(Integer, default=3, nullable=False)
    dispatched_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    completed_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    # A command nobody collected is worse than no command: it would execute
    # long after the installer left the site.
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)

    __table_args__ = (
        # The heartbeat's claim query: pending work for this node, oldest first.
        Index("ix_edge_commands_dispatch", "node_id", "status", "created_at"),
        Index("ix_edge_commands_job", "job_id"),
        Index("ix_edge_commands_org", "org_id"),
    )
