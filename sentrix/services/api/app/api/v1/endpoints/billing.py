"""Plans, subscriptions, usage, GST invoices and payments."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Header, Query, Request, status
from sqlalchemy import and_, desc, select

from app.api.deps import CurrentUserDep, DbSession, OrgId, RequirePermission
from app.core.config import settings
from app.core.exceptions import Conflict, NotFound, ValidationFailed
from app.core.logging import get_logger
from app.core.permissions import Permission
from app.models.billing import (
    Invoice,
    Payment,
    PaymentMandate,
    Plan,
    Subscription,
    UsageSnapshot,
)
from app.models.enums import InvoiceStatus, PaymentStatus, SubscriptionStatus
from app.models.tenancy import Organization
from app.schemas.billing import (
    GSTBreakdown,
    InvoiceLineOut,
    InvoiceOut,
    MandateCreateRequest,
    MandateOut,
    PaymentIntentOut,
    PaymentIntentRequest,
    PaymentOut,
    PaymentVerifyRequest,
    PlanOut,
    SubscriptionChange,
    SubscriptionOut,
    SubscriptionPreview,
    UsageOut,
)
from app.services.audit import AuditAction, AuditService
from app.services.billing import BillingService, paise, rupees
from app.services.payments import (
    MandateRequest,
    OrderRequest,
    available_providers,
    get_payment_provider,
)

log = get_logger(__name__)
router = APIRouter()


@router.get("/plans", response_model=list[PlanOut], summary="Public pricing plans")
async def list_plans(db: DbSession) -> list[PlanOut]:
    """Two meters: a per-site platform fee plus a per-AI-channel fee.

    Only 20–35% of cameras at a typical site need AI — the entrance, the till,
    the strong room, the loading bay. Charging for all of them at Western
    per-camera rates is what kills Indian conversion.
    """
    rows = list((await db.execute(select(Plan).order_by(Plan.sort_order))).scalars().all())
    return [
        PlanOut(
            code=p.code,
            name=p.name,
            description=p.description,
            site_fee_rupees=rupees(p.site_fee_paise),
            included_channels=p.included_channels,
            included_ai=p.included_ai,
            ai_channel_rupees=rupees(p.ai_channel_paise),
            extra_channel_rupees=rupees(p.extra_channel_paise),
            storage_gb_rupees=rupees(p.storage_gb_paise),
            features=p.features or {},
            limits=p.limits or {},
            annual_discount_pct=p.annual_discount_pct,
            is_public=p.is_public,
        )
        for p in rows
        if p.is_public
    ]


@router.get(
    "/subscription",
    response_model=list[SubscriptionOut],
    dependencies=[Depends(RequirePermission(Permission.BILLING_READ))],
    summary="Current subscriptions",
)
async def get_subscriptions(db: DbSession, org_id: OrgId) -> list[SubscriptionOut]:
    rows = list(
        (await db.execute(select(Subscription).where(Subscription.org_id == org_id)))
        .scalars()
        .all()
    )
    svc = BillingService(db)
    out: list[SubscriptionOut] = []
    for s in rows:
        plan = await db.get(Plan, s.plan_code)
        estimate = None
        if plan:
            priced = await svc.price_site(
                plan,
                channels=s.quantity_channels,
                ai_channels=s.quantity_ai,
                storage_gb=s.storage_gb,
                term=s.term,
            )
            estimate = rupees(priced["taxable_paise"])
        out.append(
            SubscriptionOut(
                id=s.id,
                org_id=s.org_id,
                site_id=s.site_id,
                plan_code=s.plan_code,
                plan_name=plan.name if plan else None,
                term=s.term,
                status=s.status,
                current_period_start=s.current_period_start,
                current_period_end=s.current_period_end,
                quantity_channels=s.quantity_channels,
                quantity_ai=s.quantity_ai,
                storage_gb=s.storage_gb,
                addons=s.addons or [],
                trial_ends_at=s.trial_ends_at,
                cancel_at=s.cancel_at,
                grace_until=s.grace_until,
                estimated_next_invoice_rupees=estimate,
            )
        )
    return out


@router.post(
    "/subscription/{subscription_id}/preview",
    response_model=SubscriptionPreview,
    dependencies=[Depends(RequirePermission(Permission.BILLING_READ))],
    summary="Preview a plan change before committing",
)
async def preview_change(
    subscription_id: uuid.UUID, payload: SubscriptionChange, db: DbSession, org_id: OrgId
) -> SubscriptionPreview:
    """Always shown before a plan change. No surprise invoices, ever."""
    sub = await db.get(Subscription, subscription_id)
    if not sub or sub.org_id != org_id:
        raise NotFound("Subscription not found.")
    if not payload.plan_code:
        raise ValidationFailed("Specify the plan you want to move to.")
    try:
        result = await BillingService(db).preview_change(
            subscription_id, payload.plan_code, payload.term
        )
    except ValueError as exc:
        raise ValidationFailed(str(exc)) from exc
    return SubscriptionPreview(**result)


@router.patch(
    "/subscription/{subscription_id}",
    response_model=SubscriptionOut,
    dependencies=[Depends(RequirePermission(Permission.BILLING_MANAGE))],
    summary="Change a subscription",
)
async def change_subscription(
    subscription_id: uuid.UUID,
    payload: SubscriptionChange,
    db: DbSession,
    org_id: OrgId,
    user: CurrentUserDep,
) -> SubscriptionOut:
    sub = await db.get(Subscription, subscription_id)
    if not sub or sub.org_id != org_id:
        raise NotFound("Subscription not found.")

    changes: dict[str, Any] = {}
    if payload.plan_code:
        if not await db.get(Plan, payload.plan_code):
            raise ValidationFailed(f"Unknown plan '{payload.plan_code}'.")
        changes["plan_code"] = payload.plan_code
        sub.plan_code = payload.plan_code
    if payload.term:
        changes["term"] = payload.term
        sub.term = payload.term
    if payload.cancel_at_period_end is not None:
        sub.cancel_at = sub.current_period_end if payload.cancel_at_period_end else None
        changes["cancel_at_period_end"] = payload.cancel_at_period_end

    await AuditService(db).record(
        AuditAction.SUBSCRIPTION_CHANGED,
        org_id=org_id,
        actor_id=user.id,
        resource_type="subscription",
        resource_id=subscription_id,
        meta=changes,
    )
    await db.flush()

    plan = await db.get(Plan, sub.plan_code)
    return SubscriptionOut(
        id=sub.id,
        org_id=sub.org_id,
        site_id=sub.site_id,
        plan_code=sub.plan_code,
        plan_name=plan.name if plan else None,
        term=sub.term,
        status=sub.status,
        current_period_start=sub.current_period_start,
        current_period_end=sub.current_period_end,
        quantity_channels=sub.quantity_channels,
        quantity_ai=sub.quantity_ai,
        storage_gb=sub.storage_gb,
        addons=sub.addons or [],
        trial_ends_at=sub.trial_ends_at,
        cancel_at=sub.cancel_at,
    )


@router.get(
    "/usage",
    response_model=UsageOut,
    dependencies=[Depends(RequirePermission(Permission.BILLING_READ))],
    summary="Metered usage for the current period",
)
async def get_usage(db: DbSession, org_id: OrgId) -> UsageOut:
    today = datetime.now(UTC).date()
    start = today.replace(day=1)
    rows = list(
        (
            await db.execute(
                select(UsageSnapshot).where(
                    and_(
                        UsageSnapshot.org_id == org_id,
                        UsageSnapshot.captured_on >= start,
                    )
                )
            )
        )
        .scalars()
        .all()
    )
    if not rows:
        rows = await BillingService(db).capture_usage(org_id, today)

    latest_day = max((r.captured_on for r in rows), default=today)
    latest = [r for r in rows if r.captured_on == latest_day]
    estimate = await BillingService(db).estimate_org_monthly(org_id)

    return UsageOut(
        period_start=start,
        period_end=today,
        channels_connected=sum(r.channels_connected for r in latest),
        channels_ai=sum(r.channels_ai for r in latest),
        storage_gb=sum(r.storage_gb for r in latest),
        api_calls=sum(r.api_calls for r in rows),
        nl_searches=sum(r.nl_searches for r in rows),
        copilot_msgs=sum(r.copilot_msgs for r in rows),
        events_generated=sum(r.events_generated for r in rows),
        estimated_cost_rupees=estimate["total_rupees"],
    )


@router.get(
    "/estimate",
    response_model=GSTBreakdown,
    dependencies=[Depends(RequirePermission(Permission.BILLING_READ))],
    summary="Estimated next invoice with the GST split",
)
async def estimate(db: DbSession, org_id: OrgId) -> GSTBreakdown:
    result = await BillingService(db).estimate_org_monthly(org_id)
    gst = result["gst"]
    return GSTBreakdown(
        taxable_rupees=rupees(gst.taxable_paise),
        gst_rate=gst.rate,
        is_interstate=gst.is_interstate,
        cgst_rupees=rupees(gst.cgst_paise),
        sgst_rupees=rupees(gst.sgst_paise),
        igst_rupees=rupees(gst.igst_paise),
        total_tax_rupees=rupees(gst.total_tax_paise),
        place_of_supply=result["place_of_supply"],
        supplier_state=settings.SUPPLIER_STATE,
        explanation=gst.explanation,
    )


# --------------------------------------------------------------- invoices
@router.get(
    "/invoices",
    response_model=list[InvoiceOut],
    dependencies=[Depends(RequirePermission(Permission.BILLING_READ))],
    summary="List invoices",
)
async def list_invoices(
    db: DbSession,
    org_id: OrgId,
    limit: Annotated[int, Query(ge=1, le=100)] = 24,
) -> list[InvoiceOut]:
    rows = list(
        (
            await db.execute(
                select(Invoice)
                .where(Invoice.org_id == org_id)
                .order_by(desc(Invoice.issue_date))
                .limit(limit)
            )
        )
        .scalars()
        .all()
    )
    return [await _invoice_out(db, i) for i in rows]


@router.post(
    "/invoices/generate",
    response_model=InvoiceOut,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(RequirePermission(Permission.BILLING_MANAGE))],
    summary="Generate an invoice for the current period",
)
async def generate_invoice(db: DbSession, org_id: OrgId, user: CurrentUserDep) -> InvoiceOut:
    """Produces a GST-compliant tax invoice: CGST+SGST for intra-state supply,
    IGST for inter-state, determined from the recipient's place of supply."""
    try:
        inv = await BillingService(db).generate_invoice(org_id)
    except ValueError as exc:
        raise ValidationFailed(str(exc)) from exc
    await AuditService(db).record(
        AuditAction.INVOICE_ISSUED,
        org_id=org_id,
        actor_id=user.id,
        resource_type="invoice",
        resource_id=inv.id,
        meta={"number": inv.invoice_number, "total_rupees": rupees(inv.total_paise)},
    )
    return await _invoice_out(db, inv)


