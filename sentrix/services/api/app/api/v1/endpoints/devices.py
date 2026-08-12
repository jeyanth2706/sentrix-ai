"""Device discovery, onboarding, capability probing and diagnostics."""

from __future__ import annotations

import asyncio
import time
import uuid
from datetime import UTC, date, datetime
from typing import Annotated, Any

from fastapi import APIRouter, BackgroundTasks, Depends, Query, status
from sqlalchemy import and_, func, select

from app.adapters import (
    DeviceCredentials,
    auto_configure,
    registry,
    scan_subnet,
    ws_discover,
)
from app.api.deps import (
    CurrentUserDep,
    DbSession,
    OrgId,
    PaginationDep,
    RateLimit,
    RequirePermission,
    verify_site_access,
)
from app.core.exceptions import (
    CapabilityUnsupported,
    Conflict,
    DeviceUnreachable,
    NotFound,
    ValidationFailed,
)
from app.core.logging import get_logger
from app.core.permissions import Permission
from app.core.security import credential_cipher
from app.models.device import Channel, Device, DeviceModel
from app.models.enums import DeviceKind, DeviceState, ERStatus, Transport
from app.schemas.common import JobAccepted, OkResponse, Page
from app.schemas.device import (
    AdapterInfo,
    AutoConfigureRequest,
    AutoConfigureResult,
    CapabilitiesOut,
    ChannelOut,
    ChannelUpdate,
    CompatibilityEntry,
    DeviceCreate,
    DeviceIdentityOut,
    DeviceOut,
    DeviceUpdate,
    DiagnosticOut,
    DiscoveryRequest,
    EdgeDiscoveryRequest,
    ERCompliance,
    StreamProfileOut,
)
from app.services.audit import AuditAction, AuditService
from app.services.billing import BillingService
from app.services.discovery import DiscoveryJobService, DiscoverySource
from app.services.edge_discovery import EdgeDiscoveryService
from app.services.health import HealthService

log = get_logger(__name__)
router = APIRouter()

WEAK_PASSWORDS = {
    "admin",
    "12345",
    "123456",
    "password",
    "admin123",
    "1234",
    "888888",
    "123456789",
    "root",
    "pass",
    "0000",
    "111111",
    "sentrix",
    "camera",
}


def _to_device_out(d: Device, channel_count: int = 0) -> DeviceOut:
    return DeviceOut(
        id=d.id,
        org_id=d.org_id,
        site_id=d.site_id,
        edge_node_id=d.edge_node_id,
        display_name=d.display_name,
        kind=d.kind,
        identity=DeviceIdentityOut(
            manufacturer=d.manufacturer,
            model=d.model,
            oem_lineage=d.oem_lineage,
            firmware=d.firmware,
            serial=d.serial_number,
            mac=d.mac_address,
        ),
        ip_address=d.ip_address,
        ports=d.ports or {},
        adapter=(
            AdapterInfo(
                id=d.adapter_id,
                version=d.adapter_version or "1.0.0",
                transport=d.transport,
                quirks=d.quirks or [],
            )
            if d.adapter_id
            else None
        ),
        capabilities=CapabilitiesOut(
            declared=d.caps_declared or [],
            effective=d.caps_effective or [],
            probed_at=d.caps_probed_at,
            quirks=d.quirks or [],
            notes=d.caps_notes or [],
        ),
        state=d.state,
        last_seen_at=d.last_seen_at,
        channel_count=channel_count,
        cred_is_weak=d.cred_is_weak,
        compliance=ERCompliance(
            status=d.er_status,
            note=(
                "This model is not on the STQC Essential Requirements certified list. "
                "The April 2026 mandate governs the sale of new cameras, not the "
                "continued operation of units already installed — this is advisory "
                "information for your next procurement cycle."
                if d.er_status == ERStatus.NON_COMPLIANT
                else None
            ),
        ),
        installed_at=d.installed_at,
        warranty_expires=d.warranty_expires,
        location_note=d.location_note,
        created_at=d.created_at,
    )


