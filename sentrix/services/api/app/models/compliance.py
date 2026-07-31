"""DPDP compliance: retention, DPIA, data-principal requests, audit trail."""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import GUID, Base, JSONBType, TimestampMixin, UTCDateTime, UUIDMixin
from app.models.enums import DPRKind, DPRState, MediaKind, StorageTier


class RetentionPolicy(Base, UUIDMixin, TimestampMixin):
    """Per-scope, per-data-class retention. Enforced by an automated job
    that produces verifiable deletion records (DPDP Rule 8 alignment)."""

    __tablename__ = "retention_policies"

    org_id: Mapped[uuid.UUID] = mapped_column(
        GUID(), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )
    scope_type: Mapped[str] = mapped_column(String(16), nullable=False)  # org|site|channel
    scope_id: Mapped[uuid.UUID | None] = mapped_column(GUID())
    data_class: Mapped[str] = mapped_column(String(32), nullable=False)
    retention_days: Mapped[int] = mapped_column(Integer, nullable=False)
    hard_max_days: Mapped[int | None] = mapped_column(Integer)
    set_by: Mapped[uuid.UUID | None] = mapped_column(GUID(), ForeignKey("users.id"))

    __table_args__ = (
        UniqueConstraint(
            "org_id", "scope_type", "scope_id", "data_class", name="uq_retention_scope"
        ),
        CheckConstraint("retention_days > 0", name="retention_positive"),
        Index("ix_retention_org", "org_id"),
    )


