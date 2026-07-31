"""Billing, subscription, GST invoicing and payment schemas."""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Any, Literal

from pydantic import Field

from app.schemas.common import SentrixModel


class PlanOut(SentrixModel):
    code: str
    name: str
    description: str | None = None
    site_fee_rupees: float
    included_channels: int
    included_ai: int
    ai_channel_rupees: float
    extra_channel_rupees: float
    storage_gb_rupees: float
    features: dict[str, Any] = Field(default_factory=dict)
    limits: dict[str, Any] = Field(default_factory=dict)
    annual_discount_pct: float
    is_public: bool = True


class SubscriptionOut(SentrixModel):
    id: uuid.UUID
    org_id: uuid.UUID
    site_id: uuid.UUID | None = None
    plan_code: str
    plan_name: str | None = None
    term: str
    status: str
    current_period_start: datetime
    current_period_end: datetime
    quantity_channels: int
    quantity_ai: int
    storage_gb: int
    addons: list[dict[str, Any]] = Field(default_factory=list)
    trial_ends_at: datetime | None = None
    cancel_at: datetime | None = None
    grace_until: datetime | None = None
    estimated_next_invoice_rupees: float | None = None


class SubscriptionChange(SentrixModel):
    plan_code: str | None = None
    term: Literal["monthly", "annual"] | None = None
    addons: list[str] | None = None
    cancel_at_period_end: bool | None = None


class ProrationLine(SentrixModel):
    description: str
    amount_rupees: float
    is_credit: bool = False


class SubscriptionPreview(SentrixModel):
    """Always shown before a plan change. No surprise invoices."""

    current_plan: str
    new_plan: str
    proration_lines: list[ProrationLine] = Field(default_factory=list)
    immediate_charge_rupees: float = 0
    next_invoice_rupees: float = 0
    next_invoice_date: date
    effective_from: datetime


class UsageOut(SentrixModel):
    period_start: date
    period_end: date
    channels_connected: int = 0
    channels_ai: int = 0
    ai_by_tier: dict[str, int] = Field(default_factory=dict)
    storage_gb: float = 0
    api_calls: int = 0
    nl_searches: int = 0
    copilot_msgs: int = 0
    events_generated: int = 0
    estimated_cost_rupees: float = 0


class InvoiceLineOut(SentrixModel):
    line_no: int
    description: str
    sac_code: str
    quantity: float
    unit: str
    unit_price_rupees: float
    amount_rupees: float
    gst_rate: float


class InvoiceOut(SentrixModel):
    id: uuid.UUID
    invoice_number: str
    financial_year: str
    issue_date: date
    due_date: date
    period_start: date | None = None
    period_end: date | None = None

    supplier_gstin: str
    recipient_gstin: str | None = None
    recipient_name: str
    recipient_address: dict[str, Any] = Field(default_factory=dict)
    place_of_supply: str
    is_interstate: bool
    reverse_charge: bool = False
    sac_code: str

    subtotal_rupees: float
    discount_rupees: float
    taxable_rupees: float
    cgst_rupees: float
    sgst_rupees: float
    igst_rupees: float
    total_rupees: float
    tds_rupees: float
    amount_paid_rupees: float
    balance_rupees: float

    status: str
    irn: str | None = None
    pdf_url: str | None = None
    lines: list[InvoiceLineOut] = Field(default_factory=list)
    created_at: datetime


class GSTBreakdown(SentrixModel):
    """Explicit CGST/SGST vs IGST split — the thing most SaaS billing gets wrong."""

    taxable_rupees: float
    gst_rate: float
    is_interstate: bool
    cgst_rupees: float = 0
    sgst_rupees: float = 0
    igst_rupees: float = 0
    total_tax_rupees: float
    place_of_supply: str
    supplier_state: str
    explanation: str


# ---------------------------------------------------------------- payments
class PaymentIntentRequest(SentrixModel):
    invoice_id: uuid.UUID | None = None
    amount_rupees: float | None = Field(default=None, gt=0)
    method: Literal[
        "upi", "upi_autopay", "card", "netbanking", "nach", "wallet", "bank_transfer"
    ] = "upi"
    return_url: str | None = None


class PaymentIntentOut(SentrixModel):
    """Provider-agnostic. The client never learns which gateway is in use
    beyond the fields it needs to render the checkout."""

    payment_id: uuid.UUID
    provider: str
    provider_order_id: str
    amount_rupees: float
    currency: str = "INR"
    checkout_url: str | None = None
    upi_intent_url: str | None = None
    qr_code_data: str | None = None
    expires_at: datetime | None = None
    provider_params: dict[str, Any] = Field(
        default_factory=dict, description="Fields the client SDK needs (key id, order id, etc.)"
    )


class PaymentVerifyRequest(SentrixModel):
    payment_id: uuid.UUID
    provider_payment_id: str
    provider_signature: str | None = None
    provider_order_id: str | None = None


class PaymentOut(SentrixModel):
    id: uuid.UUID
    invoice_id: uuid.UUID | None = None
    amount_rupees: float
    currency: str
    method: str | None = None
    provider: str
    status: str
    failure_reason: str | None = None
    attempt_no: int
    paid_at: datetime | None = None
    created_at: datetime


class MandateCreateRequest(SentrixModel):
    method: Literal["upi_autopay", "nach"] = "upi_autopay"
    max_amount_rupees: float = Field(gt=0, le=100000)
    payer_vpa: str | None = None
    valid_until: date | None = None


class MandateOut(SentrixModel):
    id: uuid.UUID
    provider: str
    provider_mandate_id: str
    method: str
    max_amount_rupees: float
    status: str
    payer_vpa: str | None = None
    valid_from: date | None = None
    valid_until: date | None = None
    last_debit_at: datetime | None = None
    approval_url: str | None = None


class PreDebitNotice(SentrixModel):
    """RBI requires notifying the payer 24h before an e-mandate debit."""

    mandate_id: uuid.UUID
    amount_rupees: float
    debit_date: date
    notified_at: datetime
    channel: str = "sms"


class WebhookEventIn(SentrixModel):
    provider: str
    event_type: str
    payload: dict[str, Any]
    signature: str | None = None