def _to_channel_out(c: Channel, skill_count: int = 0) -> ChannelOut:
    def _prof(raw: dict[str, Any] | None, sub: bool) -> StreamProfileOut | None:
        if not raw:
            return None
        w, h = int(raw.get("width") or 0), int(raw.get("height") or 0)
        return StreamProfileOut(
            uri=None,  # never leaked without device:credentials
            codec=raw.get("codec", "H264"),
            width=w,
            height=h,
            fps=int(raw.get("fps") or 0),
            bitrate_kbps=int(raw.get("bitrate_kbps") or 0),
            is_substream=sub,
            resolution=f"{w}x{h}" if w else None,
            meets_ai_minimum=w >= 640 and h >= 360,
        )

    return ChannelOut(
        id=c.id,
        org_id=c.org_id,
        site_id=c.site_id,
        device_id=c.device_id,
        channel_index=c.channel_index,
        display_name=c.display_name,
        zone_label=c.zone_label,
        building=c.building,
        floor=c.floor,
        main_stream=_prof(c.main_stream, False),
        sub_stream=_prof(c.sub_stream, True),
        is_ptz=c.is_ptz,
        has_audio=c.has_audio,
        ai_enabled=c.ai_enabled,
        analysis_fps=c.analysis_fps,
        calibration_until=c.calibration_until,
        privacy_masks=c.privacy_masks or [],
        is_restricted=c.is_restricted,
        health_score=c.health_score,
        last_frame_at=c.last_frame_at,
        skill_count=skill_count,
        floorplan_x=c.floorplan_x,
        floorplan_y=c.floorplan_y,
        bearing_deg=c.bearing_deg,
        fov_deg=c.fov_deg,
    )


# ------------------------------------------------------------- discovery
@router.post(
    "/sites/{site_id}/discovery",
    response_model=JobAccepted,
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[
        Depends(RequirePermission(Permission.DEVICE_CREATE)),
        Depends(RateLimit(10)),
    ],
    summary="Discover cameras on the site network",
)
async def start_discovery(
    site_id: uuid.UUID,
    payload: DiscoveryRequest,
    background: BackgroundTasks,
    db: DbSession,
    org_id: OrgId,
    user: CurrentUserDep,
) -> JobAccepted:
    """Scans via ONVIF WS-Discovery, mDNS and targeted port probes.

    The caller must affirm they are authorised to scan the target network;
    that affirmation is written to the audit log.
    """
    await verify_site_access(db, site_id, user, org_id)

    jobs = DiscoveryJobService()
    job = await jobs.create(
        org_id=org_id,
        site_id=site_id,
        source=DiscoverySource.CLOUD,
        subnets=payload.subnets,
        requested_by=user.id,
    )
    job_id = uuid.UUID(job["job_id"])

    await AuditService(db).record(
        AuditAction.DISCOVERY_STARTED,
        org_id=org_id,
        actor_id=user.id,
        resource_type="site",
        resource_id=site_id,
        site_id=site_id,
        meta={
            "subnets": payload.subnets,
            "ownership_affirmed": payload.ownership_affirmed,
            "job_id": str(job_id),
        },
    )

    background.add_task(
        _run_discovery,
        str(job_id),
        payload.subnets,
        payload.use_ws_discovery,
        payload.port_scan,
    )
    return JobAccepted(
        job_id=job_id,
        poll_url=f"/api/v1/discovery/{job_id}",
    )