@router.get(
    "/invoices/{invoice_id}",
    response_model=InvoiceOut,
    dependencies=[Depends(RequirePermission(Permission.BILLING_READ))],
    summary="Get an invoice",
)
async def get_invoice(invoice_id: uuid.UUID, db: DbSession, org_id: OrgId) -> InvoiceOut:
    inv = await db.get(Invoice, invoice_id)
    if not inv or inv.org_id != org_id:
        raise NotFound("Invoice not found.")
    return await _invoice_out(db, inv)


async def _invoice_out(db: DbSession, inv: Invoice) -> InvoiceOut:
    from app.models.billing import InvoiceLine

    lines = list(
        (
            await db.execute(
                select(InvoiceLine)
                .where(InvoiceLine.invoice_id == inv.id)
                .order_by(InvoiceLine.line_no)
            )
        )
        .scalars()
        .all()
    )
    return InvoiceOut(
        id=inv.id,
        invoice_number=inv.invoice_number,
        financial_year=inv.financial_year,
        issue_date=inv.issue_date,
        due_date=inv.due_date,
        period_start=inv.period_start,
        period_end=inv.period_end,
        supplier_gstin=inv.supplier_gstin,
        recipient_gstin=inv.recipient_gstin,
        recipient_name=inv.recipient_name,
        recipient_address=inv.recipient_address or {},
        place_of_supply=inv.place_of_supply,
        is_interstate=inv.is_interstate,
        reverse_charge=inv.reverse_charge,
        sac_code=inv.sac_code,
        subtotal_rupees=rupees(inv.subtotal_paise),
        discount_rupees=rupees(inv.discount_paise),
        taxable_rupees=rupees(inv.taxable_paise),
        cgst_rupees=rupees(inv.cgst_paise),
        sgst_rupees=rupees(inv.sgst_paise),
        igst_rupees=rupees(inv.igst_paise),
        total_rupees=rupees(inv.total_paise),
        tds_rupees=rupees(inv.tds_paise),
        amount_paid_rupees=rupees(inv.amount_paid_paise),
        balance_rupees=rupees(inv.total_paise - inv.amount_paid_paise),
        status=inv.status,
        irn=inv.irn,
        lines=[
            InvoiceLineOut(
                line_no=l.line_no,
                description=l.description,
                sac_code=l.sac_code,
                quantity=l.quantity,
                unit=l.unit,
                unit_price_rupees=rupees(l.unit_price_paise),
                amount_rupees=rupees(l.amount_paise),
                gst_rate=l.gst_rate,
            )
            for l in lines
        ],
        created_at=inv.created_at,
    )


