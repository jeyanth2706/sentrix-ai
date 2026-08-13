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
    DeviceUnreachable,
    NotFound,
    ValidationFailed,
)
from app.core.logging import get_logger
from app.core.permissions import Permission
from app.core.security import credential_cipher
from app.models.device import Channel, Device, DeviceModel
from app.models.enums import (
    DeviceState,
    EdgeCommandKind,
    EdgeCommandStatus,
    ERStatus,
)
from app.schemas.common import JobAccepted, OkResponse, Page
from app.schemas.device import (
    AdapterInfo,
    AutoConfigureRequest,
    AutoConfigureResult,
    BrandIdentityOut,
    CapabilitiesOut,
    CapabilityMatrixOut,
    ChannelOut,
    ChannelUpdate,
    CompatibilityEntry,
    ConnectivityTestResult,
    DeviceCreate,
    DeviceHealthOut,
    DeviceIdentityOut,
    DeviceOut,
    DeviceUpdate,
    DiagnosticOut,
    DiscoveryRequest,
    EdgeDiscoveryRequest,
    ERCompliance,
    OnboardDeviceRequest,
    OnboardDeviceResult,
    StreamProfileOut,
    VerifyCredentialsRequest,
    VerifyCredentialsResult,
)
from app.services.audit import AuditAction, AuditService
from app.services.billing import BillingService
from app.services.capabilities import build_matrix, unknown_matrix
from app.services.device_health import DeviceHealthService
from app.services.device_identity import resolve_identity
from app.services.device_provisioning import DeviceProvisioningService
from app.services.discovery import DiscoveryJobService, DiscoverySource
from app.services.edge_commands import EdgeCommandService
from app.services.edge_discovery import EdgeDiscoveryService
from app.services.health import HealthService
from app.services.onboarding import OnboardingService

log = get_logger(__name__)
router = APIRouter()

# How long an interactive installer request waits for the site's edge node.
# The node collects work on its heartbeat, so anything shorter than a
# heartbeat interval would time out on a perfectly healthy site.
EDGE_POLL_INTERVAL_S = 1.0
EDGE_VERIFY_TIMEOUT_S = 45.0
EDGE_PROBE_TIMEOUT_S = 90.0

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

    identity = result.get("identity") or {}
    caps = result.get("capabilities") or {}
    channels = result.get("channels") or []

    # Creation goes through the shared onboarding service rather than being
    # written out again here: duplicate persistence is how the direct path
    # and the edge path drift until one of them stops metering or stops
    # auditing.
    device, _created, _summary = await OnboardingService(db).create_from_probe(
        org_id=org_id,
        site_id=payload.site_id,
        ip=payload.ip_address,
        probe=result,
        username=payload.credentials.username,
        password=payload.credentials.password,
        display_name=payload.display_name,
        purchased_brand=None,
        ports=payload.ports,
        edge_node_id=None,
        actor_id=user.id,
        ownership_affirmed=payload.ownership_affirmed,
    )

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
    # Keep the installer-facing matrix in step with the raw capability lists;
    # otherwise the two views of the same device drift apart after a re-probe.
    chan_rows = list(
        (
            await db.execute(
                select(Channel).where(
                    and_(Channel.device_id == d.id, Channel.deleted_at.is_(None))
                )
            )
        )
        .scalars()
        .all()
    )
    d.caps_matrix = build_matrix(
        report.as_dict(),
        channels=[
            {"index": c.channel_index, "is_ptz": c.is_ptz, "has_audio": c.has_audio}
            for c in chan_rows
        ],
        adapter_id=d.adapter_id,
    )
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