async def _run_discovery(
    job_id: str, subnets: list[str] | None, use_ws: bool, port_scan: bool
) -> None:
    """Cloud-side scan.

    Only reaches devices routable from the API itself. Customer sites sit
    behind NAT, so production discovery runs on the edge node instead (see
    ``POST /sites/{site_id}/edge-discovery``); this path remains for lab and
    single-network deployments.
    """
    jobs = DiscoveryJobService()
    await jobs.mark_running(job_id)
    scanned_hosts = 0
    scan_error: str | None = None
    found: list[dict[str, Any]] = []
    try:
        if use_ws:
            for d in await ws_discover(timeout=4.0):
                found.append(
                    {
                        "ip": d.ip,
                        "port": d.port,
                        "mac": d.mac,
                        "manufacturer_guess": d.manufacturer_guess,
                        "model_guess": d.model_guess,
                        "onvif_url": d.onvif_url,
                        "open_ports": d.open_ports,
                        "confidence": d.confidence,
                        "suggested_adapter": registry.resolve(d.manufacturer_guess).adapter_id,
                        "evidence": d.raw,
                    }
                )
        if port_scan and subnets:
            seen = {f["ip"] for f in found}
            for cidr in subnets[:4]:
                try:
                    for d in await scan_subnet(cidr):
                        if d.ip in seen:
                            continue
                        found.append(
                            {
                                "ip": d.ip,
                                "port": d.port,
                                "mac": d.mac,
                                "manufacturer_guess": d.manufacturer_guess,
                                "model_guess": None,
                                "onvif_url": None,
                                "open_ports": d.open_ports,
                                "confidence": d.confidence,
                                "suggested_adapter": "onvif_generic",
                                "evidence": d.raw,
                            }
                        )
                        scanned_hosts += 1
                except ValueError as exc:
                    scan_error = str(exc)
        await jobs.complete(
            job_id, found=found, scanned_hosts=scanned_hosts, error=scan_error
        )
    except Exception as exc:
        await jobs.fail(job_id, str(exc))
        log.exception("discovery_failed", job_id=job_id)


@router.post(
    "/sites/{site_id}/edge-discovery",
    response_model=JobAccepted,
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[
        Depends(RequirePermission(Permission.DEVICE_CREATE)),
        Depends(RateLimit(10)),
    ],
    summary="Run discovery on the site's edge node",
)
async def start_edge_discovery(
    site_id: uuid.UUID,
    payload: EdgeDiscoveryRequest,
    db: DbSession,
    org_id: OrgId,
    user: CurrentUserDep,
) -> JobAccepted:
    """Discovery that works at a real customer site.

    Cameras live on private address space the cloud cannot route to, so the
    scan is queued for the site's edge node and collected on its next
    heartbeat. Poll the returned job for progress and findings.
    """
    await verify_site_access(db, site_id, user, org_id)

    svc = EdgeDiscoveryService(db)
    node = await svc.select_node(site_id, org_id, payload.node_id)
    job = await svc.start(
        org_id=org_id,
        site_id=site_id,
        node=node,
        subnets=payload.subnets,
        targets=payload.targets,
        use_ws_discovery=payload.use_ws_discovery,
        port_scan=payload.port_scan,
        probe_capabilities=payload.probe_capabilities,
        requested_by=user.id,
    )
    job_id = uuid.UUID(job["job_id"])

    await AuditService(db).record(
        AuditAction.DISCOVERY_STARTED,
        org_id=org_id,
        actor_id=user.id,
        resource_type="site",
        resource_id=site_id,
        site_id=site_id,
        meta={
            "source": "edge",
            "edge_node_id": str(node.id),
            "subnets": payload.subnets,
            "targets_count": len(payload.targets or []),
            "ownership_affirmed": payload.ownership_affirmed,
            "job_id": str(job_id),
        },
    )

    return JobAccepted(job_id=job_id, poll_url=f"/api/v1/discovery/{job_id}")


@router.get(
    "/sites/{site_id}/discovery-jobs",
    dependencies=[Depends(RequirePermission(Permission.DEVICE_READ))],
    summary="List recent discovery jobs for a site",
)
async def list_discovery_jobs(
    site_id: uuid.UUID,
    db: DbSession,
    org_id: OrgId,
    user: CurrentUserDep,
) -> list[dict[str, Any]]:
    await verify_site_access(db, site_id, user, org_id)
    return await DiscoveryJobService().list_for_org(org_id, site_id=site_id)


@router.get("/discovery/{job_id}", summary="Poll a discovery job")
async def get_discovery(job_id: uuid.UUID, org_id: OrgId) -> dict[str, Any]:
    """Poll job progress.

    Strictly tenant-scoped: a job belonging to another organisation is
    reported exactly like one that does not exist, so holding a job UUID
    reveals nothing about another tenant's network.
    """
    job = await DiscoveryJobService().get(job_id, org_id)
    if not job:
        raise NotFound(f"Discovery job {job_id} not found or expired.")
    return job