# --------------------------------------------------------------- payments
@router.get("/payment-providers", summary="Configured payment gateways")
async def payment_providers() -> dict[str, Any]:
    """Provider-agnostic by design: Razorpay, Cashfree and PayU sit behind one
    interface, so switching gateways is a configuration change."""
    return {"active": settings.PAYMENT_PROVIDER, "providers": available_providers()}


@router.post(
    "/payments/intent",
    response_model=PaymentIntentOut,
    dependencies=[Depends(RequirePermission(Permission.BILLING_MANAGE))],
    summary="Create a payment intent",
)
async def create_payment_intent(
    payload: PaymentIntentRequest, db: DbSession, org_id: OrgId, user: CurrentUserDep
) -> PaymentIntentOut:
    org = await db.get(Organization, org_id)
    amount_paise = 0
    invoice = None

    if payload.invoice_id:
        invoice = await db.get(Invoice, payload.invoice_id)
        if not invoice or invoice.org_id != org_id:
            raise NotFound("Invoice not found.")
        amount_paise = invoice.total_paise - invoice.amount_paid_paise
        if amount_paise <= 0:
            raise Conflict("This invoice is already settled.")
    elif payload.amount_rupees:
        amount_paise = paise(payload.amount_rupees)
    else:
        raise ValidationFailed("Provide either an invoice_id or an amount.")

    provider = get_payment_provider()
    order = await provider.create_order(
        OrderRequest(
            amount_paise=amount_paise,
            receipt=invoice.invoice_number if invoice else f"adhoc_{uuid.uuid4().hex[:10]}",
            notes={"org_id": str(org_id), "note": "SentriX AI subscription"},
            customer_name=org.legal_name if org else None,
            customer_email=user.email,
            customer_phone=user.phone,
            return_url=payload.return_url,
            method=payload.method,
        )
    )

    payment = Payment(
        org_id=org_id,
        invoice_id=invoice.id if invoice else None,
        amount_paise=amount_paise,
        method=payload.method,
        provider=order.provider,
        provider_order_id=order.order_id,
        status=PaymentStatus.PENDING,
    )
    db.add(payment)
    await db.flush()

    return PaymentIntentOut(
        payment_id=payment.id,
        provider=order.provider,
        provider_order_id=order.order_id,
        amount_rupees=rupees(amount_paise),
        checkout_url=order.checkout_url,
        upi_intent_url=order.upi_intent_url,
        qr_code_data=order.qr_code_data,
        expires_at=order.expires_at,
        provider_params=order.params,
    )


