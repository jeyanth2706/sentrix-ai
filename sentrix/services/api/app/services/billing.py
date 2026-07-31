"""Billing engine: two-meter pricing, GST computation, invoice generation.

Pricing model
-------------
Per-camera pricing at Western rates kills Indian conversion. We decouple:

  * **Site fee**       — per site, tiered by connected-channel band. Near-zero
                         marginal cost to us (metadata telemetry only).
  * **AI channel fee** — only cameras with a Skill enabled. In practice 20–35%
                         of cameras: entrance, till, strong room, loading bay.

A 32-camera jeweller pays ₹1,999 + 8 extra channels x ₹39 + 4 extra AI x ₹549
= ₹4,507/month (≈₹141/camera) instead of ₹14,368 under flat per-camera pricing.
AI-channel count then grows organically — the built-in expansion motor.

Money is integer paise everywhere. Never floats for currency.
"""

from __future__ import annotations

import uuid
from calendar import monthrange
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from sqlalchemy import and_, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.logging import get_logger
from app.models.billing import (
    Invoice,
    InvoiceLine,
    Plan,
    Subscription,
    UsageSnapshot,
)
from app.models.device import Channel
from app.models.enums import InvoiceStatus, PlanCode, SubscriptionStatus
from app.models.tenancy import Organization, Site
from app.schemas.common import state_from_gstin

log = get_logger(__name__)

SAC_SAAS = "998434"  # on-line information and database access services
SAC_LICENSE = "997331"  # licensing services for right to use software