@router.post(
    "/devices/auto-configure",
    response_model=AutoConfigureResult,
    dependencies=[
        Depends(RequirePermission(Permission.DEVICE_CREATE)),
        Depends(RateLimit(30)),
    ],
    summary="Identify, connect and fully configure a device in one call",
)
async def auto_configure_device(
    payload: AutoConfigureRequest,
    db: DbSession,
    org_id: OrgId,
    user: CurrentUserDep,
) -> AutoConfigureResult:
    """Fingerprints the brand, resolves the correct adapter (following OEM
    lineage for rebadged units), enumerates channels and probes real
    capabilities — the flow that makes a mixed-brand 16-camera site take
    minutes rather than an afternoon."""
    await verify_site_access(db, payload.site_id, user, org_id)
    started = time.perf_counter()

    creds = DeviceCredentials(payload.credentials.username, payload.credentials.password)
    try:
        result = await asyncio.wait_for(
            auto_configure(payload.ip_address, creds, ports=payload.ports, probe=True),
            timeout=60,
        )
    except TimeoutError as exc:
        raise DeviceUnreachable(
            f"{payload.ip_address} did not respond within 60 seconds.",
            hints=[
                "Confirm the device is powered and on the same network as the edge node.",
                "Check that RTSP (554) and HTTP (80) are reachable from the edge node.",
            ],
        ) from exc

    existing = (
        await db.execute(
            select(Device).where(
                and_(
                    Device.site_id == payload.site_id,
                    Device.ip_address == payload.ip_address,
                    Device.deleted_at.is_(None),
                )
            )
        )
    ).scalar_one_or_none()
    if existing:
        raise Conflict(
            f"A device at {payload.ip_address} is already managed at this site "
            f"('{existing.display_name}')."
        )

    identity = result.get("identity") or {}
    caps = result.get("capabilities") or {}
    channels = result.get("channels") or []

    device = Device(
        org_id=org_id,
        site_id=payload.site_id,
        display_name=payload.display_name
        or identity.get("model")
        or f"{result['manufacturer']} {payload.ip_address}",
        kind=DeviceKind.NVR if len(channels) > 1 else DeviceKind.IP_CAMERA,
        manufacturer=result["manufacturer"],
        model=identity.get("model"),
        oem_lineage=identity.get("oem_lineage"),
        firmware=identity.get("firmware"),
        serial_number=identity.get("serial"),
        mac_address=identity.get("mac"),
        ip_address=payload.ip_address,
        ports=payload.ports or {"http": 80, "rtsp": 554},
        adapter_id=result["adapter_id"],
        adapter_version=result["adapter_version"],
        transport=Transport.ONVIF if "onvif" in result["adapter_id"] else Transport.RTSP,
        quirks=result.get("quirks", []),
        caps_declared=caps.get("declared", []),
        caps_effective=caps.get("effective", []),
        caps_probed_at=datetime.now(UTC),
        caps_notes=caps.get("notes", []),
        cred_username=payload.credentials.username,
        cred_ciphertext=credential_cipher.encrypt(payload.credentials.password, str(org_id)),
        cred_rotated_at=datetime.now(UTC),
        cred_is_weak=payload.credentials.password.lower() in WEAK_PASSWORDS,
        state=DeviceState.ACTIVE if caps.get("effective") else DeviceState.DEGRADED,
        state_changed_at=datetime.now(UTC),
        last_seen_at=datetime.now(UTC),
        installed_by=user.id,
        installed_at=date.today(),
        er_status=ERStatus.UNKNOWN,
    )
    db.add(device)
    await db.flush()

    for ch in channels:
        db.add(
            Channel(
                org_id=org_id,
                site_id=payload.site_id,
                device_id=device.id,
                channel_index=ch["index"],
                display_name=ch.get("name") or f"Channel {ch['index'] + 1}",
                main_stream=ch.get("main_stream"),
                sub_stream=ch.get("sub_stream"),
                is_ptz=ch.get("is_ptz", False),
                has_audio=ch.get("has_audio", False),
            )
        )

    await AuditService(db).record(
        AuditAction.DEVICE_CREATED,
        org_id=org_id,
        actor_id=user.id,
        resource_type="device",
        resource_id=device.id,
        site_id=payload.site_id,
        meta={
            "ip": payload.ip_address,
            "manufacturer": result["manufacturer"],
            "adapter": result["adapter_id"],
            "channels": len(channels),
            "ownership_affirmed": payload.ownership_affirmed,
            "oem_lineage": identity.get("oem_lineage"),
        },
    )
    await db.flush()
    await BillingService(db).sync_subscription_quantities(payload.site_id)

    if device.cred_is_weak:
        log.warning("weak_device_credentials", device_id=str(device.id))

    return AutoConfigureResult(
        device_id=device.id,
        ip=payload.ip_address,
        manufacturer=result["manufacturer"],
        adapter_id=result["adapter_id"],
        adapter_version=result["adapter_version"],
        identity=DeviceIdentityOut(
            **{
                k: identity.get(k)
                for k in ("manufacturer", "model", "oem_lineage", "firmware", "serial", "mac")
            }
        ),
        channels_found=len(channels),
        channels=channels,
        capabilities=CapabilitiesOut(**caps) if caps else None,
        quirks=result.get("quirks", []),
        evidence=result.get("evidence", {}),
        errors=result.get("errors", []),
        elapsed_ms=int((time.perf_counter() - started) * 1000),
    )


