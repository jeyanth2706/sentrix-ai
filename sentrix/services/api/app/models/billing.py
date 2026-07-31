"""Plans, subscriptions, usage metering, GST invoicing and payments.

All money is stored in **paise** (integer). Never floats for currency.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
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

from app.core.database import GUID, Base, JSONBType, TimestampMixin, UTCDateTime, UUIDMixin
from app.models.enums import (
    BillingTerm,
    InvoiceStatus,
    PaymentStatus,
    PlanCode,
    SubscriptionStatus,
)


class Plan(Base, TimestampMixin):
    """Two-meter pricing: a site fee plus a per-AI-channel fee.

    Per-camera pricing at Western rates kills Indian conversion; only 20–35%
    of cameras at a site actually need AI, so we bill those separately.
    """

    __tablename__ = "plans"

    code: Mapped[str] = mapped_column(String(20), primary_key=True)
    name: Mapped[str] = mapped_column(String(64), nullable=False)
    description: Mapped[str | None] = mapped_column(Text)

    site_fee_paise: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    included_channels: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    included_ai: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    ai_channel_paise: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    extra_channel_paise: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    storage_gb_paise: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)

    features: Mapped[dict[str, Any]] = mapped_column(JSONBType, default=dict)
    limits: Mapped[dict[str, Any]] = mapped_column(JSONBType, default=dict)
    annual_discount_pct: Mapped[float] = mapped_column(Float, default=16.67, nullable=False)
    is_public: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    sort_order: Mapped[int] = mapped_column(SmallInteger, default=0, nullable=False)


class Subscription(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "subscriptions"

    org_id: Mapped[uuid.UUID] = mapped_column(
        GUID(), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )
    site_id: Mapped[uuid.UUID | None] = mapped_column(
        GUID(), ForeignKey("sites.id", ondelete="CASCADE")
    )
    plan_code: Mapped[str] = mapped_column(
        String(20), ForeignKey("plans.code"), default=PlanCode.FREE, nullable=False
    )
    term: Mapped[str] = mapped_column(String(10), default=BillingTerm.MONTHLY, nullable=False)
    status: Mapped[str] = mapped_column(
        String(20), default=SubscriptionStatus.TRIALING, nullable=False
    )

    current_period_start: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    current_period_end: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)

    quantity_channels: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    quantity_ai: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    storage_gb: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    addons: Mapped[list[dict[str, Any]]] = mapped_column(JSONBType, default=list)
    custom_pricing: Mapped[dict[str, Any] | None] = mapped_column(JSONBType)

    partner_billed: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    mandate_id: Mapped[str | None] = mapped_column(String(128))
    provider_ref: Mapped[str | None] = mapped_column(String(128))

    trial_ends_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    cancel_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    cancelled_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    grace_until: Mapped[datetime | None] = mapped_column(UTCDateTime())

    __table_args__ = (
        Index("ix_subscriptions_org_status", "org_id", "status"),
        Index("ix_subscriptions_period_end", "current_period_end"),
    )


class UsageSnapshot(Base, UUIDMixin):
    """Immutable daily meter reading. Basis for invoicing and for disputes."""

    __tablename__ = "usage_snapshots"

    org_id: Mapped[uuid.UUID] = mapped_column(GUID(), nullable=False)
    site_id: Mapped[uuid.UUID | None] = mapped_column(GUID())
    captured_on: Mapped[date] = mapped_column(Date, nullable=False)

    channels_connected: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    channels_ai: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    ai_by_tier: Mapped[dict[str, Any]] = mapped_column(JSONBType, default=dict)
    storage_gb: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    api_calls: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    nl_searches: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    copilot_msgs: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    events_generated: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime(), nullable=False, default=datetime.utcnow
    )

    __table_args__ = (
        UniqueConstraint("org_id", "site_id", "captured_on", name="uq_usage_day"),
        Index("ix_usage_org_date", "org_id", "captured_on"),
    )


class Invoice(Base, UUIDMixin, TimestampMixin):
    """GST-compliant tax invoice.

    CGST+SGST for intra-state supply, IGST for inter-state — determined by
    comparing the recipient's place of supply with the supplier state.
    """

    __tablename__ = "invoices"

    org_id: Mapped[uuid.UUID] = mapped_column(
        GUID(), ForeignKey("organizations.id", ondelete="RESTRICT"), nullable=False
    )
    invoice_number: Mapped[str] = mapped_column(String(32), unique=True, nullable=False)
    financial_year: Mapped[str] = mapped_column(String(9), nullable=False)  # 2026-27
    issue_date: Mapped[date] = mapped_column(Date, nullable=False)
    due_date: Mapped[date] = mapped_column(Date, nullable=False)
    period_start: Mapped[date | None] = mapped_column(Date)
    period_end: Mapped[date | None] = mapped_column(Date)

    # GST identity
    supplier_gstin: Mapped[str] = mapped_column(String(15), nullable=False)
    recipient_gstin: Mapped[str | None] = mapped_column(String(15))
    recipient_name: Mapped[str] = mapped_column(String(255), nullable=False)
    recipient_address: Mapped[dict[str, Any]] = mapped_column(JSONBType, default=dict)
    place_of_supply: Mapped[str] = mapped_column(String(2), nullable=False)
    is_interstate: Mapped[bool] = mapped_column(Boolean, nullable=False)
    reverse_charge: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    is_sez: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    is_export: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    sac_code: Mapped[str] = mapped_column(String(8), default="998434", nullable=False)

    # amounts in paise
    subtotal_paise: Mapped[int] = mapped_column(BigInteger, nullable=False)
    discount_paise: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    taxable_paise: Mapped[int] = mapped_column(BigInteger, nullable=False)
    cgst_paise: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    sgst_paise: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    igst_paise: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    total_paise: Mapped[int] = mapped_column(BigInteger, nullable=False)
    tds_paise: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    amount_paid_paise: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)

    status: Mapped[str] = mapped_column(String(20), default=InvoiceStatus.DRAFT, nullable=False)
    irn: Mapped[str | None] = mapped_column(String(64))  # e-invoice reference number
    pdf_key: Mapped[str | None] = mapped_column(Text)
    notes: Mapped[str | None] = mapped_column(Text)

    lines: Mapped[list[InvoiceLine]] = relationship(
        back_populates="invoice", cascade="all, delete-orphan", order_by="InvoiceLine.line_no"
    )

    __table_args__ = (
        CheckConstraint(
            "(is_interstate = true AND cgst_paise = 0 AND sgst_paise = 0) OR "
            "(is_interstate = false AND igst_paise = 0)",
            name="gst_split_valid",
        ),
        Index("ix_invoices_org_date", "org_id", "issue_date"),
        Index("ix_invoices_status", "status"),
    )


class InvoiceLine(Base, UUIDMixin):
    __tablename__ = "invoice_lines"

    invoice_id: Mapped[uuid.UUID] = mapped_column(
        GUID(), ForeignKey("invoices.id", ondelete="CASCADE"), nullable=False
    )
    line_no: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    description: Mapped[str] = mapped_column(String(512), nullable=False)
    sac_code: Mapped[str] = mapped_column(String(8), default="998434", nullable=False)
    quantity: Mapped[float] = mapped_column(Float, nullable=False)
    unit: Mapped[str] = mapped_column(String(32), default="unit", nullable=False)
    unit_price_paise: Mapped[int] = mapped_column(BigInteger, nullable=False)
    amount_paise: Mapped[int] = mapped_column(BigInteger, nullable=False)
    gst_rate: Mapped[float] = mapped_column(Float, default=18.0, nullable=False)
    site_id: Mapped[uuid.UUID | None] = mapped_column(GUID())

    invoice: Mapped[Invoice] = relationship(back_populates="lines")

    __table_args__ = (UniqueConstraint("invoice_id", "line_no", name="uq_invoice_line"),)


class Payment(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "payments"

    org_id: Mapped[uuid.UUID] = mapped_column(GUID(), nullable=False)
    invoice_id: Mapped[uuid.UUID | None] = mapped_column(
        GUID(), ForeignKey("invoices.id", ondelete="SET NULL")
    )
    amount_paise: Mapped[int] = mapped_column(BigInteger, nullable=False)
    currency: Mapped[str] = mapped_column(String(3), default="INR", nullable=False)
    method: Mapped[str | None] = mapped_column(String(20))

    # provider-agnostic: adapters map these to Razorpay / Cashfree / PayU
    provider: Mapped[str] = mapped_column(String(20), default="mock", nullable=False)
    provider_order_id: Mapped[str | None] = mapped_column(String(128))
    provider_payment_id: Mapped[str | None] = mapped_column(String(128))
    provider_signature: Mapped[str | None] = mapped_column(String(256))
    provider_payload: Mapped[dict[str, Any]] = mapped_column(JSONBType, default=dict)

    status: Mapped[str] = mapped_column(String(20), default=PaymentStatus.PENDING, nullable=False)
    failure_reason: Mapped[str | None] = mapped_column(Text)
    attempt_no: Mapped[int] = mapped_column(SmallInteger, default=1, nullable=False)
    paid_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    refunded_at: Mapped[datetime | None] = mapped_column(UTCDateTime())

    __table_args__ = (
        Index("ix_payments_org_ts", "org_id", "created_at"),
        Index("ix_payments_invoice", "invoice_id"),
        Index("ix_payments_provider_order", "provider_order_id"),
    )


class PaymentMandate(Base, UUIDMixin, TimestampMixin):
    """UPI AutoPay / NACH e-mandate for recurring collection.

    RBI requires a pre-debit notification 24h before each charge.
    """

    __tablename__ = "payment_mandates"

    org_id: Mapped[uuid.UUID] = mapped_column(GUID(), nullable=False)
    provider: Mapped[str] = mapped_column(String(20), nullable=False)
    provider_mandate_id: Mapped[str] = mapped_column(String(128), nullable=False)
    method: Mapped[str] = mapped_column(String(20), nullable=False)
    max_amount_paise: Mapped[int] = mapped_column(BigInteger, nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="pending", nullable=False)
    payer_vpa: Mapped[str | None] = mapped_column(String(128))
    valid_from: Mapped[date | None] = mapped_column(Date)
    valid_until: Mapped[date | None] = mapped_column(Date)
    last_debit_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    revoked_at: Mapped[datetime | None] = mapped_column(UTCDateTime())

    __table_args__ = (Index("ix_mandates_org", "org_id"),)
