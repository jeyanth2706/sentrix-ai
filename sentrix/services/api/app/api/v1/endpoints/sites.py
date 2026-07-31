"""Organisation and site management."""

from __future__ import annotations

import re
import uuid
from datetime import UTC, datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy import and_, func, select

from app.api.deps import (
    CurrentUserDep,
    DbSession,
    OrgId,
    PaginationDep,
    RequirePermission,
    verify_site_access,
)
from app.core.exceptions import Conflict, NotFound
from app.core.permissions import Permission
from app.models.billing import Subscription
from app.models.device import Channel, Device
from app.models.enums import PlanCode, SubscriptionStatus
from app.models.tenancy import Organization, Site, SiteGroup
from app.schemas.common import HealthScore, OkResponse, Page
from app.schemas.tenancy import (
    OrganizationOut,
    OrganizationUpdate,
    SiteComplianceSummary,
    SiteCounts,
    SiteCreate,
    SiteGroupCreate,
    SiteGroupOut,
    SiteOut,
    SiteUpdate,
)
from app.services.audit import AuditAction, AuditService
from app.services.health import COMPONENT_LABELS, HealthService, grade_for

router = APIRouter()


def _to_site_out(site: Site, device_count: int = 0) -> SiteOut:
    health = None
    if site.health_score is not None:
        comps = site.health_components or {}
        weakest = min(comps, key=lambda k: comps[k]) if comps else None
        health = HealthScore(
            score=site.health_score,
            grade=grade_for(site.health_score),
            components=comps or None,
            updated_at=site.health_updated_at,
            weakest_component=COMPONENT_LABELS.get(weakest, weakest) if weakest else None,
        )
    return SiteOut(
        id=site.id,
        org_id=site.org_id,
        site_group_id=site.site_group_id,
        name=site.name,
        code=site.code,
        vertical=site.vertical,
        deployment_mode=site.deployment_mode,
        address=site.address or None,
        geo=(
            {"lat": site.latitude, "lng": site.longitude}
            if site.latitude is not None and site.longitude is not None
            else None
        ),
        timezone=site.timezone,
        languages=site.languages or ["en"],
        floorplan_url=site.floorplan_url,
        counts=SiteCounts(
            devices=device_count,
            channels_connected=site.channels_connected,
            channels_ai=site.channels_ai,
        ),
        health=health,
        commissioned_at=site.commissioned_at,
        created_at=site.created_at,
    )


# ---------------------------------------------------------------- org
@router.get(
    "/organization",
    response_model=OrganizationOut,
    summary="Get the current organisation",
)
async def get_organization(db: DbSession, org_id: OrgId) -> OrganizationOut:
    org = await db.get(Organization, org_id)
    if not org or org.deleted_at:
        raise NotFound("Organisation not found.")
    return OrganizationOut.model_validate(org)


@router.patch(
    "/organization",
    response_model=OrganizationOut,
    dependencies=[Depends(RequirePermission(Permission.ORG_UPDATE))],
    summary="Update the current organisation",
)
async def update_organization(
    payload: OrganizationUpdate, db: DbSession, org_id: OrgId, user: CurrentUserDep
) -> OrganizationOut:
    org = await db.get(Organization, org_id)
    if not org or org.deleted_at:
        raise NotFound("Organisation not found.")

    data = payload.model_dump(exclude_unset=True)
    audit = AuditService(db)

    # Training opt-in is a DPDP-material consent decision, so it is recorded
    # separately from ordinary profile edits.
    if "training_optin" in data and data["training_optin"] != org.training_optin:
        org.training_optin_at = datetime.now(UTC) if data["training_optin"] else None
        await audit.record(
            AuditAction.TRAINING_OPTIN_CHANGED,
            org_id=org_id,
            actor_id=user.id,
            resource_type="organization",
            resource_id=org_id,
            meta={"enabled": data["training_optin"]},
        )

    for k, v in data.items():
        if k == "billing_address" and v is not None:
            org.billing_address = v if isinstance(v, dict) else v.model_dump()
            if isinstance(org.billing_address, dict):
                org.billing_state = org.billing_address.get("state")
        else:
            setattr(org, k, v)

    await audit.record(
        AuditAction.ORG_UPDATED,
        org_id=org_id,
        actor_id=user.id,
        resource_type="organization",
        resource_id=org_id,
        meta={"fields": list(data.keys())},
    )
    await db.flush()
    return OrganizationOut.model_validate(org)