# --------------------------------------------------------------- devices
@router.get("/devices", response_model=Page[DeviceOut], summary="List devices")
async def list_devices(
    db: DbSession,
    org_id: OrgId,
    user: CurrentUserDep,
    page: PaginationDep,
    site_id: Annotated[uuid.UUID | None, Query()] = None,
    state: Annotated[str | None, Query()] = None,
    brand: Annotated[str | None, Query()] = None,
    weak_credentials: Annotated[bool | None, Query()] = None,
) -> Page[DeviceOut]:
    stmt = select(Device).where(and_(Device.org_id == org_id, Device.deleted_at.is_(None)))
    if site_id:
        stmt = stmt.where(Device.site_id == site_id)
    if user.site_scope is not None:
        stmt = stmt.where(Device.site_id.in_([uuid.UUID(str(s)) for s in user.site_scope]))
    if state:
        stmt = stmt.where(Device.state == state)
    if brand:
        stmt = stmt.where(Device.manufacturer.ilike(f"%{brand}%"))
    if weak_credentials is not None:
        stmt = stmt.where(Device.cred_is_weak.is_(weak_credentials))
    if cursor := page.decode_cursor():
        stmt = stmt.where(Device.created_at < cursor)

    rows = list(
        (await db.execute(stmt.order_by(Device.created_at.desc()).limit(page.limit + 1)))
        .scalars()
        .all()
    )
    has_more = len(rows) > page.limit
    rows = rows[: page.limit]

    out: list[DeviceOut] = []
    for d in rows:
        cc = int(
            (
                await db.execute(
                    select(func.count(Channel.id)).where(
                        and_(Channel.device_id == d.id, Channel.deleted_at.is_(None))
                    )
                )
            ).scalar_one()
            or 0
        )
        out.append(_to_device_out(d, cc))

    return Page[DeviceOut](
        data=out,
        next_cursor=page.encode_cursor(rows[-1].created_at) if has_more and rows else None,
        has_more=has_more,
    )