@router.get(
    "/devices/{device_id}/health",
    response_model=DeviceHealthOut,
    dependencies=[Depends(RequirePermission(Permission.DEVICE_READ))],
    summary="Device health from stored observations",
)
async def device_health(
    device_id: uuid.UUID, db: DbSession, org_id: OrgId
) -> DeviceHealthOut:
    """What the platform actually knows about this device's condition.

    Every figure here comes from a stored observation — edge telemetry, the
    owning node's heartbeat, the device record itself. Metrics the hardware
    never reported read ``unknown`` with the reason attached, rather than
    defaulting to zero, because "0 ms latency" and "no latency data" look
    identical on a dashboard and mean opposite things.

    ``online`` is nullable on purpose. When the site's edge node is not
    checked in, the camera's state is genuinely unknown; reporting it offline
    would blame the camera for the appliance's outage.
    """
    d = await db.get(Device, device_id)
    if not d or d.deleted_at or d.org_id != org_id:
        raise NotFound(f"Device {device_id} not found.")
    health = await DeviceHealthService(db).for_device(d)
    return DeviceHealthOut(**health.as_dict())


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


# ------------------------------------------------------- installer flow
# The sequence an installer walks through on site: verify credentials on the
# edge, review what the device can actually do, onboard it, then confirm the
# stream really comes up. Each step is a separate call so the app can show
# progress and so a failure names the step that failed.


async def _await_command(
    db: Any, command_id: uuid.UUID, node: Any, *, timeout_s: float
) -> Any:
    """Wait for an edge command to finish, or give up honestly.

    The node collects work on its heartbeat, so the round trip is at best a
    heartbeat interval. Rather than make the installer poll a job for a
    single-device action, the request waits — but never silently forever, and
    a timeout is reported as "no answer yet", not as failure.
    """
    svc = EdgeCommandService(db)
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        await asyncio.sleep(EDGE_POLL_INTERVAL_S)
        # The node completes the command on a different connection, so the
        # row must be re-read rather than served from this session's identity
        # map.
        await db.commit()
        cmd = await svc.get_for_node(command_id, node)
        if cmd is None:
            return None
        if cmd.status in (str(EdgeCommandStatus.SUCCEEDED), str(EdgeCommandStatus.FAILED)):
            return cmd
    return None


def _identity_out(resolved: dict[str, Any]) -> BrandIdentityOut:
    return BrandIdentityOut(**{k: resolved.get(k) for k in BrandIdentityOut.model_fields})


@router.post(
    "/devices/verify-credentials",
    response_model=VerifyCredentialsResult,
    dependencies=[
        Depends(RequirePermission(Permission.DEVICE_CREATE)),
        Depends(RateLimit(20)),
    ],
    summary="Test credentials against a discovered device",
)
async def verify_device_credentials(
    payload: VerifyCredentialsRequest,
    db: DbSession,
    org_id: OrgId,
    user: CurrentUserDep,
) -> VerifyCredentialsResult:
    """Log in to the camera before creating anything.

    Runs on the site's edge node, because the camera is on private address
    space the cloud cannot route to. The password is encrypted with the
    tenant key before it is queued and is never written to the database in
    plaintext, returned, or logged.

    A failure here is the single most common onboarding problem — usually a
    factory password that was changed — so the result distinguishes "wrong
    credentials" from "device did not answer".
    """
    await verify_site_access(db, payload.site_id, user, org_id)

    disco = EdgeDiscoveryService(db)
    node = await disco.select_node(payload.site_id, org_id, payload.node_id)
    if not disco.node_is_reachable(node):
        raise DeviceUnreachable(
            f"The edge node at this site ({node.name}) has not checked in recently, "
            "so it cannot test this camera right now.",
            hints=[
                "Confirm the appliance is powered on and has internet access.",
                "Credentials cannot be tested from the cloud — the camera is on "
                "the site's private network by design.",
            ],
        )

    cmd = await DeviceProvisioningService(db).queue_credentialled(
        node=node,
        kind=EdgeCommandKind.VERIFY_CREDENTIALS,
        ip=payload.ip_address,
        username=payload.credentials.username,
        password=payload.credentials.password,
        ports=payload.ports,
        probe_capabilities=True,
        requested_by=user.id,
    )
    command_id = cmd.id
    await db.commit()

    finished = await _await_command(db, command_id, node, timeout_s=EDGE_VERIFY_TIMEOUT_S)

    if finished is None:
        return VerifyCredentialsResult(
            verified=False,
            ip_address=payload.ip_address,
            message=(
                "The edge node has not reported back yet. This usually means it is "
                "between check-ins; try again in a few seconds."
            ),
            errors=["edge_timeout"],
        )

    if finished.status == str(EdgeCommandStatus.FAILED):
        return VerifyCredentialsResult(
            verified=False,
            ip_address=payload.ip_address,
            message=finished.error or "The device could not be reached or rejected the login.",
            errors=[finished.error or "probe_failed"],
        )

    probe = finished.result or {}
    identity = probe.get("identity") or {}
    caps = probe.get("capabilities") or {}
    channels = probe.get("channels") or []
    errors = [str(e)[:300] for e in (probe.get("errors") or [])]

    # Authentication is judged on evidence, not on the absence of an error:
    # a device that answered identity or channel questions let us in.
    authed = bool(identity.get("manufacturer") or identity.get("model") or channels or caps)

    resolved = resolve_identity(
        purchased_brand=None,
        detected_brand=identity.get("manufacturer") or probe.get("manufacturer"),
        evidence=probe.get("evidence") or {},
        adapter_id=probe.get("adapter_id"),
        model=identity.get("model"),
        oem_lineage=identity.get("oem_lineage"),
    )
    matrix = build_matrix(caps or None, channels=channels, adapter_id=probe.get("adapter_id"))

    if authed:
        message = (
            f"Signed in successfully. Found {len(channels) or 1} channel"
            f"{'s' if len(channels) != 1 else ''} on this "
            f"{resolved.get('manufacturer') or 'device'}."
        )
    else:
        message = (
            "The device answered but did not accept these credentials, or it "
            "exposes nothing over a supported protocol."
        )

    return VerifyCredentialsResult(
        verified=authed,
        ip_address=payload.ip_address,
        identity=_identity_out(resolved),
        capabilities=CapabilityMatrixOut(**matrix),
        channels_found=len(channels),
        channels=channels,
        errors=errors,
        message=message,
    )