@router.post(
    "/payments/verify",
    response_model=PaymentOut,
    dependencies=[Depends(RequirePermission(Permission.BILLING_MANAGE))],
    summary="Verify a completed payment",
)
async def verify_payment(
    payload: PaymentVerifyRequest, db: DbSession, org_id: OrgId, user: CurrentUserDep
) -> PaymentOut:
    payment = await db.get(Payment, payload.payment_id)
    if not payment or payment.org_id != org_id:
        raise NotFound("Payment not found.")

    provider = get_payment_provider(payment.provider)
    result = await provider.verify_payment(
        payload.provider_order_id or payment.provider_order_id or "",
        payload.provider_payment_id,
        payload.provider_signature,
    )

    payment.provider_payment_id = payload.provider_payment_id
    payment.provider_signature = payload.provider_signature
    payment.provider_payload = result.raw
    payment.status = PaymentStatus.SUCCEEDED if result.verified else PaymentStatus.FAILED
    payment.failure_reason = result.failure_reason
    if result.verified:
        payment.paid_at = datetime.now(UTC)
        if payment.invoice_id and (inv := await db.get(Invoice, payment.invoice_id)):
            inv.amount_paid_paise += payment.amount_paise
            inv.status = (
                InvoiceStatus.PAID
                if inv.amount_paid_paise >= inv.total_paise
                else InvoiceStatus.PARTIALLY_PAID
            )
            for sub in (
                (
                    await db.execute(
                        select(Subscription).where(
                            and_(
                                Subscription.org_id == org_id,
                                Subscription.status.in_(
                                    [SubscriptionStatus.PAST_DUE, SubscriptionStatus.GRACE]
                                ),
                            )
                        )
                    )
                )
                .scalars()
                .all()
            ):
                sub.status = SubscriptionStatus.ACTIVE
                sub.grace_until = None

    await AuditService(db).record(
        AuditAction.PAYMENT_SUCCEEDED if result.verified else AuditAction.PAYMENT_FAILED,
        org_id=org_id,
        actor_id=user.id,
        resource_type="payment",
        resource_id=payment.id,
        meta={"amount_rupees": rupees(payment.amount_paise), "provider": payment.provider},
    )
    await db.flush()
    return PaymentOut(
        id=payment.id,
        invoice_id=payment.invoice_id,
        amount_rupees=rupees(payment.amount_paise),
        currency=payment.currency,
        method=payment.method,
        provider=payment.provider,
        status=payment.status,
        failure_reason=payment.failure_reason,
        attempt_no=payment.attempt_no,
        paid_at=payment.paid_at,
        created_at=payment.created_at,
    )


