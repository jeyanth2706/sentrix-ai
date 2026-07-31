"""Dealer / System Integrator portal: fleet, AMC, tickets, commissions."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, status
from pydantic import Field
from sqlalchemy import and_, func, select

from app.api.deps import CurrentUserDep, DbSession, RequirePermission
from app.core.exceptions import Conflict, Forbidden, ValidationFailed
from app.core.logging import get_logger
from app.core.permissions import Permission
from app.models.device import Device, MaintenancePrediction
from app.models.enums import DeviceState, PartnerTier, Severity, TicketSource, TicketStatus
from app.models.partner import (
    AMCContract,
    Commission,
    DealRegistration,
    Ticket,
)
from app.models.tenancy import Organization, Partner, Site
from app.schemas.common import SentrixModel
from app.services.health import grade_for

log = get_logger(__name__)
router = APIRouter()

# Recurring margin, not one-time. This is the behavioural change we are buying:
# it converts a dealer's project business into an annuity and aligns them with
# customer retention rather than one-off installation revenue.
TIER_BENEFITS: dict[str, dict[str, Any]] = {
    PartnerTier.REGISTERED: {
        "commission_pct": 15.0,
        "min_channels": 0,
        "min_arr_rupees": 0,
        "benefits": [
            "Partner portal",
            "Installer app",
            "Deal registration",
            "AMC and ticketing tools",
        ],
    },
    PartnerTier.SILVER: {
        "commission_pct": 20.0,
        "min_channels": 250,
        "min_arr_rupees": 200000,
        "benefits": [
            "Everything in Registered",
            "Co-branded collateral",
            "Priority support",
            "Qualified leads",
        ],
    },
    PartnerTier.GOLD: {
        "commission_pct": 25.0,
        "min_channels": 1000,
        "min_arr_rupees": 1000000,
        "benefits": [
            "Everything in Silver",
            "White-label portal",
            "Marketing development funds",
            "Dedicated partner manager",
        ],
    },
    PartnerTier.ELITE: {
        "commission_pct": 30.0,
        "min_channels": 4000,
        "min_arr_rupees": 4000000,
        "benefits": [
            "Everything in Gold",
            "Branded mobile app",
            "Custom SLA",
            "Executive sponsor",
            "Roadmap input",
        ],
    },
}


class FleetSite(SentrixModel):
    site_id: uuid.UUID
    site_name: str
    org_name: str
    health_score: int | None = None
    grade: str | None = None
    devices_total: int = 0
    devices_offline: int = 0
    open_predictions: int = 0
    soonest_failure_days: float | None = None
    amc_expires: date | None = None


class FleetSummary(SentrixModel):
    partner_name: str
    tier: str
    commission_pct: float
    organizations: int = 0
    sites: int = 0
    devices_total: int = 0
    devices_offline: int = 0
    channels_ai: int = 0
    open_tickets: int = 0
    sla_breached: int = 0
    amc_expiring_30d: int = 0
    mrr_rupees: float = 0
    commission_mtd_rupees: float = 0
    attention: list[FleetSite] = Field(default_factory=list)


class TicketIn(SentrixModel):
    org_id: uuid.UUID
    site_id: uuid.UUID | None = None
    device_id: uuid.UUID | None = None
    title: str = Field(min_length=3, max_length=255)
    description: str | None = None
    priority: str = "medium"


class TicketOut(SentrixModel):
    id: uuid.UUID
    reference: str
    org_id: uuid.UUID
    site_id: uuid.UUID | None = None
    device_id: uuid.UUID | None = None
    title: str
    description: str | None = None
    priority: str
    status: str
    source: str
    sla_due_at: datetime | None = None
    is_sla_breached: bool = False
    first_response_at: datetime | None = None
    resolved_at: datetime | None = None
    created_at: datetime


class AMCIn(SentrixModel):
    org_id: uuid.UUID
    site_id: uuid.UUID | None = None
    contract_ref: str = Field(min_length=2, max_length=64)
    contract_type: str = "comprehensive"
    start_date: date
    end_date: date
    value_rupees: float | None = None
    visits_per_year: int = Field(default=4, ge=0, le=52)
    sla_response_hours: int = Field(default=24, ge=1, le=168)
    auto_renew: bool = False


class AMCOut(SentrixModel):
    id: uuid.UUID
    org_id: uuid.UUID
    site_id: uuid.UUID | None = None
    contract_ref: str
    contract_type: str
    start_date: date
    end_date: date
    days_to_expiry: int
    value_rupees: float | None = None
    visits_per_year: int
    visits_done: int
    next_visit_due: date | None = None
    sla_response_hours: int
    auto_renew: bool
    status: str


class DealIn(SentrixModel):
    prospect_name: str = Field(min_length=2, max_length=255)
    prospect_city: str | None = None
    prospect_contact: str | None = None
    est_channels: int | None = Field(default=None, ge=1)
    est_value_rupees: float | None = None
    notes: str | None = None


class DealOut(SentrixModel):
    id: uuid.UUID
    prospect_name: str
    prospect_city: str | None = None
    est_channels: int | None = None
    status: str
    protected_until: date
    days_remaining: int
    converted_org_id: uuid.UUID | None = None
    created_at: datetime


class CommissionOut(SentrixModel):
    period: date
    base_rupees: float
    rate_pct: float
    amount_rupees: float
    status: str
    org_id: uuid.UUID
    paid_at: datetime | None = None


async def _resolve_partner(db: DbSession, user: CurrentUserDep) -> Partner:
    if user.partner_id:
        p = await db.get(Partner, user.partner_id)
        if p:
            return p
    if user.org_id:
        org = await db.get(Organization, user.org_id)
        if org and org.partner_id:
            p = await db.get(Partner, org.partner_id)
            if p:
                return p
    raise Forbidden(
        "This endpoint is available to registered channel partners only. "
        "Apply at https://gridvane.in/partners"
    )


@router.get("/tiers", summary="Partner programme tiers and benefits")
async def tiers() -> dict[str, Any]:
    return {
        "principle": (
            "Recurring margin, not one-time. The dealer earns every month the "
            "customer pays, which turns a project business into an annuity and "
            "aligns the channel with retention."
        ),
        "protection": (
            "A registered deal is contractually off-limits to direct sales for "
            "120 days. Break that once and the channel stops trusting you."
        ),
        "tiers": [{"tier": k, **v} for k, v in TIER_BENEFITS.items()],
    }


@router.get(
    "/fleet",
    response_model=FleetSummary,
    dependencies=[Depends(RequirePermission(Permission.PARTNER_FLEET))],
    summary="Cross-customer fleet view",
)
async def fleet(db: DbSession, user: CurrentUserDep) -> FleetSummary:
    """Everything the dealer manages, ranked by what needs attention today."""
    partner = await _resolve_partner(db, user)

    orgs = list(
        (
            await db.execute(
                select(Organization).where(
                    and_(
                        Organization.partner_id == partner.id,
                        Organization.deleted_at.is_(None),
                    )
                )
            )
        )
        .scalars()
        .all()
    )
    org_ids = [o.id for o in orgs]
    org_names = {o.id: o.display_name for o in orgs}

    if not org_ids:
        return FleetSummary(
            partner_name=partner.display_name,
            tier=partner.tier,
            commission_pct=partner.commission_pct,
        )

    sites = list(
        (
            await db.execute(
                select(Site).where(and_(Site.org_id.in_(org_ids), Site.deleted_at.is_(None)))
            )
        )
        .scalars()
        .all()
    )

    attention: list[FleetSite] = []
    total_devices = total_offline = 0

    for s in sites:
        dtot = int(
            (
                await db.execute(
                    select(func.count(Device.id)).where(
                        and_(Device.site_id == s.id, Device.deleted_at.is_(None))
                    )
                )
            ).scalar_one()
            or 0
        )
        doff = int(
            (
                await db.execute(
                    select(func.count(Device.id)).where(
                        and_(
                            Device.site_id == s.id,
                            Device.deleted_at.is_(None),
                            Device.state.in_([DeviceState.OFFLINE, DeviceState.DEGRADED]),
                        )
                    )
                )
            ).scalar_one()
            or 0
        )
        preds = list(
            (
                await db.execute(
                    select(MaintenancePrediction).where(
                        and_(
                            MaintenancePrediction.site_id == s.id,
                            MaintenancePrediction.state == "open",
                        )
                    )
                )
            )
            .scalars()
            .all()
        )
        amc = (
            await db.execute(
                select(AMCContract).where(
                    and_(AMCContract.site_id == s.id, AMCContract.status == "active")
                )
            )
        ).scalar_one_or_none()

        total_devices += dtot
        total_offline += doff

        if doff or preds or (s.health_score is not None and s.health_score < 75):
            attention.append(
                FleetSite(
                    site_id=s.id,
                    site_name=s.name,
                    org_name=org_names.get(s.org_id, "—"),
                    health_score=s.health_score,
                    grade=grade_for(s.health_score) if s.health_score is not None else None,
                    devices_total=dtot,
                    devices_offline=doff,
                    open_predictions=len(preds),
                    soonest_failure_days=min(
                        (p.eta_days for p in preds if p.eta_days is not None), default=None
                    ),
                    amc_expires=amc.end_date if amc else None,
                )
            )

    attention.sort(key=lambda x: (-(x.devices_offline), x.health_score or 100))

    now = datetime.now(UTC)
    open_tickets = int(
        (
            await db.execute(
                select(func.count(Ticket.id)).where(
                    and_(
                        Ticket.partner_id == partner.id,
                        Ticket.status.notin_([TicketStatus.RESOLVED, TicketStatus.CLOSED]),
                    )
                )
            )
        ).scalar_one()
        or 0
    )
    breached = int(
        (
            await db.execute(
                select(func.count(Ticket.id)).where(
                    and_(
                        Ticket.partner_id == partner.id,
                        Ticket.sla_due_at < now,
                        Ticket.status.notin_([TicketStatus.RESOLVED, TicketStatus.CLOSED]),
                    )
                )
            )
        ).scalar_one()
        or 0
    )
    amc_expiring = int(
        (
            await db.execute(
                select(func.count(AMCContract.id)).where(
                    and_(
                        AMCContract.partner_id == partner.id,
                        AMCContract.status == "active",
                        AMCContract.end_date <= date.today() + timedelta(days=30),
                    )
                )
            )
        ).scalar_one()
        or 0
    )
    comm = (
        await db.execute(
            select(func.sum(Commission.amount_paise)).where(
                and_(
                    Commission.partner_id == partner.id,
                    Commission.period >= date.today().replace(day=1),
                )
            )
        )
    ).scalar_one() or 0

    ai_channels = sum(s.channels_ai for s in sites)

    return FleetSummary(
        partner_name=partner.display_name,
        tier=partner.tier,
        commission_pct=partner.commission_pct,
        organizations=len(orgs),
        sites=len(sites),
        devices_total=total_devices,
        devices_offline=total_offline,
        channels_ai=ai_channels,
        open_tickets=open_tickets,
        sla_breached=breached,
        amc_expiring_30d=amc_expiring,
        commission_mtd_rupees=round(comm / 100, 2),
        attention=attention[:25],
    )


# ---------------------------------------------------------------- tickets
@router.get(
    "/tickets",
    response_model=list[TicketOut],
    dependencies=[Depends(RequirePermission(Permission.TICKET_READ))],
    summary="List tickets",
)
async def list_tickets(
    db: DbSession,
    user: CurrentUserDep,
    status_filter: Annotated[str | None, Query(alias="status")] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> list[TicketOut]:
    partner = await _resolve_partner(db, user)
    stmt = select(Ticket).where(Ticket.partner_id == partner.id)
    if status_filter:
        stmt = stmt.where(Ticket.status == status_filter)
    rows = list(
        (await db.execute(stmt.order_by(Ticket.created_at.desc()).limit(limit))).scalars().all()
    )
    now = datetime.now(UTC)
    return [
        TicketOut(
            id=t.id,
            reference=t.reference,
            org_id=t.org_id,
            site_id=t.site_id,
            device_id=t.device_id,
            title=t.title,
            description=t.description,
            priority=t.priority,
            status=t.status,
            source=t.source,
            sla_due_at=t.sla_due_at,
            is_sla_breached=bool(
                t.sla_due_at
                and t.sla_due_at < now
                and t.status not in (TicketStatus.RESOLVED, TicketStatus.CLOSED)
            ),
            first_response_at=t.first_response_at,
            resolved_at=t.resolved_at,
            created_at=t.created_at,
        )
        for t in rows
    ]


@router.post(
    "/tickets",
    response_model=TicketOut,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(RequirePermission(Permission.TICKET_MANAGE))],
    summary="Create a ticket",
)
async def create_ticket(payload: TicketIn, db: DbSession, user: CurrentUserDep) -> TicketOut:
    partner = await _resolve_partner(db, user)
    count = int(
        (
            await db.execute(select(func.count(Ticket.id)).where(Ticket.partner_id == partner.id))
        ).scalar_one()
        or 0
    )
    sla_hours = {
        Severity.CRITICAL: 4,
        Severity.HIGH: 8,
        Severity.MEDIUM: 24,
        Severity.LOW: 72,
    }.get(payload.priority, 24)

    ticket = Ticket(
        org_id=payload.org_id,
        partner_id=partner.id,
        site_id=payload.site_id,
        device_id=payload.device_id,
        reference=f"TKT-{datetime.now(UTC).year}-{count + 1:05d}",
        title=payload.title,
        description=payload.description,
        priority=payload.priority,
        source=TicketSource.MANUAL,
        reporter_id=user.id,
        sla_due_at=datetime.now(UTC) + timedelta(hours=sla_hours),
    )
    db.add(ticket)
    await db.flush()
    return TicketOut(
        id=ticket.id,
        reference=ticket.reference,
        org_id=ticket.org_id,
        site_id=ticket.site_id,
        device_id=ticket.device_id,
        title=ticket.title,
        description=ticket.description,
        priority=ticket.priority,
        status=ticket.status,
        source=ticket.source,
        sla_due_at=ticket.sla_due_at,
        created_at=ticket.created_at,
    )


@router.post(
    "/tickets/from-predictions",
    response_model=dict,
    dependencies=[Depends(RequirePermission(Permission.TICKET_MANAGE))],
    summary="Auto-create tickets from predictive maintenance alerts",
)
async def tickets_from_predictions(db: DbSession, user: CurrentUserDep) -> dict[str, Any]:
    """Turns predictions into scheduled work before the customer notices.

    This is what makes the dealer look prescient rather than reactive — and
    it is the single strongest driver of AMC renewal.
    """
    partner = await _resolve_partner(db, user)
    orgs = list(
        (await db.execute(select(Organization.id).where(Organization.partner_id == partner.id)))
        .scalars()
        .all()
    )
    if not orgs:
        return {"created": 0, "tickets": []}

    preds = list(
        (
            await db.execute(
                select(MaintenancePrediction).where(
                    and_(
                        MaintenancePrediction.org_id.in_(orgs),
                        MaintenancePrediction.state == "open",
                        MaintenancePrediction.confidence >= 0.7,
                    )
                )
            )
        )
        .scalars()
        .all()
    )

    created: list[str] = []
    base = int(
        (
            await db.execute(select(func.count(Ticket.id)).where(Ticket.partner_id == partner.id))
        ).scalar_one()
        or 0
    )

    for p in preds:
        existing = (
            await db.execute(select(Ticket).where(Ticket.prediction_id == p.id))
        ).scalar_one_or_none()
        if existing:
            continue
        dev = await db.get(Device, p.device_id)
        priority = (
            Severity.HIGH
            if (p.eta_days or 99) <= 7
            else Severity.MEDIUM
            if (p.eta_days or 99) <= 21
            else Severity.LOW
        )
        base += 1
        ref = f"TKT-{datetime.now(UTC).year}-{base:05d}"
        db.add(
            Ticket(
                org_id=p.org_id,
                partner_id=partner.id,
                site_id=p.site_id,
                device_id=p.device_id,
                reference=ref,
                title=f"{dev.display_name if dev else 'Device'}: "
                f"{p.prediction_type.replace('_', ' ')}",
                description=p.recommended_action,
                priority=priority,
                source=TicketSource.PREDICTIVE,
                prediction_id=p.id,
                sla_due_at=datetime.now(UTC) + timedelta(days=max(1, int((p.eta_days or 14) / 2))),
            )
        )
        created.append(ref)

    await db.flush()
    return {
        "created": len(created),
        "tickets": created,
        "note": "Predictive tickets are scheduled ahead of the forecast failure date.",
    }


# -------------------------------------------------------------------- AMC
@router.get(
    "/amc",
    response_model=list[AMCOut],
    dependencies=[Depends(RequirePermission(Permission.AMC_MANAGE))],
    summary="List AMC contracts",
)
async def list_amc(
    db: DbSession,
    user: CurrentUserDep,
    expiring_days: Annotated[int | None, Query(ge=1, le=365)] = None,
) -> list[AMCOut]:
    partner = await _resolve_partner(db, user)
    stmt = select(AMCContract).where(AMCContract.partner_id == partner.id)
    if expiring_days:
        stmt = stmt.where(AMCContract.end_date <= date.today() + timedelta(days=expiring_days))
    rows = list((await db.execute(stmt.order_by(AMCContract.end_date))).scalars().all())
    return [
        AMCOut(
            id=a.id,
            org_id=a.org_id,
            site_id=a.site_id,
            contract_ref=a.contract_ref,
            contract_type=a.contract_type,
            start_date=a.start_date,
            end_date=a.end_date,
            days_to_expiry=(a.end_date - date.today()).days,
            value_rupees=(a.value_paise / 100) if a.value_paise else None,
            visits_per_year=a.visits_per_year,
            visits_done=a.visits_done,
            next_visit_due=a.next_visit_due,
            sla_response_hours=a.sla_response_hours,
            auto_renew=a.auto_renew,
            status=a.status,
        )
        for a in rows
    ]


@router.post(
    "/amc",
    response_model=AMCOut,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(RequirePermission(Permission.AMC_MANAGE))],
    summary="Create an AMC contract",
)
async def create_amc(payload: AMCIn, db: DbSession, user: CurrentUserDep) -> AMCOut:
    partner = await _resolve_partner(db, user)
    if payload.end_date <= payload.start_date:
        raise ValidationFailed("The contract end date must be after the start date.")

    interval = 365 // max(1, payload.visits_per_year)
    amc = AMCContract(
        org_id=payload.org_id,
        partner_id=partner.id,
        site_id=payload.site_id,
        contract_ref=payload.contract_ref,
        contract_type=payload.contract_type,
        start_date=payload.start_date,
        end_date=payload.end_date,
        value_paise=int(payload.value_rupees * 100) if payload.value_rupees else None,
        visits_per_year=payload.visits_per_year,
        next_visit_due=payload.start_date + timedelta(days=interval),
        sla_response_hours=payload.sla_response_hours,
        auto_renew=payload.auto_renew,
    )
    db.add(amc)
    await db.flush()
    return AMCOut(
        id=amc.id,
        org_id=amc.org_id,
        site_id=amc.site_id,
        contract_ref=amc.contract_ref,
        contract_type=amc.contract_type,
        start_date=amc.start_date,
        end_date=amc.end_date,
        days_to_expiry=(amc.end_date - date.today()).days,
        value_rupees=payload.value_rupees,
        visits_per_year=amc.visits_per_year,
        visits_done=0,
        next_visit_due=amc.next_visit_due,
        sla_response_hours=amc.sla_response_hours,
        auto_renew=amc.auto_renew,
        status=amc.status,
    )


# ------------------------------------------------------- deal registration
@router.post(
    "/deals",
    response_model=DealOut,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(RequirePermission(Permission.PARTNER_MANAGE))],
    summary="Register a deal (120-day channel protection)",
)
async def register_deal(payload: DealIn, db: DbSession, user: CurrentUserDep) -> DealOut:
    partner = await _resolve_partner(db, user)
    dupe = (
        await db.execute(
            select(DealRegistration).where(
                and_(
                    DealRegistration.prospect_name.ilike(payload.prospect_name),
                    DealRegistration.status == "registered",
                    DealRegistration.protected_until >= date.today(),
                )
            )
        )
    ).scalar_one_or_none()
    if dupe:
        raise Conflict(
            f"'{payload.prospect_name}' is already registered and protected until "
            f"{dupe.protected_until}."
        )

    deal = DealRegistration(
        partner_id=partner.id,
        prospect_name=payload.prospect_name,
        prospect_city=payload.prospect_city,
        prospect_contact=payload.prospect_contact,
        est_channels=payload.est_channels,
        est_value_paise=int(payload.est_value_rupees * 100) if payload.est_value_rupees else None,
        protected_until=date.today() + timedelta(days=120),
        notes=payload.notes,
    )
    db.add(deal)
    await db.flush()
    return DealOut(
        id=deal.id,
        prospect_name=deal.prospect_name,
        prospect_city=deal.prospect_city,
        est_channels=deal.est_channels,
        status=deal.status,
        protected_until=deal.protected_until,
        days_remaining=(deal.protected_until - date.today()).days,
        converted_org_id=deal.converted_org_id,
        created_at=deal.created_at,
    )


@router.get(
    "/deals",
    response_model=list[DealOut],
    dependencies=[Depends(RequirePermission(Permission.PARTNER_READ))],
    summary="List registered deals",
)
async def list_deals(db: DbSession, user: CurrentUserDep) -> list[DealOut]:
    partner = await _resolve_partner(db, user)
    rows = list(
        (
            await db.execute(
                select(DealRegistration)
                .where(DealRegistration.partner_id == partner.id)
                .order_by(DealRegistration.created_at.desc())
            )
        )
        .scalars()
        .all()
    )
    return [
        DealOut(
            id=d.id,
            prospect_name=d.prospect_name,
            prospect_city=d.prospect_city,
            est_channels=d.est_channels,
            status=d.status,
            protected_until=d.protected_until,
            days_remaining=(d.protected_until - date.today()).days,
            converted_org_id=d.converted_org_id,
            created_at=d.created_at,
        )
        for d in rows
    ]


@router.get(
    "/commissions",
    response_model=list[CommissionOut],
    dependencies=[Depends(RequirePermission(Permission.PARTNER_READ))],
    summary="Commission statement",
)
async def commissions(
    db: DbSession,
    user: CurrentUserDep,
    months: Annotated[int, Query(ge=1, le=36)] = 12,
) -> list[CommissionOut]:
    partner = await _resolve_partner(db, user)
    since = date.today() - timedelta(days=months * 31)
    rows = list(
        (
            await db.execute(
                select(Commission)
                .where(
                    and_(
                        Commission.partner_id == partner.id,
                        Commission.period >= since,
                    )
                )
                .order_by(Commission.period.desc())
            )
        )
        .scalars()
        .all()
    )
    return [
        CommissionOut(
            period=c.period,
            base_rupees=c.base_paise / 100,
            rate_pct=c.rate_pct,
            amount_rupees=c.amount_paise / 100,
            status=c.status,
            org_id=c.org_id,
            paid_at=c.paid_at,
        )
        for c in rows
    ]