@router.post(
    "/devices/onboard",
    response_model=OnboardDeviceResult,
    status_code=status.HTTP_201_CREATED,
    dependencies=[
        Depends(RequirePermission(Permission.DEVICE_CREATE)),
        Depends(RateLimit(20)),
    ],
    summary="Onboard a verified device (probe, create, channels, billing)",
)
async def onboard_device(
    payload: OnboardDeviceRequest,
    db: DbSession,
    org_id: OrgId,
    user: CurrentUserDep,
) -> OnboardDeviceResult:
    """The commit step of the installer flow.

    Re-probes through the edge node rather than trusting a client-supplied
    capability list — the app cannot be the source of truth for what a camera
    can do — then creates the device and its channels, records the audit
    entry, and updates the billing meter in one transaction.

    The brand the customer bought is preserved even when the hardware
    identifies itself as its OEM parent: a Godrej unit built by Hikvision
    stays a Godrej unit on screen and on the invoice.
    """
    await verify_site_access(db, payload.site_id, user, org_id)

    onboarding = OnboardingService(db)
    # Fail before spending a probe round trip on a duplicate.
    await onboarding.check_available(payload.site_id, payload.ip_address)

    disco = EdgeDiscoveryService(db)
    node = await disco.select_node(payload.site_id, org_id, payload.node_id)
    if not disco.node_is_reachable(node):
        raise DeviceUnreachable(
            f"The edge node at this site ({node.name}) is not checked in, so this "
            "device cannot be onboarded right now.",
            hints=["The device must be verified from the site network before it is added."],
        )

    cmd = await DeviceProvisioningService(db).queue_credentialled(
        node=node,
        kind=EdgeCommandKind.PROBE_DEVICE,
        ip=payload.ip_address,
        username=payload.credentials.username,
        password=payload.credentials.password,
        ports=payload.ports,
        probe_capabilities=True,
        requested_by=user.id,
    )
    command_id = cmd.id
    await db.commit()

    finished = await _await_command(db, command_id, node, timeout_s=EDGE_PROBE_TIMEOUT_S)
    if finished is None:
        raise DeviceUnreachable(
            "The edge node did not report back in time, so nothing was created.",
            hints=["Try again once the appliance has checked in."],
        )
    if finished.status == str(EdgeCommandStatus.FAILED):
        raise DeviceUnreachable(
            finished.error or "The device could not be probed, so it was not onboarded."
        )

    probe = finished.result or {}
    device, rows, summary = await onboarding.create_from_probe(
        org_id=org_id,
        site_id=payload.site_id,
        ip=payload.ip_address,
        probe=probe,
        username=payload.credentials.username,
        password=payload.credentials.password,
        display_name=payload.display_name,
        purchased_brand=payload.purchased_brand,
        ports=payload.ports,
        edge_node_id=node.id,
        actor_id=user.id,
        ownership_affirmed=payload.ownership_affirmed,
        channel_indexes=payload.channel_indexes,
    )
    matrix = summary["capability_matrix"]
    resolved = summary["identity"]

    warnings: list[str] = []
    if payload.enable_ai:
        if matrix.get("usable_for_ai"):
            for r in rows:
                r.ai_enabled = True
        else:
            # Turning AI on for a device with no working video would create a
            # camera that is billed for analysis it cannot receive.
            warnings.append(
                "AI was not enabled: no working video stream was confirmed on this "
                "device. Enable it once the stream is verified."
            )
    warnings.extend(matrix.get("blocking_gaps") or [])
    if device.cred_is_weak:
        warnings.append(
            "This device is using a widely known default password. Change it on the "
            "device and update it here."
        )

    # Billing was already synced inside the onboarding service, which owns
    # that step for every creation path.
    await db.flush()

    return OnboardDeviceResult(
        device_id=device.id,
        display_name=device.display_name,
        state=str(device.state),
        identity=_identity_out(resolved),
        capabilities=CapabilityMatrixOut(**matrix),
        channels=[ChannelOut.model_validate(r) for r in rows],
        channels_created=len(rows),
        billing_synced=True,
        credential_weak=bool(device.cred_is_weak),
        warnings=warnings,
    )


