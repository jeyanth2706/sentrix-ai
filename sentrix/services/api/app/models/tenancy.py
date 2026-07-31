"""Organisations, sites, users, roles, memberships, API keys."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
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

from app.core.config import settings
from app.core.database import (
    GUID,
    Base,
    JSONBType,
    SoftDeleteMixin,
    TimestampMixin,
    UTCDateTime,
    UUIDMixin,
)
from app.models.enums import DeploymentMode, OrgStatus, PartnerTier


class Partner(Base, UUIDMixin, TimestampMixin):
    """Dealer / System Integrator. Owns customer organisations."""

    __tablename__ = "partners"

    legal_name: Mapped[str] = mapped_column(String(255), nullable=False)
    display_name: Mapped[str] = mapped_column(String(255), nullable=False)
    slug: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    tier: Mapped[str] = mapped_column(String(20), default=PartnerTier.REGISTERED, nullable=False)
    gstin: Mapped[str | None] = mapped_column(String(15))
    pan: Mapped[str | None] = mapped_column(String(10))
    contact_email: Mapped[str] = mapped_column(String(255), nullable=False)
    contact_phone: Mapped[str] = mapped_column(String(20), nullable=False)
    address: Mapped[dict[str, Any]] = mapped_column(JSONBType, default=dict)
    commission_pct: Mapped[float] = mapped_column(Float, default=15.0, nullable=False)
    branding: Mapped[dict[str, Any]] = mapped_column(JSONBType, default=dict)
    status: Mapped[str] = mapped_column(String(20), default="active", nullable=False)
    onboarded_at: Mapped[datetime | None] = mapped_column(UTCDateTime())

    organizations: Mapped[list[Organization]] = relationship(back_populates="partner")

    __table_args__ = (
        CheckConstraint("commission_pct >= 0 AND commission_pct <= 50", name="commission_range"),
        Index("ix_partners_tier", "tier"),
    )


class Organization(Base, UUIDMixin, TimestampMixin, SoftDeleteMixin):
    """Tenant root. Every business record hangs off org_id."""

    __tablename__ = "organizations"

    partner_id: Mapped[uuid.UUID | None] = mapped_column(
        GUID(), ForeignKey("partners.id", ondelete="SET NULL")
    )
    legal_name: Mapped[str] = mapped_column(String(255), nullable=False)
    display_name: Mapped[str] = mapped_column(String(255), nullable=False)
    slug: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    status: Mapped[str] = mapped_column(String(20), default=OrgStatus.TRIAL, nullable=False)
    vertical: Mapped[str | None] = mapped_column(String(64))

    # India commercial identity
    gstin: Mapped[str | None] = mapped_column(String(15))
    pan: Mapped[str | None] = mapped_column(String(10))
    billing_address: Mapped[dict[str, Any]] = mapped_column(JSONBType, default=dict)
    billing_state: Mapped[str | None] = mapped_column(String(2))

    primary_language: Mapped[str] = mapped_column(String(2), default="en", nullable=False)
    timezone: Mapped[str] = mapped_column(
        String(64), default=settings.DEFAULT_TIMEZONE, nullable=False
    )

    # data governance (DPDP)
    data_region: Mapped[str] = mapped_column(String(32), default="ap-south-1", nullable=False)
    allow_cross_border: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    training_optin: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    training_optin_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    dpo_name: Mapped[str | None] = mapped_column(String(255))
    dpo_email: Mapped[str | None] = mapped_column(String(255))
    grievance_contact: Mapped[str | None] = mapped_column(String(255))

    trial_ends_at: Mapped[datetime | None] = mapped_column(UTCDateTime())

    partner: Mapped[Partner | None] = relationship(back_populates="organizations")
    sites: Mapped[list[Site]] = relationship(
        back_populates="organization", cascade="all, delete-orphan"
    )
    memberships: Mapped[list[Membership]] = relationship(
        back_populates="organization", cascade="all, delete-orphan"
    )

    __table_args__ = (
        Index("ix_organizations_partner", "partner_id"),
        Index("ix_organizations_status", "status"),
    )


class SiteGroup(Base, UUIDMixin, TimestampMixin):
    """Optional hierarchy above sites (region, cluster, franchise group)."""

    __tablename__ = "site_groups"

    org_id: Mapped[uuid.UUID] = mapped_column(
        GUID(), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )
    parent_id: Mapped[uuid.UUID | None] = mapped_column(
        GUID(), ForeignKey("site_groups.id", ondelete="CASCADE")
    )
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    path: Mapped[str | None] = mapped_column(String(1024))

    __table_args__ = (Index("ix_site_groups_org", "org_id"),)


class Site(Base, UUIDMixin, TimestampMixin, SoftDeleteMixin):
    """A physical location. The billing anchor."""

    __tablename__ = "sites"

    org_id: Mapped[uuid.UUID] = mapped_column(
        GUID(), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )
    site_group_id: Mapped[uuid.UUID | None] = mapped_column(
        GUID(), ForeignKey("site_groups.id", ondelete="SET NULL")
    )
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    code: Mapped[str | None] = mapped_column(String(64))
    vertical: Mapped[str | None] = mapped_column(String(64))
    deployment_mode: Mapped[str] = mapped_column(
        String(4), default=DeploymentMode.M2, nullable=False
    )

    address: Mapped[dict[str, Any]] = mapped_column(JSONBType, default=dict)
    latitude: Mapped[float | None] = mapped_column(Float)
    longitude: Mapped[float | None] = mapped_column(Float)
    timezone: Mapped[str] = mapped_column(
        String(64), default=settings.DEFAULT_TIMEZONE, nullable=False
    )
    languages: Mapped[list[str]] = mapped_column(JSONBType, default=lambda: ["en"])
    floorplan_url: Mapped[str | None] = mapped_column(Text)

    # denormalised for dashboard speed
    health_score: Mapped[int | None] = mapped_column(SmallInteger)
    health_components: Mapped[dict[str, Any] | None] = mapped_column(JSONBType)
    health_updated_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    channels_connected: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    channels_ai: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

    commissioned_at: Mapped[datetime | None] = mapped_column(UTCDateTime())

    organization: Mapped[Organization] = relationship(back_populates="sites")
    devices: Mapped[list[Device]] = relationship(  # noqa: F821
        back_populates="site", cascade="all, delete-orphan"
    )

    __table_args__ = (
        UniqueConstraint("org_id", "code", name="uq_site_org_code"),
        CheckConstraint(
            "health_score IS NULL OR (health_score >= 0 AND health_score <= 100)",
            name="health_range",
        ),
        Index("ix_sites_org", "org_id"),
        Index("ix_sites_org_health", "org_id", "health_score"),
    )


class User(Base, UUIDMixin, TimestampMixin, SoftDeleteMixin):
    __tablename__ = "users"

    email: Mapped[str | None] = mapped_column(String(255), unique=True)
    phone: Mapped[str | None] = mapped_column(String(20), unique=True)
    full_name: Mapped[str] = mapped_column(String(255), nullable=False)
    password_hash: Mapped[str | None] = mapped_column(String(255))

    mfa_secret: Mapped[str | None] = mapped_column(String(255))
    mfa_enabled: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    mfa_verified_at: Mapped[datetime | None] = mapped_column(UTCDateTime())

    preferred_language: Mapped[str] = mapped_column(String(2), default="en", nullable=False)
    avatar_url: Mapped[str | None] = mapped_column(Text)
    is_platform_admin: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)

    last_login_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    failed_attempts: Mapped[int] = mapped_column(SmallInteger, default=0, nullable=False)
    locked_until: Mapped[datetime | None] = mapped_column(UTCDateTime())

    memberships: Mapped[list[Membership]] = relationship(
        back_populates="user",
        cascade="all, delete-orphan",
        foreign_keys="Membership.user_id",
    )

    __table_args__ = (
        CheckConstraint("email IS NOT NULL OR phone IS NOT NULL", name="contact_required"),
        Index("ix_users_email", "email"),
        Index("ix_users_phone", "phone"),
    )


class Role(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "roles"

    org_id: Mapped[uuid.UUID | None] = mapped_column(
        GUID(), ForeignKey("organizations.id", ondelete="CASCADE")
    )
    name: Mapped[str] = mapped_column(String(64), nullable=False)
    label: Mapped[str] = mapped_column(String(128), nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    permissions: Mapped[list[str]] = mapped_column(JSONBType, default=list)
    is_system: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)

    __table_args__ = (UniqueConstraint("org_id", "name", name="uq_role_org_name"),)


class Membership(Base, UUIDMixin, TimestampMixin):
    """Binds a user to an organisation with a role and an access scope."""

    __tablename__ = "memberships"

    user_id: Mapped[uuid.UUID] = mapped_column(
        GUID(), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    org_id: Mapped[uuid.UUID] = mapped_column(
        GUID(), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )
    role_name: Mapped[str] = mapped_column(String(64), nullable=False)

    site_scope: Mapped[list[str] | None] = mapped_column(JSONBType)
    camera_deny: Mapped[list[str]] = mapped_column(JSONBType, default=list)
    gated_allowed: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)

    invited_by: Mapped[uuid.UUID | None] = mapped_column(GUID(), ForeignKey("users.id"))
    accepted_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    expires_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    revoked_at: Mapped[datetime | None] = mapped_column(UTCDateTime())

    user: Mapped[User] = relationship(back_populates="memberships", foreign_keys=[user_id])
    organization: Mapped[Organization] = relationship(back_populates="memberships")

    __table_args__ = (
        UniqueConstraint("user_id", "org_id", name="uq_membership_user_org"),
        Index("ix_memberships_org", "org_id"),
        Index("ix_memberships_user", "user_id"),
    )


class ApiKey(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "api_keys"

    org_id: Mapped[uuid.UUID] = mapped_column(
        GUID(), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    key_prefix: Mapped[str] = mapped_column(String(20), nullable=False)
    key_hash: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    scopes: Mapped[list[str]] = mapped_column(JSONBType, default=list)
    created_by: Mapped[uuid.UUID | None] = mapped_column(GUID(), ForeignKey("users.id"))
    last_used_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    expires_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    revoked_at: Mapped[datetime | None] = mapped_column(UTCDateTime())

    __table_args__ = (Index("ix_api_keys_org", "org_id"),)


class RefreshToken(Base, UUIDMixin, TimestampMixin):
    """Rotating refresh tokens with reuse detection."""

    __tablename__ = "refresh_tokens"

    user_id: Mapped[uuid.UUID] = mapped_column(
        GUID(), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    family_id: Mapped[uuid.UUID] = mapped_column(GUID(), nullable=False)
    user_agent: Mapped[str | None] = mapped_column(String(512))
    ip_address: Mapped[str | None] = mapped_column(String(45))
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    used_at: Mapped[datetime | None] = mapped_column(UTCDateTime())

    __table_args__ = (
        Index("ix_refresh_tokens_user", "user_id"),
        Index("ix_refresh_tokens_family", "family_id"),
    )
