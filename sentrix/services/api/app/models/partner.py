"""Dealer / SI operations: deal registration, AMC, tickets, commissions."""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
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
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import GUID, Base, JSONBType, TimestampMixin, UTCDateTime, UUIDMixin
from app.models.enums import Severity, TicketSource, TicketStatus


class DealRegistration(Base, UUIDMixin, TimestampMixin):
    """Channel-conflict protection. A registered deal is contractually
    off-limits to direct sales for the protection window."""

    __tablename__ = "deal_registrations"

    partner_id: Mapped[uuid.UUID] = mapped_column(
        GUID(), ForeignKey("partners.id", ondelete="CASCADE"), nullable=False
    )
    prospect_name: Mapped[str] = mapped_column(String(255), nullable=False)
    prospect_city: Mapped[str | None] = mapped_column(String(128))
    prospect_contact: Mapped[str | None] = mapped_column(String(255))
    est_channels: Mapped[int | None] = mapped_column(Integer)
    est_value_paise: Mapped[int | None] = mapped_column(BigInteger)
    status: Mapped[str] = mapped_column(String(20), default="registered", nullable=False)
    protected_until: Mapped[date] = mapped_column(Date, nullable=False)
    converted_org_id: Mapped[uuid.UUID | None] = mapped_column(
        GUID(), ForeignKey("organizations.id", ondelete="SET NULL")
    )
    notes: Mapped[str | None] = mapped_column(Text)

    __table_args__ = (
        Index("ix_deals_partner_status", "partner_id", "status"),
        Index("ix_deals_protected", "protected_until"),
    )


class AMCContract(Base, UUIDMixin, TimestampMixin):
    """Annual Maintenance Contract with SLA and preventive-visit schedule."""

    __tablename__ = "amc_contracts"

    org_id: Mapped[uuid.UUID] = mapped_column(
        GUID(), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )
    partner_id: Mapped[uuid.UUID | None] = mapped_column(
        GUID(), ForeignKey("partners.id", ondelete="SET NULL")
    )
    site_id: Mapped[uuid.UUID | None] = mapped_column(
        GUID(), ForeignKey("sites.id", ondelete="CASCADE")
    )
    contract_ref: Mapped[str] = mapped_column(String(64), nullable=False)
    contract_type: Mapped[str] = mapped_column(String(32), default="comprehensive", nullable=False)

    start_date: Mapped[date] = mapped_column(Date, nullable=False)
    end_date: Mapped[date] = mapped_column(Date, nullable=False)
    value_paise: Mapped[int | None] = mapped_column(BigInteger)

    visits_per_year: Mapped[int] = mapped_column(SmallInteger, default=4, nullable=False)
    visits_done: Mapped[int] = mapped_column(SmallInteger, default=0, nullable=False)
    last_visit_at: Mapped[date | None] = mapped_column(Date)
    next_visit_due: Mapped[date | None] = mapped_column(Date)

    sla_response_hours: Mapped[int] = mapped_column(SmallInteger, default=24, nullable=False)
    covered_devices: Mapped[list[str]] = mapped_column(JSONBType, default=list)
    auto_renew: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="active", nullable=False)

    __table_args__ = (
        UniqueConstraint("org_id", "contract_ref", name="uq_amc_ref"),
        Index("ix_amc_partner_end", "partner_id", "end_date"),
        Index("ix_amc_expiry", "end_date", "status"),
    )