# --------------------------------------------------------------- sites
@router.get("/sites", response_model=Page[SiteOut], summary="List sites")
async def list_sites(
    db: DbSession,
    org_id: OrgId,
    user: CurrentUserDep,
    page: PaginationDep,
    health_lt: Annotated[int | None, Query(ge=0, le=100)] = None,
    q: Annotated[str | None, Query(max_length=128)] = None,
) -> Page[SiteOut]:
    stmt = select(Site).where(and_(Site.org_id == org_id, Site.deleted_at.is_(None)))

    if user.site_scope is not None:
        stmt = stmt.where(Site.id.in_([uuid.UUID(str(s)) for s in user.site_scope]))
    if health_lt is not None:
        stmt = stmt.where(Site.health_score < health_lt)
    if q:
        stmt = stmt.where(Site.name.ilike(f"%{q}%"))
    if cursor := page.decode_cursor():
        stmt = stmt.where(Site.created_at < cursor)

    rows = list(
        (await db.execute(stmt.order_by(Site.created_at.desc()).limit(page.limit + 1)))
        .scalars()
        .all()
    )
    has_more = len(rows) > page.limit
    rows = rows[: page.limit]

    out: list[SiteOut] = []
    for s in rows:
        dc = int(
            (
                await db.execute(
                    select(func.count(Device.id)).where(
                        and_(Device.site_id == s.id, Device.deleted_at.is_(None))
                    )
                )
            ).scalar_one()
            or 0
        )
        out.append(_to_site_out(s, dc))

    return Page[SiteOut](
        data=out,
        next_cursor=page.encode_cursor(rows[-1].created_at) if has_more and rows else None,
        has_more=has_more,
    )


@router.post(
    "/sites",
    response_model=SiteOut,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(RequirePermission(Permission.SITE_CREATE))],
    summary="Create a site",
)
async def create_site(
    payload: SiteCreate, db: DbSession, org_id: OrgId, user: CurrentUserDep
) -> SiteOut:
    if payload.code:
        dupe = (
            await db.execute(
                select(Site).where(
                    and_(
                        Site.org_id == org_id,
                        Site.code == payload.code,
                        Site.deleted_at.is_(None),
                    )
                )
            )
        ).scalar_one_or_none()
        if dupe:
            raise Conflict(f"A site with code '{payload.code}' already exists.")

    site = Site(
        org_id=org_id,
        site_group_id=payload.site_group_id,
        name=payload.name,
        code=payload.code,
        vertical=payload.vertical,
        deployment_mode=payload.deployment_mode,
        address=payload.address.model_dump() if payload.address else {},
        latitude=payload.geo.lat if payload.geo else None,
        longitude=payload.geo.lng if payload.geo else None,
        timezone=payload.timezone,
        languages=payload.languages,
    )
    db.add(site)
    await db.flush()

    # Every new site starts on the Free tier so cameras can be onboarded and
    # health monitoring can begin before any payment conversation.
    now = datetime.now(UTC)
    db.add(
        Subscription(
            org_id=org_id,
            site_id=site.id,
            plan_code=PlanCode.FREE,
            status=SubscriptionStatus.TRIALING,
            current_period_start=now,
            current_period_end=now + timedelta(days=30),
        )
    )

    await AuditService(db).record(
        "site.created",
        org_id=org_id,
        actor_id=user.id,
        resource_type="site",
        resource_id=site.id,
        site_id=site.id,
        meta={"name": site.name, "vertical": site.vertical},
    )
    await db.flush()
    return _to_site_out(site, 0)


@router.get("/sites/{site_id}", response_model=SiteOut, summary="Get a site")
async def get_site(
    site_id: uuid.UUID, db: DbSession, org_id: OrgId, user: CurrentUserDep
) -> SiteOut:
    site = await verify_site_access(db, site_id, user, org_id)
    dc = int(
        (
            await db.execute(
                select(func.count(Device.id)).where(
                    and_(Device.site_id == site.id, Device.deleted_at.is_(None))
                )
            )
        ).scalar_one()
        or 0
    )
    out = _to_site_out(site, dc)

    gated = int(
        (
            await db.execute(
                select(func.count(Channel.id)).where(
                    and_(
                        Channel.site_id == site.id,
                        Channel.ai_enabled.is_(True),
                        Channel.deleted_at.is_(None),
                    )
                )
            )
        ).scalar_one()
        or 0
    )
    out.compliance = SiteComplianceSummary(
        notice_generated=False,
        retention_days=90,
        dpia_required=gated > 0,
        gated_skills_enabled=0,
    )
    return out


@router.patch(
    "/sites/{site_id}",
    response_model=SiteOut,
    dependencies=[Depends(RequirePermission(Permission.SITE_UPDATE))],
    summary="Update a site",
)
async def update_site(
    site_id: uuid.UUID,
    payload: SiteUpdate,
    db: DbSession,
    org_id: OrgId,
    user: CurrentUserDep,
) -> SiteOut:
    site = await verify_site_access(db, site_id, user, org_id)
    data = payload.model_dump(exclude_unset=True)
    for k, v in data.items():
        if k == "address" and v is not None:
            site.address = v if isinstance(v, dict) else v.model_dump()
        elif k == "geo" and v is not None:
            geo = v if isinstance(v, dict) else v.model_dump()
            site.latitude, site.longitude = geo.get("lat"), geo.get("lng")
        else:
            setattr(site, k, v)
    await AuditService(db).record(
        "site.updated",
        org_id=org_id,
        actor_id=user.id,
        resource_type="site",
        resource_id=site_id,
        site_id=site_id,
        meta={"fields": list(data.keys())},
    )
    await db.flush()
    return _to_site_out(site)


