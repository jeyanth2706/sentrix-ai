"""Edge node enrolment, heartbeat, telemetry and store-and-forward sync.

The edge makes **only outbound connections**. There is no inbound port, no
DDNS and no UPnP mapping — which removes the largest enterprise security
objection and the largest consumer support burden.

Authentication uses a short-lived node token obtained by redeeming a
one-time enrolment token. In production the same flow issues an mTLS client
certificate; the bearer path exists so a node can bootstrap behind a proxy
that terminates TLS.
"""

from __future__ import annotations

import hashlib
import secrets
import uuid
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Header, status
from sqlalchemy import and_, func, select

from app.api.deps import CurrentUserDep, DbSession, OrgId, RequirePermission, verify_site_access
from app.core.config import settings
from app.core.exceptions import Conflict, NotFound, Unauthenticated
from app.core.logging import get_logger
from app.core.permissions import Permission
from app.core.security import create_token, decode_token
from app.models.ai import ChannelSkill
from app.models.device import Channel, Device, DeviceTelemetry, EdgeCommand, EdgeNode
from app.models.enums import DeviceState, EdgeCommandKind, EdgeCommandStatus
from app.schemas.common import OkResponse
from app.schemas.device import (
    EdgeCommandOut,
    EdgeCommandResult,
    EdgeEnrollment,
    EdgeHeartbeat,
    EdgeNodeCreate,
    EdgeNodeOut,
    TelemetryBatch,
)
from app.services.audit import AuditService
from app.services.device_health import TERMINAL_STATES as HEALTH_TERMINAL_STATES
from app.services.device_provisioning import DeviceProvisioningService
from app.services.edge_commands import EdgeCommandService
from app.services.edge_discovery import EdgeDiscoveryService

log = get_logger(__name__)
router = APIRouter()

# Capacity per certified SKU. E0 runs on the customer's own PC; E2 is the
# volume appliance; E3 is the factory/hospital tier.
SKU_CAPACITY: dict[str, int] = {"E0": 4, "E1": 12, "E2": 20, "E3": 64, "E4": 256}


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


async def current_edge_node(
    db: DbSession,
    authorization: Annotated[str | None, Header()] = None,
) -> EdgeNode:
    """Resolve the calling edge node from its node token."""
    if not authorization or not authorization.lower().startswith("bearer "):
        raise Unauthenticated("Edge node token required.")
    try:
        payload = decode_token(authorization.split(" ", 1)[1], expected_type="access")
    except Exception as exc:
        raise Unauthenticated(f"Invalid node token: {exc}") from exc

    if payload.get("kind") != "edge_node":
        raise Unauthenticated("This token is not an edge node token.")

    node = await db.get(EdgeNode, uuid.UUID(payload["sub"]))
    if not node:
        raise Unauthenticated("Edge node no longer exists.")
    return node


EdgeNodeDep = Annotated[EdgeNode, Depends(current_edge_node)]


# --------------------------------------------------------------- provisioning
@router.post(
    "/edge/nodes",
    response_model=EdgeEnrollment,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(RequirePermission(Permission.DEVICE_CREATE))],
    summary="Provision an edge node and return its QR enrolment payload",
)
async def create_edge_node(
    payload: EdgeNodeCreate, db: DbSession, org_id: OrgId, user: CurrentUserDep
) -> EdgeEnrollment:
    """Creates the node record and a one-time enrolment token.

    The installer scans the returned QR payload; the appliance redeems it once
    and receives a long-lived node token. Three taps, no typing — which is what
    keeps a 16-camera site inside the ten-minute onboarding budget.
    """
    await verify_site_access(db, payload.site_id, user, org_id)

    raw_token = f"enr_{secrets.token_urlsafe(32)}"
    node = EdgeNode(
        org_id=org_id,
        site_id=payload.site_id,
        name=payload.name,
        sku=payload.sku,
        ai_channel_capacity=SKU_CAPACITY.get(payload.sku, 20),
        enrollment_token=_hash(raw_token),
    )
    db.add(node)
    await db.flush()

    await AuditService(db).record(
        "edge.node.provisioned",
        org_id=org_id,
        actor_id=user.id,
        resource_type="edge_node",
        resource_id=node.id,
        site_id=payload.site_id,
        meta={"sku": payload.sku, "capacity": node.ai_channel_capacity},
    )

    base = settings.VENDOR_URL.replace("https://", "").replace("http://", "")
    return EdgeEnrollment(
        node_id=node.id,
        enrollment_token=raw_token,
        bootstrap_url=f"https://api.{base}/api/v1/edge/enroll",
        qr_payload=f"sentrix://enroll?node={node.id}&token={raw_token}&api=https://api.{base}",
    )