class Ticket(Base, UUIDMixin, TimestampMixin):
    """Support / service ticket with SLA timers.

    Predictive maintenance alerts auto-create tickets in the assigned
    partner's queue — that is what makes the dealer look prescient.
    """

    __tablename__ = "tickets"

    org_id: Mapped[uuid.UUID] = mapped_column(
        GUID(), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )
    partner_id: Mapped[uuid.UUID | None] = mapped_column(
        GUID(), ForeignKey("partners.id", ondelete="SET NULL")
    )
    site_id: Mapped[uuid.UUID | None] = mapped_column(
        GUID(), ForeignKey("sites.id", ondelete="SET NULL")
    )
    device_id: Mapped[uuid.UUID | None] = mapped_column(
        GUID(), ForeignKey("devices.id", ondelete="SET NULL")
    )

    reference: Mapped[str] = mapped_column(String(32), unique=True, nullable=False)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    priority: Mapped[str] = mapped_column(String(16), default=Severity.MEDIUM, nullable=False)
    status: Mapped[str] = mapped_column(String(24), default=TicketStatus.OPEN, nullable=False)
    source: Mapped[str] = mapped_column(String(16), default=TicketSource.MANUAL, nullable=False)

    prediction_id: Mapped[uuid.UUID | None] = mapped_column(
        GUID(), ForeignKey("maintenance_predictions.id", ondelete="SET NULL")
    )
    reporter_id: Mapped[uuid.UUID | None] = mapped_column(GUID(), ForeignKey("users.id"))
    assignee_id: Mapped[uuid.UUID | None] = mapped_column(GUID(), ForeignKey("users.id"))

    sla_due_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    first_response_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    resolved_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    closed_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    satisfaction: Mapped[int | None] = mapped_column(SmallInteger)
    resolution_note: Mapped[str | None] = mapped_column(Text)

    __table_args__ = (
        Index("ix_tickets_partner_status", "partner_id", "status", "sla_due_at"),
        Index("ix_tickets_org_status", "org_id", "status"),
        Index("ix_tickets_assignee", "assignee_id"),
    )


class Commission(Base, UUIDMixin, TimestampMixin):
    """Recurring partner revenue share.

    Recurring — not one-time. This converts a dealer's project business into
    an annuity and aligns them with customer retention.
    """

    __tablename__ = "commissions"

    partner_id: Mapped[uuid.UUID] = mapped_column(
        GUID(), ForeignKey("partners.id", ondelete="CASCADE"), nullable=False
    )
    org_id: Mapped[uuid.UUID] = mapped_column(
        GUID(), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )
    invoice_id: Mapped[uuid.UUID | None] = mapped_column(
        GUID(), ForeignKey("invoices.id", ondelete="SET NULL")
    )
    period: Mapped[date] = mapped_column(Date, nullable=False)
    base_paise: Mapped[int] = mapped_column(BigInteger, nullable=False)
    rate_pct: Mapped[float] = mapped_column(Float, nullable=False)
    amount_paise: Mapped[int] = mapped_column(BigInteger, nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="accrued", nullable=False)
    paid_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    payout_ref: Mapped[str | None] = mapped_column(String(128))

    __table_args__ = (
        UniqueConstraint("partner_id", "org_id", "invoice_id", name="uq_commission_invoice"),
        Index("ix_commissions_partner_period", "partner_id", "period"),
    )


class InventoryItem(Base, UUIDMixin, TimestampMixin):
    """Dealer stock — appliances, cameras, spares — for RMA and provisioning."""

    __tablename__ = "inventory_items"

    partner_id: Mapped[uuid.UUID] = mapped_column(
        GUID(), ForeignKey("partners.id", ondelete="CASCADE"), nullable=False
    )
    sku: Mapped[str] = mapped_column(String(64), nullable=False)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    category: Mapped[str] = mapped_column(String(64), nullable=False)
    serial_number: Mapped[str | None] = mapped_column(String(128))
    quantity: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    unit_cost_paise: Mapped[int | None] = mapped_column(BigInteger)
    status: Mapped[str] = mapped_column(String(20), default="in_stock", nullable=False)
    allocated_org_id: Mapped[uuid.UUID | None] = mapped_column(GUID())
    allocated_site_id: Mapped[uuid.UUID | None] = mapped_column(GUID())
    warranty_expires: Mapped[date | None] = mapped_column(Date)
    meta: Mapped[dict[str, Any]] = mapped_column(JSONBType, default=dict)

    __table_args__ = (
        Index("ix_inventory_partner_status", "partner_id", "status"),
        Index("ix_inventory_serial", "serial_number"),
    )