class DPIARecord(Base, UUIDMixin, TimestampMixin):
    """Data Protection Impact Assessment. Mandatory before any Gated Skill.

    Requires two distinct approvers — a single admin cannot unilaterally
    switch on facial recognition.
    """

    __tablename__ = "dpia_records"

    org_id: Mapped[uuid.UUID] = mapped_column(
        GUID(), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )
    site_id: Mapped[uuid.UUID | None] = mapped_column(GUID())
    skill_id: Mapped[str] = mapped_column(String(64), nullable=False)

    purpose: Mapped[str] = mapped_column(Text, nullable=False)
    lawful_basis: Mapped[str] = mapped_column(String(128), nullable=False)
    data_categories: Mapped[list[str]] = mapped_column(JSONBType, default=list)
    risk_assessment: Mapped[dict[str, Any]] = mapped_column(JSONBType, default=dict)
    mitigations: Mapped[str] = mapped_column(Text, nullable=False)
    retention_days: Mapped[int] = mapped_column(Integer, nullable=False)

    approved_by_1: Mapped[uuid.UUID] = mapped_column(GUID(), ForeignKey("users.id"), nullable=False)
    approved_by_2: Mapped[uuid.UUID] = mapped_column(GUID(), ForeignKey("users.id"), nullable=False)
    approved_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    review_due: Mapped[date] = mapped_column(Date, nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(UTCDateTime())

    __table_args__ = (
        CheckConstraint("approved_by_1 <> approved_by_2", name="two_person_rule"),
        Index("ix_dpia_org_skill", "org_id", "skill_id"),
    )


class LegalAttestation(Base, UUIDMixin, TimestampMixin):
    """Named accountable person affirming the lawful basis for a Gated Skill."""

    __tablename__ = "legal_attestations"

    org_id: Mapped[uuid.UUID] = mapped_column(
        GUID(), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )
    skill_id: Mapped[str] = mapped_column(String(64), nullable=False)
    accountable_person: Mapped[str] = mapped_column(String(255), nullable=False)
    designation: Mapped[str] = mapped_column(String(128), nullable=False)
    lawful_basis: Mapped[str] = mapped_column(String(128), nullable=False)
    statement: Mapped[str] = mapped_column(Text, nullable=False)
    attested_by: Mapped[uuid.UUID] = mapped_column(GUID(), ForeignKey("users.id"), nullable=False)
    ip_address: Mapped[str | None] = mapped_column(String(45))
    valid_until: Mapped[date | None] = mapped_column(Date)
    revoked_at: Mapped[datetime | None] = mapped_column(UTCDateTime())

    __table_args__ = (Index("ix_attestation_org_skill", "org_id", "skill_id"),)


class DataRequest(Base, UUIDMixin, TimestampMixin):
    """Data Principal request under DPDP: access, erasure, correction, grievance."""

    __tablename__ = "data_requests"

    org_id: Mapped[uuid.UUID] = mapped_column(
        GUID(), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )
    reference: Mapped[str] = mapped_column(String(32), nullable=False)
    kind: Mapped[str] = mapped_column(String(20), default=DPRKind.ACCESS, nullable=False)
    state: Mapped[str] = mapped_column(String(20), default=DPRState.RECEIVED, nullable=False)

    requester_name: Mapped[str] = mapped_column(String(255), nullable=False)
    requester_contact: Mapped[str] = mapped_column(String(255), nullable=False)
    identity_verified: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    verification_note: Mapped[str | None] = mapped_column(Text)
    scope_description: Mapped[str] = mapped_column(Text, nullable=False)

    received_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    due_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    fulfilled_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    refusal_reason: Mapped[str | None] = mapped_column(Text)
    handler_id: Mapped[uuid.UUID | None] = mapped_column(GUID(), ForeignKey("users.id"))
    artifacts: Mapped[list[dict[str, Any]]] = mapped_column(JSONBType, default=list)

    __table_args__ = (
        UniqueConstraint("org_id", "reference", name="uq_dpr_ref"),
        Index("ix_dpr_org_state", "org_id", "state", "due_at"),
    )


class AuditLog(Base):
    """Append-only, hash-chained audit trail.

    Every authentication, permission change, config change, footage view,
    export, and search lands here. Tampering breaks the chain and is
    detectable by re-walking `prev_hash`.
    """

    __tablename__ = "audit_log"

    # BigInteger autoincrement is unsupported on SQLite; variant keeps
    # Postgres on BIGSERIAL while tests run on plain INTEGER.
    id: Mapped[int] = mapped_column(
        BigInteger().with_variant(Integer, "sqlite"),
        primary_key=True,
        autoincrement=True,
    )
    ts: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    org_id: Mapped[uuid.UUID | None] = mapped_column(GUID())
    actor_id: Mapped[uuid.UUID | None] = mapped_column(GUID())
    actor_type: Mapped[str] = mapped_column(String(16), default="user", nullable=False)
    action: Mapped[str] = mapped_column(String(64), nullable=False)
    resource_type: Mapped[str | None] = mapped_column(String(32))
    resource_id: Mapped[uuid.UUID | None] = mapped_column(GUID())
    site_id: Mapped[uuid.UUID | None] = mapped_column(GUID())
    channel_id: Mapped[uuid.UUID | None] = mapped_column(GUID())
    purpose: Mapped[str | None] = mapped_column(String(255))
    ip_address: Mapped[str | None] = mapped_column(String(45))
    user_agent: Mapped[str | None] = mapped_column(String(512))
    request_id: Mapped[str | None] = mapped_column(String(64))
    meta: Mapped[dict[str, Any]] = mapped_column(JSONBType, default=dict)
    prev_hash: Mapped[str | None] = mapped_column(String(64))
    entry_hash: Mapped[str] = mapped_column(String(64), nullable=False)

    __table_args__ = (
        Index("ix_audit_org_ts", "org_id", "ts"),
        Index("ix_audit_actor_ts", "actor_id", "ts"),
        Index("ix_audit_action_ts", "org_id", "action", "ts"),
        Index("ix_audit_resource", "resource_id"),
    )


class MediaObject(Base, UUIDMixin, TimestampMixin):
    """Clip / thumbnail / export with lifecycle and verifiable deletion."""

    __tablename__ = "media_objects"

    org_id: Mapped[uuid.UUID] = mapped_column(
        GUID(), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )
    site_id: Mapped[uuid.UUID] = mapped_column(GUID(), nullable=False)
    channel_id: Mapped[uuid.UUID | None] = mapped_column(GUID())
    kind: Mapped[str] = mapped_column(String(16), default=MediaKind.CLIP, nullable=False)

    storage_key: Mapped[str] = mapped_column(Text, unique=True, nullable=False)
    storage_tier: Mapped[str] = mapped_column(String(8), default=StorageTier.HOT, nullable=False)
    bytes: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    duration_s: Mapped[int | None] = mapped_column(Integer)
    codec: Mapped[str | None] = mapped_column(String(16))
    width: Mapped[int | None] = mapped_column(Integer)
    height: Mapped[int | None] = mapped_column(Integer)
    sha256: Mapped[str | None] = mapped_column(String(64))

    starts_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    ends_at: Mapped[datetime | None] = mapped_column(UTCDateTime())

    redacted: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    legal_hold: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    expires_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    deleted_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    deletion_proof: Mapped[str | None] = mapped_column(String(128))

    __table_args__ = (
        Index("ix_media_org_ts", "org_id", "created_at"),
        Index("ix_media_expiry", "expires_at"),
        Index("ix_media_channel", "channel_id", "starts_at"),
    )


class ConsentRecord(Base, UUIDMixin, TimestampMixin):
    """Notice + consent artefacts generated for a site (signage, QR notice)."""

    __tablename__ = "consent_records"

    org_id: Mapped[uuid.UUID] = mapped_column(
        GUID(), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )
    site_id: Mapped[uuid.UUID] = mapped_column(GUID(), nullable=False)
    notice_version: Mapped[str] = mapped_column(String(16), default="1.0", nullable=False)
    languages: Mapped[list[str]] = mapped_column(JSONBType, default=list)
    purposes: Mapped[list[str]] = mapped_column(JSONBType, default=list)
    retention_days: Mapped[int] = mapped_column(Integer, nullable=False)
    fiduciary_name: Mapped[str] = mapped_column(String(255), nullable=False)
    grievance_contact: Mapped[str] = mapped_column(String(255), nullable=False)
    signage_key: Mapped[str | None] = mapped_column(Text)
    published_at: Mapped[datetime | None] = mapped_column(UTCDateTime())

    __table_args__ = (Index("ix_consent_org_site", "org_id", "site_id"),)