@router.post(
    "/mandates",
    response_model=MandateOut,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(RequirePermission(Permission.BILLING_MANAGE))],
    summary="Create a UPI AutoPay or NACH mandate",
)
async def create_mandate(
    payload: MandateCreateRequest, db: DbSession, org_id: OrgId, user: CurrentUserDep
) -> MandateOut:
    """UPI AutoPay is the lowest-friction recurring rail in India and carries
    near-zero MDR. RBI requires a pre-debit notification 24h before each
    charge, which the billing worker sends automatically."""
    provider = get_payment_provider()
    if payload.method == "upi_autopay" and not provider.supports_upi_autopay:
        raise ValidationFailed(
            f"The configured provider ({provider.name}) does not support UPI AutoPay."
        )

    result = await provider.create_mandate(
        MandateRequest(
            max_amount_paise=paise(payload.max_amount_rupees),
            method=payload.method,
            payer_vpa=payload.payer_vpa,
            customer_email=user.email,
            customer_phone=user.phone,
            valid_until=payload.valid_until,
        )
    )
    mandate = PaymentMandate(
        org_id=org_id,
        provider=result.provider,
        provider_mandate_id=result.mandate_id,
        method=payload.method,
        max_amount_paise=paise(payload.max_amount_rupees),
        status=result.status,
        payer_vpa=result.payer_vpa,
        valid_from=result.valid_from or date.today(),
        valid_until=payload.valid_until,
    )
    db.add(mandate)
    await db.flush()

    await AuditService(db).record(
        AuditAction.MANDATE_CREATED,
        org_id=org_id,
        actor_id=user.id,
        resource_type="mandate",
        resource_id=mandate.id,
        meta={"method": payload.method, "ceiling_rupees": payload.max_amount_rupees},
    )
    return MandateOut(
        id=mandate.id,
        provider=mandate.provider,
        provider_mandate_id=mandate.provider_mandate_id,
        method=mandate.method,
        max_amount_rupees=payload.max_amount_rupees,
        status=mandate.status,
        payer_vpa=mandate.payer_vpa,
        valid_from=mandate.valid_from,
        valid_until=mandate.valid_until,
        approval_url=result.approval_url,
    )


@router.post("/webhooks/{provider_name}", summary="Payment gateway webhook")
async def payment_webhook(
    provider_name: str,
    request: Request,
    db: DbSession,
    x_signature: Annotated[str | None, Header(alias="X-Razorpay-Signature")] = None,
    x_webhook_signature: Annotated[str | None, Header(alias="x-webhook-signature")] = None,
) -> dict[str, str]:
    """Unauthenticated by design — authenticity comes from the HMAC signature,
    which is verified per provider before anything is processed."""
    body = await request.body()
    signature = x_signature or x_webhook_signature or ""
    provider = get_payment_provider(provider_name)

    if not provider.verify_webhook(body, signature):
        log.warning("webhook_signature_invalid", provider=provider_name)
        return {"status": "rejected", "reason": "invalid_signature"}

    import json

    try:
        payload = json.loads(body)
    except Exception:
        return {"status": "rejected", "reason": "malformed_payload"}

    event_type, _ = provider.parse_webhook_event(payload)
    log.info("payment_webhook", provider=provider_name, event=event_type)
    return {"status": "accepted", "event": event_type}


@router.post(
    "/dunning/run",
    response_model=dict,
    dependencies=[Depends(RequirePermission(Permission.BILLING_MANAGE))],
    summary="Apply the dunning policy",
)
async def run_dunning(db: DbSession, org_id: OrgId) -> dict[str, Any]:
    """Grace period, then feature degradation — never data destruction.

    Suspension disables AI analytics and cloud upload. It never deletes
    footage and never stops the customer's own local recording. That is a
    contractual commitment, not a configurable option.
    """
    return await BillingService(db).enforce_dunning(org_id)