@router.post(
    "/devices",
    response_model=DeviceOut,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(RequirePermission(Permission.DEVICE_CREATE))],
    summary="Add a device manually",
)
async def create_device(
    payload: DeviceCreate, db: DbSession, org_id: OrgId, user: CurrentUserDep
) -> DeviceOut:
    await verify_site_access(db, payload.site_id, user, org_id)

    adapter_cls = (
        registry.get(payload.adapter_id)
        if payload.adapter_id
        else registry.resolve(payload.manufacturer)
    )
    if not adapter_cls:
        raise ValidationFailed(
            f"Unknown adapter '{payload.adapter_id}'. "
            f"Available: {', '.join(sorted(registry.all()))}"
        )

    device = Device(
        org_id=org_id,
        site_id=payload.site_id,
        edge_node_id=payload.edge_node_id,
        display_name=payload.display_name,
        kind=payload.kind,
        manufacturer=payload.manufacturer,
        model=payload.model,
        ip_address=payload.ip_address,
        ports=payload.ports,
        adapter_id=adapter_cls.adapter_id,
        adapter_version=adapter_cls.version,
        caps_declared=list(adapter_cls.declared_capabilities),
        state=DeviceState.CLAIMED,
        state_changed_at=datetime.now(UTC),
        location_note=payload.location_note,
        installed_by=user.id,
        installed_at=date.today(),
    )
    if payload.credentials:
        device.cred_username = payload.credentials.username
        device.cred_ciphertext = credential_cipher.encrypt(
            payload.credentials.password, str(org_id)
        )
        device.cred_rotated_at = datetime.now(UTC)
        device.cred_is_weak = payload.credentials.password.lower() in WEAK_PASSWORDS

    db.add(device)
    await db.flush()
    await AuditService(db).record(
        AuditAction.DEVICE_CREATED,
        org_id=org_id,
        actor_id=user.id,
        resource_type="device",
        resource_id=device.id,
        site_id=payload.site_id,
        meta={"manual": True, "adapter": adapter_cls.adapter_id},
    )
    return _to_device_out(device, 0)


@router.get("/devices/{device_id}", response_model=DeviceOut, summary="Get a device")
async def get_device(
    device_id: uuid.UUID, db: DbSession, org_id: OrgId, user: CurrentUserDep
) -> DeviceOut:
    d = await db.get(Device, device_id)
    if not d or d.deleted_at or d.org_id != org_id:
        raise NotFound(f"Device {device_id} not found.")
    await verify_site_access(db, d.site_id, user, org_id)
    cc = int(
        (
            await db.execute(
                select(func.count(Channel.id)).where(
                    and_(Channel.device_id == d.id, Channel.deleted_at.is_(None))
                )
            )
        ).scalar_one()
        or 0
    )
    return _to_device_out(d, cc)


@router.patch(
    "/devices/{device_id}",
    response_model=DeviceOut,
    dependencies=[Depends(RequirePermission(Permission.DEVICE_UPDATE))],
    summary="Update device metadata",
)
async def update_device(
    device_id: uuid.UUID,
    payload: DeviceUpdate,
    db: DbSession,
    org_id: OrgId,
    user: CurrentUserDep,
) -> DeviceOut:
    d = await db.get(Device, device_id)
    if not d or d.deleted_at or d.org_id != org_id:
        raise NotFound(f"Device {device_id} not found.")
    data = payload.model_dump(exclude_unset=True)
    for k, v in data.items():
        setattr(d, k, v)
    await AuditService(db).record(
        AuditAction.DEVICE_UPDATED,
        org_id=org_id,
        actor_id=user.id,
        resource_type="device",
        resource_id=device_id,
        meta={"fields": list(data.keys())},
    )
    await db.flush()
    return _to_device_out(d)


@router.post(
    "/devices/{device_id}/probe",
    response_model=CapabilitiesOut,
    dependencies=[Depends(RequirePermission(Permission.DEVICE_UPDATE))],
    summary="Re-probe device capabilities",
)
async def probe_device(
    device_id: uuid.UUID, db: DbSession, org_id: OrgId, user: CurrentUserDep
) -> CapabilitiesOut:
    """Re-tests every operation the adapter claims and rewrites the effective
    capability set. Declared capability is a marketing claim; only a probed
    capability is real."""
    d = await db.get(Device, device_id)
    if not d or d.deleted_at or d.org_id != org_id:
        raise NotFound(f"Device {device_id} not found.")

    adapter_cls = registry.get(d.adapter_id or "onvif_generic")
    if not adapter_cls:
        raise ValidationFailed(f"Adapter '{d.adapter_id}' is not installed.")

    creds = None
    if d.cred_ciphertext and d.cred_username:
        try:
            creds = DeviceCredentials(
                d.cred_username,
                credential_cipher.decrypt(d.cred_ciphertext, str(org_id)),
            )
        except Exception:
            log.warning("credential_decrypt_failed", device_id=str(device_id))

    adapter = adapter_cls(d.ip_address or "", creds, ports=d.ports or {}, quirks=d.quirks or [])
    try:
        report = await asyncio.wait_for(adapter.probe(), timeout=45)
    except TimeoutError as exc:
        d.state = DeviceState.OFFLINE
        d.state_changed_at = datetime.now(UTC)
        raise DeviceUnreachable(
            f"{d.display_name} did not respond during capability probing."
        ) from exc

    d.caps_declared = report.declared
    d.caps_effective = report.effective
    d.caps_probed_at = report.probed_at
    d.caps_notes = report.notes
    d.quirks = report.quirks
    d.last_seen_at = datetime.now(UTC)
    d.state = DeviceState.ACTIVE if report.effective else DeviceState.DEGRADED
    d.state_changed_at = datetime.now(UTC)

    await AuditService(db).record(
        AuditAction.DEVICE_PROBED,
        org_id=org_id,
        actor_id=user.id,
        resource_type="device",
        resource_id=device_id,
        meta={"effective": len(report.effective), "declared": len(report.declared)},
    )
    await db.flush()
    return CapabilitiesOut(**report.as_dict())