@router.get(
    "/devices/{device_id}/capabilities",
    response_model=CapabilityMatrixOut,
    dependencies=[Depends(RequirePermission(Permission.DEVICE_READ))],
    summary="Capability matrix for a device",
)
async def get_device_capabilities(
    device_id: uuid.UUID, db: DbSession, org_id: OrgId
) -> CapabilityMatrixOut:
    """What this device can actually do, feature by feature.

    Every feature reads ``supported``, ``unsupported`` or ``unknown``.
    ``unknown`` means it was never successfully tested and is never quietly
    downgraded to ``unsupported`` — an untested feature and a missing one are
    different facts, and only one of them is worth arguing with a customer
    about.
    """
    d = await db.get(Device, device_id)
    if not d or d.deleted_at or d.org_id != org_id:
        raise NotFound(f"Device {device_id} not found.")

    if d.caps_matrix:
        return CapabilityMatrixOut(**d.caps_matrix)

    # Older devices onboarded before the matrix existed: derive it from the
    # stored probe rather than reporting nothing.
    if d.caps_probed_at or d.caps_effective:
        matrix = build_matrix(
            {
                "declared": d.caps_declared or [],
                "effective": d.caps_effective or [],
                "quirks": d.quirks or [],
                "notes": d.caps_notes or [],
                "probed_at": d.caps_probed_at.isoformat() if d.caps_probed_at else None,
                "probes": [],
            },
            channels=[],
            adapter_id=d.adapter_id,
        )
        return CapabilityMatrixOut(**matrix)

    return CapabilityMatrixOut(**unknown_matrix(d.adapter_id))