@router.delete(
    "/sites/{site_id}",
    response_model=OkResponse,
    dependencies=[Depends(RequirePermission(Permission.SITE_DELETE))],
    summary="Delete a site (soft delete)",
)
async def delete_site(
    site_id: uuid.UUID, db: DbSession, org_id: OrgId, user: CurrentUserDep
) -> OkResponse:
    site = await verify_site_access(db, site_id, user, org_id)
    site.deleted_at = datetime.now(UTC)
    await AuditService(db).record(
        "site.deleted",
        org_id=org_id,
        actor_id=user.id,
        resource_type="site",
        resource_id=site_id,
        site_id=site_id,
        meta={"name": site.name},
    )
    return OkResponse(
        message=(
            f"Site '{site.name}' has been removed. Recorded footage is retained "
            "for the configured retention period and is not deleted by this action."
        )
    )


@router.get(
    "/sites/{site_id}/health",
    response_model=HealthScore,
    summary="Recompute and return site health",
)
async def site_health(
    site_id: uuid.UUID, db: DbSession, org_id: OrgId, user: CurrentUserDep
) -> HealthScore:
    await verify_site_access(db, site_id, user, org_id)
    result = await HealthService(db).refresh_site_health(site_id)
    return HealthScore(
        score=result.score,
        grade=result.grade,
        components=result.components,
        updated_at=datetime.now(UTC),
        weakest_component=COMPONENT_LABELS.get(result.weakest, result.weakest),
    )


@router.get("/sites/{site_id}/topology", summary="Site topology tree")
async def site_topology(
    site_id: uuid.UUID, db: DbSession, org_id: OrgId, user: CurrentUserDep
) -> dict[str, object]:
    site = await verify_site_access(db, site_id, user, org_id)
    devices = list(
        (
            await db.execute(
                select(Device).where(and_(Device.site_id == site_id, Device.deleted_at.is_(None)))
            )
        )
        .scalars()
        .all()
    )
    tree = []
    for d in devices:
        channels = list(
            (
                await db.execute(
                    select(Channel)
                    .where(and_(Channel.device_id == d.id, Channel.deleted_at.is_(None)))
                    .order_by(Channel.channel_index)
                )
            )
            .scalars()
            .all()
        )
        tree.append(
            {
                "device_id": str(d.id),
                "name": d.display_name,
                "kind": d.kind,
                "manufacturer": d.manufacturer,
                "model": d.model,
                "state": d.state,
                "adapter": d.adapter_id,
                "channels": [
                    {
                        "id": str(c.id),
                        "index": c.channel_index,
                        "name": c.display_name,
                        "building": c.building,
                        "floor": c.floor,
                        "zone": c.zone_label,
                        "ai_enabled": c.ai_enabled,
                        "is_ptz": c.is_ptz,
                    }
                    for c in channels
                ],
            }
        )
    return {
        "site": {"id": str(site.id), "name": site.name, "mode": site.deployment_mode},
        "devices": tree,
        "totals": {
            "devices": len(tree),
            "channels": sum(len(d["channels"]) for d in tree),
            "ai_channels": sum(1 for d in tree for c in d["channels"] if c["ai_enabled"]),
        },
    }


# --------------------------------------------------------- site groups
@router.get("/site-groups", response_model=list[SiteGroupOut], summary="List site groups")
async def list_site_groups(db: DbSession, org_id: OrgId) -> list[SiteGroupOut]:
    rows = list(
        (await db.execute(select(SiteGroup).where(SiteGroup.org_id == org_id))).scalars().all()
    )
    out = []
    for g in rows:
        count = int(
            (
                await db.execute(
                    select(func.count(Site.id)).where(
                        and_(Site.site_group_id == g.id, Site.deleted_at.is_(None))
                    )
                )
            ).scalar_one()
            or 0
        )
        out.append(
            SiteGroupOut(
                id=g.id,
                org_id=g.org_id,
                parent_id=g.parent_id,
                name=g.name,
                path=g.path,
                site_count=count,
            )
        )
    return out


@router.post(
    "/site-groups",
    response_model=SiteGroupOut,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(RequirePermission(Permission.SITE_CREATE))],
    summary="Create a site group",
)
async def create_site_group(payload: SiteGroupCreate, db: DbSession, org_id: OrgId) -> SiteGroupOut:
    path = re.sub(r"[^a-z0-9]+", "_", payload.name.lower()).strip("_")
    if payload.parent_id:
        parent = await db.get(SiteGroup, payload.parent_id)
        if parent and parent.org_id == org_id:
            path = f"{parent.path}.{path}" if parent.path else path
    group = SiteGroup(org_id=org_id, parent_id=payload.parent_id, name=payload.name, path=path)
    db.add(group)
    await db.flush()
    return SiteGroupOut(
        id=group.id,
        org_id=org_id,
        parent_id=group.parent_id,
        name=group.name,
        path=group.path,
        site_count=0,
    )