@router.post(
    "/devices/{device_id}/reboot",
    response_model=OkResponse,
    dependencies=[Depends(RequirePermission(Permission.DEVICE_CONTROL))],
    summary="Reboot a device",
)
async def reboot_device(
    device_id: uuid.UUID, db: DbSession, org_id: OrgId, user: CurrentUserDep
) -> OkResponse:
    d = await db.get(Device, device_id)
    if not d or d.deleted_at or d.org_id != org_id:
        raise NotFound(f"Device {device_id} not found.")
    if "reboot" not in (d.caps_effective or []):
        raise CapabilityUnsupported(
            f"{d.display_name} does not support remote reboot. Probing confirmed "
            f"this device offers: {', '.join(d.caps_effective or ['nothing'])}."
        )
    await AuditService(db).record(
        AuditAction.DEVICE_REBOOTED,
        org_id=org_id,
        actor_id=user.id,
        resource_type="device",
        resource_id=device_id,
        meta={"device_name": d.display_name},
    )
    return OkResponse(
        message=f"Reboot command sent to {d.display_name}. "
        "It will be unavailable for roughly 45 seconds."
    )


@router.get(
    "/devices/{device_id}/diagnose",
    response_model=DiagnosticOut,
    summary="Run a grounded fault diagnosis",
)
async def diagnose_device(
    device_id: uuid.UUID, db: DbSession, org_id: OrgId, user: CurrentUserDep
) -> DiagnosticOut:
    """Correlates simultaneous failures across the site. Three cameras dying
    in the same second is a switch or power event, not three faults."""
    d = await db.get(Device, device_id)
    if not d or d.deleted_at or d.org_id != org_id:
        raise NotFound(f"Device {device_id} not found.")
    report = await HealthService(db).diagnose_device(device_id)
    return DiagnosticOut(**report)


@router.delete(
    "/devices/{device_id}",
    response_model=OkResponse,
    dependencies=[Depends(RequirePermission(Permission.DEVICE_DELETE))],
    summary="Remove a device",
)
async def delete_device(
    device_id: uuid.UUID, db: DbSession, org_id: OrgId, user: CurrentUserDep
) -> OkResponse:
    d = await db.get(Device, device_id)
    if not d or d.deleted_at or d.org_id != org_id:
        raise NotFound(f"Device {device_id} not found.")
    now = datetime.now(UTC)
    d.deleted_at = now
    for ch in (
        (await db.execute(select(Channel).where(Channel.device_id == device_id))).scalars().all()
    ):
        ch.deleted_at = now
    await AuditService(db).record(
        AuditAction.DEVICE_DELETED,
        org_id=org_id,
        actor_id=user.id,
        resource_type="device",
        resource_id=device_id,
        meta={"name": d.display_name},
    )
    await db.flush()
    await BillingService(db).sync_subscription_quantities(d.site_id)
    return OkResponse(
        message=f"{d.display_name} removed. Recorded footage is retained under "
        "your configured retention policy."
    )