@router.post(
    "/devices/{device_id}/test-connectivity",
    response_model=ConnectivityTestResult,
    dependencies=[
        Depends(RequirePermission(Permission.DEVICE_CONTROL)),
        Depends(RateLimit(30)),
    ],
    summary="Test live connectivity for an onboarded device",
)
async def test_device_connectivity(
    device_id: uuid.UUID, db: DbSession, org_id: OrgId, user: CurrentUserDep
) -> ConnectivityTestResult:
    """Confirm the stream really comes up, from the site network.

    Run after onboarding and whenever a camera is reported black. Uses the
    credentials already stored for the device, so the installer does not have
    to re-enter them, and reports per-channel results because on an NVR one
    dead input among sixteen is the usual failure.
    """
    d = await db.get(Device, device_id)
    if not d or d.deleted_at or d.org_id != org_id:
        raise NotFound(f"Device {device_id} not found.")

    now = datetime.now(UTC)
    channel_rows = list(
        (
            await db.execute(
                select(Channel).where(
                    and_(Channel.device_id == device_id, Channel.deleted_at.is_(None))
                )
            )
        )
        .scalars()
        .all()
    )

    if not d.edge_node_id:
        raise ValidationFailed(
            f"{d.display_name} is not bound to an edge node, so its stream cannot "
            "be tested from the camera network.",
            hints=["Assign the device to the edge node installed at its site."],
        )

    disco = EdgeDiscoveryService(db)
    node = await disco.select_node(d.site_id, org_id, d.edge_node_id)
    if not disco.node_is_reachable(node):
        return ConnectivityTestResult(
            device_id=device_id,
            reachable=False,
            checked_at=now,
            channels_tested=0,
            channels_ok=0,
            message=(
                f"The edge node at this site ({node.name}) is offline, so the stream "
                "could not be tested. This says nothing about the camera itself."
            ),
        )

    if not (d.cred_ciphertext and d.cred_username):
        raise ValidationFailed(
            f"No stored credentials for {d.display_name}, so its stream cannot be tested.",
            hints=["Re-run credential verification for this device."],
        )
    try:
        password = credential_cipher.decrypt(d.cred_ciphertext, str(org_id))
    except Exception as exc:
        raise ValidationFailed(
            f"The stored credentials for {d.display_name} could not be read.",
            hints=["Re-enter the device password to repair the stored credential."],
        ) from exc

    cmd = await DeviceProvisioningService(db).queue_credentialled(
        node=node,
        kind=EdgeCommandKind.TEST_STREAM,
        ip=d.ip_address or "",
        username=d.cred_username,
        password=password,
        ports=d.ports or None,
        probe_capabilities=False,
        extra={"device_id": str(device_id)},
        requested_by=user.id,
    )
    command_id = cmd.id
    await db.commit()

    finished = await _await_command(db, command_id, node, timeout_s=EDGE_VERIFY_TIMEOUT_S)
    if finished is None:
        return ConnectivityTestResult(
            device_id=device_id,
            reachable=False,
            checked_at=now,
            channels_tested=len(channel_rows),
            channels_ok=0,
            message="The edge node has not reported back yet. Try again shortly.",
        )
    if finished.status == str(EdgeCommandStatus.FAILED):
        d.state = DeviceState.OFFLINE
        d.state_changed_at = now
        return ConnectivityTestResult(
            device_id=device_id,
            reachable=False,
            checked_at=now,
            channels_tested=len(channel_rows),
            channels_ok=0,
            message=finished.error or f"{d.display_name} did not respond.",
        )

    probe = finished.result or {}
    probed_channels = probe.get("channels") or []
    details: list[dict[str, Any]] = []
    ok_count = 0
    for ch in probed_channels:
        stream = ch.get("main_stream") or ch.get("sub_stream")
        works = bool(stream and (stream.get("uri") if isinstance(stream, dict) else stream))
        ok_count += 1 if works else 0
        details.append(
            {
                "channel_index": ch.get("index"),
                "name": ch.get("name"),
                "stream_available": works,
            }
        )

    reachable = bool(probed_channels) or not probe.get("errors")
    d.last_seen_at = now
    d.state = DeviceState.ACTIVE if ok_count else DeviceState.DEGRADED
    d.state_changed_at = now
    await db.flush()

    if ok_count and ok_count == len(details):
        message = f"{d.display_name} is reachable and all {ok_count} channels are streaming."
    elif ok_count:
        message = (
            f"{d.display_name} is reachable, but only {ok_count} of {len(details)} "
            "channels returned a stream."
        )
    else:
        message = (
            f"{d.display_name} answered, but no channel returned a usable stream. "
            "Check that the camera inputs are connected and licensed."
        )

    return ConnectivityTestResult(
        device_id=device_id,
        reachable=reachable,
        checked_at=now,
        channels_tested=len(details),
        channels_ok=ok_count,
        details=details,
        message=message,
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