class Webhook(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "webhooks"

    org_id: Mapped[uuid.UUID] = mapped_column(
        GUID(), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )
    url: Mapped[str] = mapped_column(Text, nullable=False)
    secret: Mapped[str] = mapped_column(String(128), nullable=False)
    events: Mapped[list[str]] = mapped_column(JSONBType, default=list)
    active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    description: Mapped[str | None] = mapped_column(String(255))
    consecutive_failures: Mapped[int] = mapped_column(SmallInteger, default=0, nullable=False)
    last_success_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    last_failure_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    disabled_at: Mapped[datetime | None] = mapped_column(UTCDateTime())

    __table_args__ = (Index("ix_webhooks_org", "org_id", "active"),)


class WebhookDelivery(Base, UUIDMixin):
    __tablename__ = "webhook_deliveries"

    org_id: Mapped[uuid.UUID] = mapped_column(GUID(), nullable=False)
    webhook_id: Mapped[uuid.UUID] = mapped_column(
        GUID(), ForeignKey("webhooks.id", ondelete="CASCADE"), nullable=False
    )
    event_type: Mapped[str] = mapped_column(String(64), nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(JSONBType, default=dict)
    attempt: Mapped[int] = mapped_column(SmallInteger, default=1, nullable=False)
    status_code: Mapped[int | None] = mapped_column(Integer)
    response_ms: Mapped[int | None] = mapped_column(Integer)
    error: Mapped[str | None] = mapped_column(Text)
    succeeded: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    next_retry_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime(), nullable=False, default=datetime.utcnow
    )

    __table_args__ = (
        Index("ix_deliveries_webhook_ts", "webhook_id", "created_at"),
        Index("ix_deliveries_retry", "next_retry_at", "succeeded"),
    )


class Notification(Base, UUIDMixin):
    __tablename__ = "notifications"

    org_id: Mapped[uuid.UUID] = mapped_column(GUID(), nullable=False)
    user_id: Mapped[uuid.UUID | None] = mapped_column(GUID())
    channel: Mapped[str] = mapped_column(String(16), nullable=False)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    body: Mapped[str] = mapped_column(Text, nullable=False)
    language: Mapped[str] = mapped_column(String(2), default="en", nullable=False)
    severity: Mapped[str] = mapped_column(String(16), default=Severity.INFO, nullable=False)
    deep_link: Mapped[str | None] = mapped_column(Text)
    thumb_url: Mapped[str | None] = mapped_column(Text)
    event_id: Mapped[uuid.UUID | None] = mapped_column(GUID())
    incident_id: Mapped[uuid.UUID | None] = mapped_column(GUID())

    sent_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    delivered_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    read_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    failed_reason: Mapped[str | None] = mapped_column(Text)
    provider_ref: Mapped[str | None] = mapped_column(String(128))

    # ------------------------------------------------------------ delivery
    # Lifecycle: queued → sent → delivered, or → failed / provider_not_configured.
    # "provider_not_configured" is a first-class outcome, not a silent success:
    # in a security product a notification that was never really sent must be
    # visibly distinguishable from one that was.
    status: Mapped[str] = mapped_column(String(24), default="queued", nullable=False)
    provider: Mapped[str | None] = mapped_column(String(32))
    attempts: Mapped[int] = mapped_column(SmallInteger, default=0, nullable=False)
    last_attempt_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    next_retry_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    # Dedupe key: one logical alert per user per channel. Unique, so a replayed
    # ingest cannot notify the same person twice for the same event.
    dedupe_key: Mapped[str | None] = mapped_column(String(160), unique=True)

    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime(), nullable=False, default=datetime.utcnow
    )

    __table_args__ = (
        Index("ix_notifications_org_user", "org_id", "user_id", "created_at"),
        Index("ix_notifications_unread", "user_id", "read_at"),
        # Drives the delivery worker's claim query.
        Index("ix_notifications_dispatch", "status", "next_retry_at"),
    )