@router.post("/edge/enroll", summary="Redeem an enrolment token (called by the appliance)")
async def enroll(
    node_id: uuid.UUID,
    enrollment_token: str,
    db: DbSession,
    agent_version: str = "1.0.0",
    hardware: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """One-time redemption. The enrolment token is consumed on success so a
    leaked QR code cannot be replayed to impersonate the appliance."""
    node = await db.get(EdgeNode, node_id)
    if not node:
        raise NotFound("Unknown edge node.")
    if not node.enrollment_token:
        raise Conflict(
            "This node has already been enrolled. Re-provision it from the "
            "dashboard if the appliance was replaced."
        )
    if not secrets.compare_digest(node.enrollment_token, _hash(enrollment_token)):
        raise Unauthenticated("Invalid enrolment token.")

    node.enrollment_token = None  # single use
    node.agent_version = agent_version
    node.hardware = hardware or {}
    node.provisioned_at = datetime.now(UTC)
    node.is_online = True
    node.last_heartbeat_at = datetime.now(UTC)
    node.cert_fingerprint = _hash(f"{node.id}:{secrets.token_hex(16)}")[:64]

    token = create_token(
        str(node.id),
        "access",
        org_id=str(node.org_id),
        roles=["edge_node"],
        scopes=["edge:sync"],
        expires_delta=timedelta(days=90),
    )
    # Distinguish a node token from a user token so one can never be used in
    # place of the other.
    from jose import jwt as _jwt

    claims = _jwt.get_unverified_claims(token)
    claims["kind"] = "edge_node"
    token = _jwt.encode(claims, settings.SECRET_KEY, algorithm=settings.JWT_ALGORITHM)

    await AuditService(db).record(
        "edge.node.enrolled",
        org_id=node.org_id,
        actor_type="edge",
        resource_type="edge_node",
        resource_id=node.id,
        site_id=node.site_id,
        meta={"agent_version": agent_version},
    )
    await db.flush()
    log.info("edge_enrolled", node=str(node.id), site=str(node.site_id))

    return {
        "node_token": token,
        "node_id": str(node.id),
        "org_id": str(node.org_id),
        "site_id": str(node.site_id),
        "ai_channel_capacity": node.ai_channel_capacity,
        "heartbeat_interval_s": 15,
        "expires_in_days": 90,
    }


# ----------------------------------------------------------------- runtime
@router.post("/edge/heartbeat", summary="Node heartbeat (returns pending commands)")
async def heartbeat(payload: EdgeHeartbeat, db: DbSession, node: EdgeNodeDep) -> dict[str, Any]:
    """The heartbeat is also the command channel.

    Because the node polls outbound, the cloud can push work (re-probe a
    device, apply config, update models) without any inbound connection.
    """
    now = datetime.now(UTC)
    node.last_heartbeat_at = now
    node.is_online = True
    node.agent_version = payload.agent_version
    node.model_bundle_version = payload.model_bundle_version
    node.cpu_pct = payload.cpu_pct
    node.mem_pct = payload.mem_pct
    node.disk_pct = payload.disk_pct
    node.temperature_c = payload.temperature_c
    node.queue_depth = payload.queue_depth
    node.ai_channels_used = payload.ai_channels_active
    await db.flush()

    commands: list[dict[str, Any]] = []

    # Backpressure: tell the node to slow its upload rather than letting it
    # saturate a shared site link.
    if payload.queue_depth > 5000:
        commands.append(
            {
                "command": "throttle_upload",
                "reason": f"Queue depth {payload.queue_depth} — reducing clip upload rate.",
                "max_kbps": 256,
            }
        )

    if payload.ai_channels_active > node.ai_channel_capacity:
        commands.append(
            {
                "command": "reduce_analysis_fps",
                "reason": (
                    f"{payload.ai_channels_active} AI channels exceed the "
                    f"{node.ai_channel_capacity}-channel capacity of this {node.sku}. "
                    "Degrading frame rate rather than dropping skills."
                ),
                "target_fps": 3,
            }
        )

    if payload.temperature_c and payload.temperature_c > 78:
        commands.append(
            {
                "command": "thermal_throttle",
                "reason": f"Appliance at {payload.temperature_c:.0f}°C — an India-specific "
                "afternoon failure mode. Reducing load to protect the accelerator.",
            }
        )

    # Queued work (discovery, probes, credential verification) is merged into
    # the same array. The advisory commands above are recomputed every poll
    # and safe to lose; these are persisted rows that must not be.
    queued = await EdgeCommandService(db).claim_for_node(node)
    commands.extend(EdgeCommandService.to_wire(c) for c in queued)

    return {
        "acknowledged_at": now.isoformat(),
        "next_heartbeat_s": 15,
        "commands": commands,
        "config_version": node.model_bundle_version or "2026.07",
    }


@router.post(
    "/edge/commands/result",
    status_code=status.HTTP_202_ACCEPTED,
    summary="Return the outcome of a queued command",
)
async def submit_command_result(
    payload: EdgeCommandResult, db: DbSession, node: EdgeNodeDep
) -> dict[str, Any]:
    """The acknowledgement half of the command channel.

    Before this existed, commands were fire-and-forget: nothing recorded
    whether a node ran the work or what it found. Discovery results arrive
    here and are folded into the job the installer is polling.

    Scoped to the node that owns the command, not merely to the organisation,
    so one site's node cannot acknowledge or read another site's work.
    """
    svc = EdgeCommandService(db)
    cmd = await svc.get_for_node(payload.command_id, node)
    if cmd is None:
        raise NotFound("Command not found for this node.")

    if cmd.status in (str(EdgeCommandStatus.SUCCEEDED), str(EdgeCommandStatus.FAILED)):
        # Duplicate acknowledgement after a retried upload. Idempotent.
        return {"accepted": True, "duplicate": True, "status": cmd.status}

    await svc.complete(cmd, ok=payload.ok, result=payload.result, error=payload.error)

    if cmd.kind == str(EdgeCommandKind.DISCOVER) and cmd.job_id:
        await EdgeDiscoveryService(db).ingest_results(
            job_id=cmd.job_id,
            node=node,
            ok=payload.ok,
            result=payload.result,
            error=payload.error,
        )

    return {"accepted": True, "duplicate": False, "status": cmd.status}


@router.get(
    "/edge/commands/{command_id}/credentials",
    summary="Fetch the credentials for a queued command (called by the node)",
)
async def fetch_command_credentials(
    command_id: uuid.UUID, db: DbSession, node: EdgeNodeDep
) -> dict[str, Any]:
    """Hand the device password to the node that must use it.

    Credentials are stored encrypted in the command payload and are never
    included in the heartbeat response, so they do not end up in request
    logs, database dumps, or an operator's view of the queue. The node
    fetches them here instead: authenticated with its own token, scoped to a
    single command it owns, and only while that command is still live.
    """
    svc = EdgeCommandService(db)
    cmd = await svc.get_for_node(command_id, node)
    if cmd is None:
        raise NotFound("Command not found for this node.")
    if cmd.status in (str(EdgeCommandStatus.SUCCEEDED), str(EdgeCommandStatus.FAILED)):
        raise NotFound("This command has already been completed.")
    if cmd.expires_at and cmd.expires_at < datetime.now(UTC):
        raise NotFound("This command has expired.")

    creds = DeviceProvisioningService(db).reveal_for_node(cmd)
    # Deliberately not audited with the value, and never logged.
    log.info(
        "edge_command_credentials_fetched",
        command_id=str(cmd.id),
        node_id=str(node.id),
        kind=cmd.kind,
    )
    return creds


@router.get(
    "/edge/nodes/{node_id}/commands",
    response_model=list[EdgeCommandOut],
    dependencies=[Depends(RequirePermission(Permission.DEVICE_READ))],
    summary="Inspect the command queue for a node",
)
async def list_node_commands(
    node_id: uuid.UUID,
    db: DbSession,
    org_id: OrgId,
    limit: int = 50,
) -> list[EdgeCommandOut]:
    """Operator view of queued/dispatched work — used when an installer
    reports that a scan 'did nothing'."""
    node = await db.get(EdgeNode, node_id)
    if not node or node.org_id != org_id:
        raise NotFound(f"Edge node {node_id} not found in this organisation.")
    rows = list(
        (
            await db.execute(
                select(EdgeCommand)
                .where(EdgeCommand.node_id == node_id)
                .order_by(EdgeCommand.created_at.desc())
                .limit(min(limit, 200))
            )
        )
        .scalars()
        .all()
    )
    out: list[EdgeCommandOut] = []
    for r in rows:
        item = EdgeCommandOut.model_validate(r)
        # Never expose credential material to an operator view, even encrypted.
        item.payload = DeviceProvisioningService.redact(item.payload)
        out.append(item)
    return out


@router.get("/edge/config", summary="Pull the channel and skill configuration for this site")
async def edge_config(db: DbSession, node: EdgeNodeDep) -> dict[str, Any]:
    """Everything the node needs to run the cascade locally.

    The node caches this and keeps working through a total cloud outage — a
    site with a dead internet link is still a working security system.
    """
    channels = list(
        (
            await db.execute(
                select(Channel).where(
                    and_(
                        Channel.site_id == node.site_id,
                        Channel.deleted_at.is_(None),
                    )
                )
            )
        )
        .scalars()
        .all()
    )

    out: list[dict[str, Any]] = []
    for ch in channels:
        skills = list(
            (
                await db.execute(
                    select(ChannelSkill).where(
                        and_(
                            ChannelSkill.channel_id == ch.id,
                            ChannelSkill.enabled.is_(True),
                        )
                    )
                )
            )
            .scalars()
            .all()
        )
        device = await db.get(Device, ch.device_id)
        out.append(
            {
                "channel_id": str(ch.id),
                "device_id": str(ch.device_id),
                "name": ch.display_name,
                "channel_index": ch.channel_index,
                "adapter_id": device.adapter_id if device else None,
                "ip_address": device.ip_address if device else None,
                "quirks": (device.quirks if device else []) or [],
                "main_stream": ch.main_stream,
                "sub_stream": ch.sub_stream,
                "analysis_fps": ch.analysis_fps,
                # Masked regions are enforced at ingest and never written to
                # disk anywhere — that is why they ship in the node config.
                "privacy_masks": ch.privacy_masks or [],
                "calibration_until": (
                    ch.calibration_until.isoformat() if ch.calibration_until else None
                ),
                "skills": [
                    {
                        "skill_id": s.skill_id,
                        "config": s.config or {},
                        "confidence_threshold": s.auto_threshold or s.confidence_threshold,
                        "severity": s.severity,
                        "schedule": s.schedule,
                        "alert_budget_day": s.alert_budget_day,
                    }
                    for s in skills
                ],
            }
        )

    return {
        "site_id": str(node.site_id),
        "config_version": datetime.now(UTC).strftime("%Y%m%d%H%M"),
        "channels": out,
        "ai_channel_capacity": node.ai_channel_capacity,
        "upload": {
            "max_fraction_of_link": 0.30,
            "clip_pre_roll_s": 8,
            "clip_post_roll_s": 12,
        },
    }


@router.post(
    "/edge/telemetry",
    status_code=status.HTTP_202_ACCEPTED,
    summary="Push device telemetry (batched)",
)
async def push_telemetry(batch: TelemetryBatch, db: DbSession, node: EdgeNodeDep) -> dict[str, int]:
    device = await db.get(Device, batch.device_id)
    # Site-scoped, not merely org-scoped: a node compromised at one branch
    # must not be able to write health history for cameras at another branch
    # of the same customer, which would let it forge "offline" for a site it
    # cannot even see.
    if not device or device.org_id != node.org_id or device.site_id != node.site_id:
        raise NotFound("Device not found for this node.")
    if device.deleted_at is not None:
        raise NotFound("Device not found for this node.")

    for point in batch.points:
        db.add(
            DeviceTelemetry(
                ts=point.ts,
                org_id=node.org_id,
                site_id=node.site_id,
                device_id=batch.device_id,
                channel_id=batch.channel_id,
                reachable=point.reachable,
                rtt_ms=point.rtt_ms,
                packet_loss_pct=point.packet_loss_pct,
                stream_fps=point.stream_fps,
                stream_bitrate_kbps=point.stream_bitrate_kbps,
                blur_score=point.blur_score,
                disk_used_pct=point.disk_used_pct,
                temperature_c=point.temperature_c,
                ir_active=point.ir_active,
                recording_ok=point.recording_ok,
            )
        )

    # Device state follows observed reachability, so the dashboard reflects
    # reality rather than the last thing a human clicked.
    # Only points that actually carry a reachability verdict may move state;
    # a batch of pure image-quality samples says nothing about liveness.
    latest = next(
        (p for p in reversed(batch.points) if p.reachable is not None),
        None,
    )
    if latest is not None:
        # A decommissioned camera, or one still mid-onboarding, must not be
        # dragged into ACTIVE by a stray telemetry batch from an agent that
        # has not caught up with the removal.
        if device.state not in HEALTH_TERMINAL_STATES:
            device.last_seen_at = latest.ts if latest.reachable else device.last_seen_at
            new_state = DeviceState.ACTIVE if latest.reachable else DeviceState.OFFLINE
            if device.state != new_state:
                device.state = new_state
                device.state_changed_at = datetime.now(UTC)

    await db.flush()
    return {"accepted": len(batch.points)}


@router.get(
    "/edge/nodes",
    response_model=list[EdgeNodeOut],
    dependencies=[Depends(RequirePermission(Permission.DEVICE_READ))],
    summary="List edge nodes",
)
async def list_nodes(db: DbSession, org_id: OrgId) -> list[EdgeNodeOut]:
    rows = list(
        (await db.execute(select(EdgeNode).where(EdgeNode.org_id == org_id))).scalars().all()
    )
    # A node is only "online" if it checked in recently; a stale flag is worse
    # than no flag.
    cutoff = datetime.now(UTC) - timedelta(seconds=90)
    for n in rows:
        if n.last_heartbeat_at and n.last_heartbeat_at < cutoff:
            n.is_online = False
    return [EdgeNodeOut.model_validate(n) for n in rows]


@router.delete(
    "/edge/nodes/{node_id}",
    response_model=OkResponse,
    dependencies=[Depends(RequirePermission(Permission.DEVICE_DELETE))],
    summary="Decommission an edge node",
)
async def delete_node(
    node_id: uuid.UUID, db: DbSession, org_id: OrgId, user: CurrentUserDep
) -> OkResponse:
    node = await db.get(EdgeNode, node_id)
    if not node or node.org_id != org_id:
        raise NotFound("Edge node not found.")

    attached = int(
        (
            await db.execute(
                select(func.count(Device.id)).where(
                    and_(Device.edge_node_id == node_id, Device.deleted_at.is_(None))
                )
            )
        ).scalar_one()
        or 0
    )
    if attached:
        raise Conflict(
            f"{attached} device(s) are still bound to this node. Reassign them "
            "before decommissioning, or those cameras will stop being analysed."
        )

    await db.delete(node)
    await AuditService(db).record(
        "edge.node.decommissioned",
        org_id=org_id,
        actor_id=user.id,
        resource_type="edge_node",
        resource_id=node_id,
    )
    return OkResponse(message=f"Edge node '{node.name}' decommissioned.")