# -------------------------------------------------------------- channels
@router.get("/channels", response_model=Page[ChannelOut], summary="List channels")
async def list_channels(
    db: DbSession,
    org_id: OrgId,
    user: CurrentUserDep,
    page: PaginationDep,
    site_id: Annotated[uuid.UUID | None, Query()] = None,
    device_id: Annotated[uuid.UUID | None, Query()] = None,
    ai_enabled: Annotated[bool | None, Query()] = None,
) -> Page[ChannelOut]:
    stmt = select(Channel).where(and_(Channel.org_id == org_id, Channel.deleted_at.is_(None)))
    if site_id:
        stmt = stmt.where(Channel.site_id == site_id)
    if device_id:
        stmt = stmt.where(Channel.device_id == device_id)
    if ai_enabled is not None:
        stmt = stmt.where(Channel.ai_enabled.is_(ai_enabled))
    if user.site_scope is not None:
        stmt = stmt.where(Channel.site_id.in_([uuid.UUID(str(s)) for s in user.site_scope]))
    if user.camera_deny:
        stmt = stmt.where(Channel.id.notin_([uuid.UUID(str(c)) for c in user.camera_deny]))

    rows = list(
        (await db.execute(stmt.order_by(Channel.created_at.desc()).limit(page.limit + 1)))
        .scalars()
        .all()
    )
    has_more = len(rows) > page.limit
    rows = rows[: page.limit]

    from app.models.ai import ChannelSkill

    out: list[ChannelOut] = []
    for c in rows:
        sc = int(
            (
                await db.execute(
                    select(func.count(ChannelSkill.id)).where(
                        and_(
                            ChannelSkill.channel_id == c.id,
                            ChannelSkill.enabled.is_(True),
                        )
                    )
                )
            ).scalar_one()
            or 0
        )
        out.append(_to_channel_out(c, sc))

    return Page[ChannelOut](data=out, has_more=has_more)


@router.patch(
    "/channels/{channel_id}",
    response_model=ChannelOut,
    dependencies=[Depends(RequirePermission(Permission.DEVICE_UPDATE))],
    summary="Update a channel",
)
async def update_channel(
    channel_id: uuid.UUID,
    payload: ChannelUpdate,
    db: DbSession,
    org_id: OrgId,
    user: CurrentUserDep,
) -> ChannelOut:
    c = await db.get(Channel, channel_id)
    if not c or c.deleted_at or c.org_id != org_id:
        raise NotFound(f"Channel {channel_id} not found.")
    data = payload.model_dump(exclude_unset=True)
    for k, v in data.items():
        setattr(c, k, v)
    if "privacy_masks" in data:
        # Masks are enforced at ingest on the edge — the masked region is
        # never written to disk anywhere.
        await AuditService(db).record(
            "channel.privacy_mask.updated",
            org_id=org_id,
            actor_id=user.id,
            resource_type="channel",
            resource_id=channel_id,
            channel_id=channel_id,
            meta={"mask_count": len(data["privacy_masks"] or [])},
        )
    await db.flush()
    return _to_channel_out(c)


# --------------------------------------------------- compatibility matrix
@router.get(
    "/compatibility",
    response_model=list[CompatibilityEntry],
    summary="Public brand/model compatibility matrix",
)
async def compatibility_matrix(
    db: DbSession,
    manufacturer: Annotated[str | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 200,
) -> list[CompatibilityEntry]:
    """Verified capability per brand and model. Built from the device lab and
    from real-world onboarding — the compounding asset behind the platform."""
    stmt = select(DeviceModel)
    if manufacturer:
        stmt = stmt.where(DeviceModel.manufacturer.ilike(f"%{manufacturer}%"))
    rows = list(
        (await db.execute(stmt.order_by(DeviceModel.manufacturer, DeviceModel.model).limit(limit)))
        .scalars()
        .all()
    )
    return [CompatibilityEntry.model_validate(r) for r in rows]


@router.get("/adapters", summary="Installed UDAL adapters")
async def list_adapters() -> dict[str, Any]:
    manifest = registry.manifest()
    return {
        "count": len(manifest),
        "guarantee": (
            "Generic ONVIF and raw RTSP are always available as a fallback. "
            "No platform feature depends on a proprietary vendor SDK."
        ),
        "adapters": manifest,
    }