def paise(rupees: float | Decimal) -> int:
    """Convert rupees to paise with banker-safe rounding."""
    return int((Decimal(str(rupees)) * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def rupees(p: int) -> float:
    return round(p / 100, 2)


@dataclass(slots=True)
class GSTResult:
    taxable_paise: int
    cgst_paise: int
    sgst_paise: int
    igst_paise: int
    total_tax_paise: int
    total_paise: int
    is_interstate: bool
    rate: float
    explanation: str


class GSTCalculator:
    """CGST+SGST for intra-state supply, IGST for inter-state.

    Determined by comparing the recipient's place of supply against the
    supplier's state — the detail most SaaS billing systems get wrong.
    """

    def __init__(
        self,
        supplier_state: str | None = None,
        rate: float | None = None,
    ) -> None:
        self.supplier_state = (supplier_state or settings.SUPPLIER_STATE).upper()
        self.rate = rate if rate is not None else settings.GST_RATE

    def compute(
        self,
        taxable_paise: int,
        place_of_supply: str,
        *,
        is_sez: bool = False,
        is_export: bool = False,
        reverse_charge: bool = False,
    ) -> GSTResult:
        pos = (place_of_supply or self.supplier_state).upper()

        if is_export or is_sez:
            return GSTResult(
                taxable_paise,
                0,
                0,
                0,
                0,
                taxable_paise,
                False,
                0.0,
                "Zero-rated supply "
                f"({'export of service' if is_export else 'supply to SEZ'}); "
                "no GST charged.",
            )

        if reverse_charge:
            return GSTResult(
                taxable_paise,
                0,
                0,
                0,
                0,
                taxable_paise,
                pos != self.supplier_state,
                self.rate,
                "Tax payable by the recipient under reverse charge; "
                "no GST collected by the supplier.",
            )

        interstate = pos != self.supplier_state
        total_tax = int(
            (Decimal(taxable_paise) * Decimal(str(self.rate)) / 100).quantize(
                Decimal("1"), rounding=ROUND_HALF_UP
            )
        )

        if interstate:
            return GSTResult(
                taxable_paise,
                0,
                0,
                total_tax,
                total_tax,
                taxable_paise + total_tax,
                True,
                self.rate,
                f"Inter-state supply ({self.supplier_state} → {pos}): IGST @ {self.rate}%.",
            )

        # Split, assigning any odd paise to CGST so the halves reconcile.
        cgst = total_tax // 2
        sgst = total_tax - cgst
        return GSTResult(
            taxable_paise,
            cgst,
            sgst,
            0,
            total_tax,
            taxable_paise + total_tax,
            False,
            self.rate,
            f"Intra-state supply (both parties in {pos}): "
            f"CGST @ {self.rate / 2}% + SGST @ {self.rate / 2}%.",
        )


class BillingService:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db
        self.gst = GSTCalculator()

    # -------------------------------------------------------------- metering
    async def capture_usage(self, org_id: uuid.UUID, on: date | None = None) -> list[UsageSnapshot]:
        """Immutable daily meter reading per site. Basis for invoicing."""
        on = on or datetime.now(UTC).date()
        sites = list(
            (
                await self.db.execute(
                    select(Site).where(and_(Site.org_id == org_id, Site.deleted_at.is_(None)))
                )
            )
            .scalars()
            .all()
        )
        out: list[UsageSnapshot] = []
        for site in sites:
            connected = int(
                (
                    await self.db.execute(
                        select(func.count(Channel.id)).where(
                            and_(Channel.site_id == site.id, Channel.deleted_at.is_(None))
                        )
                    )
                ).scalar_one()
                or 0
            )
            ai = int(
                (
                    await self.db.execute(
                        select(func.count(Channel.id)).where(
                            and_(
                                Channel.site_id == site.id,
                                Channel.deleted_at.is_(None),
                                Channel.ai_enabled.is_(True),
                            )
                        )
                    )
                ).scalar_one()
                or 0
            )
            existing = (
                await self.db.execute(
                    select(UsageSnapshot).where(
                        and_(
                            UsageSnapshot.org_id == org_id,
                            UsageSnapshot.site_id == site.id,
                            UsageSnapshot.captured_on == on,
                        )
                    )
                )
            ).scalar_one_or_none()
            if existing:
                existing.channels_connected = connected
                existing.channels_ai = ai
                out.append(existing)
            else:
                snap = UsageSnapshot(
                    org_id=org_id,
                    site_id=site.id,
                    captured_on=on,
                    channels_connected=connected,
                    channels_ai=ai,
                )
                self.db.add(snap)
                out.append(snap)
        await self.db.flush()
        return out

    # --------------------------------------------------------------- pricing
    async def price_site(
        self,
        plan: Plan,
        *,
        channels: int,
        ai_channels: int,
        storage_gb: float = 0,
        addons_paise: int = 0,
        term: str = "monthly",
    ) -> dict[str, Any]:
        """Compute one site's recurring charge. Returns itemised lines."""
        lines: list[dict[str, Any]] = []

        if plan.site_fee_paise:
            lines.append(
                {
                    "description": f"{plan.name} platform — site subscription",
                    "quantity": 1,
                    "unit": "site",
                    "unit_price_paise": plan.site_fee_paise,
                    "amount_paise": plan.site_fee_paise,
                    "sac_code": SAC_SAAS,
                }
            )

        extra_ch = max(0, channels - plan.included_channels)
        if extra_ch and plan.extra_channel_paise:
            amt = extra_ch * plan.extra_channel_paise
            lines.append(
                {
                    "description": (
                        f"Additional connected channels ({extra_ch} beyond "
                        f"{plan.included_channels} included)"
                    ),
                    "quantity": extra_ch,
                    "unit": "channel",
                    "unit_price_paise": plan.extra_channel_paise,
                    "amount_paise": amt,
                    "sac_code": SAC_SAAS,
                }
            )

        extra_ai = max(0, ai_channels - plan.included_ai)
        if extra_ai and plan.ai_channel_paise:
            amt = extra_ai * plan.ai_channel_paise
            lines.append(
                {
                    "description": (f"AI channels ({extra_ai} beyond {plan.included_ai} included)"),
                    "quantity": extra_ai,
                    "unit": "ai_channel",
                    "unit_price_paise": plan.ai_channel_paise,
                    "amount_paise": amt,
                    "sac_code": SAC_SAAS,
                }
            )

        if storage_gb and plan.storage_gb_paise:
            gb = int(storage_gb)
            amt = gb * plan.storage_gb_paise
            if amt:
                lines.append(
                    {
                        "description": f"Cloud storage ({gb} GB)",
                        "quantity": gb,
                        "unit": "GB",
                        "unit_price_paise": plan.storage_gb_paise,
                        "amount_paise": amt,
                        "sac_code": SAC_SAAS,
                    }
                )

        if addons_paise:
            lines.append(
                {
                    "description": "Premium modules and add-ons",
                    "quantity": 1,
                    "unit": "bundle",
                    "unit_price_paise": addons_paise,
                    "amount_paise": addons_paise,
                    "sac_code": SAC_SAAS,
                }
            )

        subtotal = sum(int(l["amount_paise"]) for l in lines)

        discount = 0
        if term == "annual":
            subtotal *= 12
            for l in lines:
                l["quantity"] = float(l["quantity"]) * 12
                l["amount_paise"] = int(l["amount_paise"]) * 12
            discount = int(subtotal * Decimal(str(plan.annual_discount_pct)) / 100)

        return {
            "lines": lines,
            "subtotal_paise": subtotal,
            "discount_paise": discount,
            "taxable_paise": subtotal - discount,
        }

    async def estimate_org_monthly(self, org_id: uuid.UUID) -> dict[str, Any]:
        """Full-org estimate across every site's subscription."""
        subs = list(
            (
                await self.db.execute(
                    select(Subscription).where(
                        and_(
                            Subscription.org_id == org_id,
                            Subscription.status.in_(
                                [
                                    SubscriptionStatus.ACTIVE,
                                    SubscriptionStatus.TRIALING,
                                    SubscriptionStatus.GRACE,
                                ]
                            ),
                        )
                    )
                )
            )
            .scalars()
            .all()
        )
        total_taxable = 0
        all_lines: list[dict[str, Any]] = []
        for sub in subs:
            plan = await self.db.get(Plan, sub.plan_code)
            if not plan:
                continue
            priced = await self.price_site(
                plan,
                channels=sub.quantity_channels,
                ai_channels=sub.quantity_ai,
                storage_gb=sub.storage_gb,
                term=sub.term,
            )
            for l in priced["lines"]:
                l["site_id"] = str(sub.site_id) if sub.site_id else None
            all_lines.extend(priced["lines"])
            total_taxable += priced["taxable_paise"]

        org = await self.db.get(Organization, org_id)
        pos = (
            (org.billing_state if org else None)
            or state_from_gstin(org.gstin if org else None)
            or settings.SUPPLIER_STATE
        )
        gst = self.gst.compute(total_taxable, pos)

        return {
            "lines": all_lines,
            "taxable_paise": total_taxable,
            "gst": gst,
            "total_paise": gst.total_paise,
            "total_rupees": rupees(gst.total_paise),
            "place_of_supply": pos,
        }

    # ------------------------------------------------------------- invoicing
    @staticmethod
    def financial_year(on: date) -> str:
        """Indian FY runs April–March."""
        return (
            f"{on.year}-{str(on.year + 1)[2:]}"
            if on.month >= 4
            else f"{on.year - 1}-{str(on.year)[2:]}"
        )

    async def next_invoice_number(self, fy: str) -> str:
        count = int(
            (
                await self.db.execute(
                    select(func.count(Invoice.id)).where(Invoice.financial_year == fy)
                )
            ).scalar_one()
            or 0
        )
        return f"SNX/{fy}/{count + 1:06d}"

    async def generate_invoice(
        self,
        org_id: uuid.UUID,
        *,
        period_start: date | None = None,
        period_end: date | None = None,
        issue_date: date | None = None,
        payment_terms_days: int = 7,
    ) -> Invoice:
        org = await self.db.get(Organization, org_id)
        if not org:
            raise ValueError("Organisation not found")

        issue = issue_date or datetime.now(UTC).date()
        if not period_start:
            period_start = issue.replace(day=1)
        if not period_end:
            period_end = issue.replace(day=monthrange(issue.year, issue.month)[1])

        estimate = await self.estimate_org_monthly(org_id)
        gst: GSTResult = estimate["gst"]
        fy = self.financial_year(issue)

        inv = Invoice(
            org_id=org_id,
            invoice_number=await self.next_invoice_number(fy),
            financial_year=fy,
            issue_date=issue,
            due_date=issue + timedelta(days=payment_terms_days),
            period_start=period_start,
            period_end=period_end,
            supplier_gstin=settings.SUPPLIER_GSTIN,
            recipient_gstin=org.gstin,
            recipient_name=org.legal_name,
            recipient_address=org.billing_address or {},
            place_of_supply=estimate["place_of_supply"],
            is_interstate=gst.is_interstate,
            sac_code=SAC_SAAS,
            subtotal_paise=estimate["taxable_paise"],
            discount_paise=0,
            taxable_paise=gst.taxable_paise,
            cgst_paise=gst.cgst_paise,
            sgst_paise=gst.sgst_paise,
            igst_paise=gst.igst_paise,
            total_paise=gst.total_paise,
            status=InvoiceStatus.ISSUED,
        )
        self.db.add(inv)
        await self.db.flush()

        for i, l in enumerate(estimate["lines"], start=1):
            self.db.add(
                InvoiceLine(
                    invoice_id=inv.id,
                    line_no=i,
                    description=l["description"],
                    sac_code=l.get("sac_code", SAC_SAAS),
                    quantity=float(l["quantity"]),
                    unit=l["unit"],
                    unit_price_paise=int(l["unit_price_paise"]),
                    amount_paise=int(l["amount_paise"]),
                    gst_rate=self.gst.rate,
                    site_id=uuid.UUID(l["site_id"]) if l.get("site_id") else None,
                )
            )
        await self.db.flush()
        log.info(
            "invoice_generated",
            org_id=str(org_id),
            invoice=inv.invoice_number,
            total=rupees(inv.total_paise),
        )
        return inv

    # ---------------------------------------------------------- subscription
    async def preview_change(
        self, subscription_id: uuid.UUID, new_plan_code: str, new_term: str | None = None
    ) -> dict[str, Any]:
        """Always shown before a plan change. No surprise invoices."""
        sub = await self.db.get(Subscription, subscription_id)
        if not sub:
            raise ValueError("Subscription not found")
        old_plan = await self.db.get(Plan, sub.plan_code)
        new_plan = await self.db.get(Plan, new_plan_code)
        if not old_plan or not new_plan:
            raise ValueError("Plan not found")

        now = datetime.now(UTC)
        period_days = max(1, (sub.current_period_end - sub.current_period_start).days)
        remaining = max(0, (sub.current_period_end - now).days)
        frac = remaining / period_days

        old_priced = await self.price_site(
            old_plan,
            channels=sub.quantity_channels,
            ai_channels=sub.quantity_ai,
            storage_gb=sub.storage_gb,
            term=sub.term,
        )
        new_priced = await self.price_site(
            new_plan,
            channels=sub.quantity_channels,
            ai_channels=sub.quantity_ai,
            storage_gb=sub.storage_gb,
            term=new_term or sub.term,
        )

        credit = int(old_priced["taxable_paise"] * frac)
        charge = int(new_priced["taxable_paise"] * frac)
        immediate = max(0, charge - credit)

        lines = []
        if credit:
            lines.append(
                {
                    "description": f"Unused time on {old_plan.name} ({remaining} days)",
                    "amount_rupees": rupees(credit),
                    "is_credit": True,
                }
            )
        if charge:
            lines.append(
                {
                    "description": f"{new_plan.name} for the remainder of this period "
                    f"({remaining} days)",
                    "amount_rupees": rupees(charge),
                    "is_credit": False,
                }
            )

        return {
            "current_plan": old_plan.name,
            "new_plan": new_plan.name,
            "proration_lines": lines,
            "immediate_charge_rupees": rupees(immediate),
            "next_invoice_rupees": rupees(new_priced["taxable_paise"]),
            "next_invoice_date": sub.current_period_end.date(),
            "effective_from": now,
        }

    async def sync_subscription_quantities(self, site_id: uuid.UUID) -> Subscription | None:
        """Keep the billing meters honest as cameras and skills change."""
        sub = (
            await self.db.execute(select(Subscription).where(Subscription.site_id == site_id))
        ).scalar_one_or_none()
        if not sub:
            return None
        sub.quantity_channels = int(
            (
                await self.db.execute(
                    select(func.count(Channel.id)).where(
                        and_(Channel.site_id == site_id, Channel.deleted_at.is_(None))
                    )
                )
            ).scalar_one()
            or 0
        )
        sub.quantity_ai = int(
            (
                await self.db.execute(
                    select(func.count(Channel.id)).where(
                        and_(
                            Channel.site_id == site_id,
                            Channel.deleted_at.is_(None),
                            Channel.ai_enabled.is_(True),
                        )
                    )
                )
            ).scalar_one()
            or 0
        )
        await self.db.flush()
        return sub

    async def enforce_dunning(self, org_id: uuid.UUID) -> dict[str, Any]:
        """Grace then feature degradation — never data destruction.

        Suspension disables AI and cloud upload. It never deletes footage and
        never stops the customer's own local recording. That is a contractual
        and ethical commitment, not a configuration option.
        """
        now = datetime.now(UTC)
        subs = list(
            (await self.db.execute(select(Subscription).where(Subscription.org_id == org_id)))
            .scalars()
            .all()
        )
        actions: list[str] = []
        for sub in subs:
            if sub.status == SubscriptionStatus.PAST_DUE and not sub.grace_until:
                sub.grace_until = now + timedelta(days=7)
                actions.append(f"Grace period opened until {sub.grace_until.date()}")
            elif (
                sub.status == SubscriptionStatus.PAST_DUE
                and sub.grace_until
                and now > sub.grace_until
            ):
                sub.status = SubscriptionStatus.SUSPENDED
                actions.append(
                    "AI analytics and cloud upload suspended. "
                    "Live view and local recording remain active; "
                    "no footage has been or will be deleted."
                )
        await self.db.flush()
        return {"org_id": str(org_id), "actions": actions}


DEFAULT_PLANS: list[dict[str, Any]] = [
    {
        "code": PlanCode.FREE,
        "name": "SentriX Free",
        "sort_order": 0,
        "site_fee_paise": 0,
        "included_channels": 4,
        "included_ai": 0,
        "ai_channel_paise": 0,
        "extra_channel_paise": 0,
        "storage_gb_paise": 0,
        "annual_discount_pct": 0.0,
        "description": (
            "Live view, health monitoring, offline and tamper alerts, recording-gap "
            "detection and storage forecasting for up to 4 cameras. Free forever."
        ),
        "features": {
            "live_view": True,
            "health_monitoring": True,
            "offline_alerts": True,
            "tamper_detection": True,
            "recording_gap_detection": True,
            "storage_forecast": True,
            "ai_search_hours": 24,
            "copilot_per_day": 5,
            "users": 2,
            "multi_site": False,
            "api": False,
        },
        "limits": {"sites": 1, "users": 2, "channels": 4, "ai_channels": 0},
    },
    {
        "code": PlanCode.STARTER,
        "name": "Starter",
        "sort_order": 1,
        "site_fee_paise": 79900,
        "included_channels": 8,
        "included_ai": 1,
        "ai_channel_paise": 59900,
        "extra_channel_paise": 4900,
        "storage_gb_paise": 1900,
        "annual_discount_pct": 16.67,
        "description": "For single-location shops and clinics.",
        "features": {
            "live_view": True,
            "health_monitoring": True,
            "core_skills": True,
            "ai_search_days": 7,
            "cloud_clips_days": 7,
            "copilot_per_day": 50,
            "users": 5,
            "dpdp_signage": True,
            "reports": "basic",
        },
        "limits": {"users": 5, "webhooks": 0},
    },
    {
        "code": PlanCode.BUSINESS,
        "name": "Business",
        "sort_order": 2,
        "site_fee_paise": 199900,
        "included_channels": 24,
        "included_ai": 3,
        "ai_channel_paise": 54900,
        "extra_channel_paise": 3900,
        "storage_gb_paise": 1500,
        "annual_discount_pct": 16.67,
        "description": "Multi-site retail, jewellery, schools and clinics.",
        "features": {
            "core_skills": True,
            "pro_skills": True,
            "ai_search_days": 30,
            "cloud_clips_days": 30,
            "copilot_per_day": 300,
            "users": 25,
            "multi_site": True,
            "api": "read",
            "webhooks": 3,
            "dpdp_signage": True,
            "reports": True,
            "sla": "99.9%",
        },
        "limits": {"users": 25, "webhooks": 3},
    },
    {
        "code": PlanCode.PROFESSIONAL,
        "name": "Professional",
        "sort_order": 3,
        "site_fee_paise": 499900,
        "included_channels": 64,
        "included_ai": 8,
        "ai_channel_paise": 44900,
        "extra_channel_paise": 2900,
        "storage_gb_paise": 1200,
        "annual_discount_pct": 16.67,
        "description": "Factories, hospitals, hotels and large campuses.",
        "features": {
            "core_skills": True,
            "pro_skills": True,
            "premium_addons": True,
            "ai_search_days": 90,
            "cloud_clips_days": 90,
            "copilot_per_day": 2000,
            "users": -1,
            "multi_site": True,
            "api": "full",
            "webhooks": 25,
            "reports": "custom",
            "sla": "99.9%",
            "priority_support": True,
        },
        "limits": {"users": -1, "webhooks": 25},
    },
    {
        "code": PlanCode.ENTERPRISE,
        "name": "Enterprise",
        "sort_order": 4,
        "site_fee_paise": 1499900,
        "included_channels": 200,
        "included_ai": 25,
        "ai_channel_paise": 37900,
        "extra_channel_paise": 1900,
        "storage_gb_paise": 900,
        "annual_discount_pct": 20.0,
        "is_public": False,
        "description": "White-label, SSO, sovereign deployment and a 99.95% SLA.",
        "features": {
            "everything": True,
            "white_label": True,
            "sso_saml": True,
            "scim": True,
            "api": "full",
            "webhooks": -1,
            "sovereign_deployment": True,
            "dedicated_csm": True,
            "sla": "99.95%",
            "custom_models": True,
        },
        "limits": {},
    },
]
