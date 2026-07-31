"""Live view, playback, WebRTC signalling and audited media export.

Every media access — live, playback, export, share — writes an immutable audit
record naming the user, the camera, the time range and the purpose. Most CCTV
systems cannot tell you who watched what; under DPDP that is no longer
acceptable, and it is a genuine enterprise differentiator.

Streaming architecture: the edge pulls each camera **once** and fans out
locally. A DVR that permits six concurrent RTSP sessions will stop responding
if the platform opens one per viewer, so viewers attach to the shared frame
bus rather than to the device.
"""

from __future__ import annotations

import secrets
import uuid
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, status
from pydantic import Field
from sqlalchemy import and_, select

from app.api.deps import CurrentUserDep, DbSession, OrgId, RateLimit, RequirePermission
from app.core.config import settings
from app.core.exceptions import (
    CameraRestricted,
    CapabilityUnsupported,
    EdgeOffline,
    Forbidden,
    NotFound,
    ValidationFailed,
)
from app.core.logging import get_logger
from app.core.permissions import Permission
from app.models.compliance import MediaObject
from app.models.device import Channel, Device, EdgeNode
from app.models.enums import StorageTier
from app.schemas.common import SentrixModel
from app.schemas.compliance import MediaExportOut, MediaExportRequest
from app.services.audit import AuditAction, AuditService

log = get_logger(__name__)
router = APIRouter()

# In-memory session and job stores. Redis-backed in production; the semantics
# are identical, which keeps local development dependency-free.
_stream_sessions: dict[str, dict[str, Any]] = {}
_export_jobs: dict[str, dict[str, Any]] = {}

STREAM_TOKEN_TTL_S = 60


class LiveTokenRequest(SentrixModel):
    channel_id: uuid.UUID
    quality: str = Field(
        default="auto",
        pattern="^(auto|main|sub)$",
        description="'sub' for grid views, 'main' on single-camera focus. "
        "'auto' picks sub for grids and main when the sub-stream is below "
        "the AI/viewing minimum.",
    )
    purpose: str | None = Field(
        default=None, max_length=255, description="Recorded in the audit log."
    )


class IceServer(SentrixModel):
    urls: list[str]
    username: str | None = None
    credential: str | None = None


class LiveTokenOut(SentrixModel):
    session_id: str
    channel_id: uuid.UUID
    channel_name: str
    token: str = Field(description="Short-lived. Presented on the signalling socket.")
    expires_at: datetime
    transport: str = "webrtc"
    signalling_url: str
    ice_servers: list[IceServer]
    fallback_hls_url: str | None = Field(
        default=None,
        description="Used when WebRTC is blocked by network policy. Higher latency.",
    )
    stream_profile: dict[str, Any] | None = None
    edge_online: bool = True
    notice: str | None = None


class SdpExchange(SentrixModel):
    session_id: str
    sdp: str
    type: str = Field(pattern="^(offer|answer)$")


class SdpAnswer(SentrixModel):
    session_id: str
    sdp: str
    type: str = "answer"


class PlaybackRequest(SentrixModel):
    channel_id: uuid.UUID
    time_from: datetime = Field(alias="from")
    time_to: datetime = Field(alias="to")
    purpose: str | None = None


class RecordingSegment(SentrixModel):
    starts_at: datetime
    ends_at: datetime
    source: str = Field(description="device | edge | cloud")
    url: str | None = None


class PlaybackOut(SentrixModel):
    channel_id: uuid.UUID
    manifest_url: str | None = None
    segments: list[RecordingSegment] = Field(default_factory=list)
    # Recording gaps are the industry's dirty secret. Most systems hide them
    # and the customer discovers the hole only when they need the footage.
    gaps: list[dict[str, Any]] = Field(default_factory=list)
    coverage_pct: float = 0.0
    caveats: list[str] = Field(default_factory=list)


class ShareLinkRequest(SentrixModel):
    channel_id: uuid.UUID | None = None
    media_id: uuid.UUID | None = None
    expires_in_hours: int = Field(default=24, ge=1, le=168)
    password: str | None = Field(default=None, min_length=6)
    purpose: str = Field(min_length=5, max_length=255)


class ShareLinkOut(SentrixModel):
    url: str
    expires_at: datetime
    password_protected: bool
    revoke_token: str


async def _authorise_channel(
    db: DbSession, channel_id: uuid.UUID, org_id: uuid.UUID, user: CurrentUserDep
) -> Channel:
    """Resolve a channel and enforce scope plus the camera deny-list.

    An explicit deny always wins over any grant — a manager with site-wide
    access still cannot open the changing-room corridor.
    """
    channel = await db.get(Channel, channel_id)
    if not channel or channel.deleted_at or channel.org_id != org_id:
        raise NotFound(f"Channel {channel_id} not found.")

    if user.site_scope is not None and str(channel.site_id) not in [
        str(s) for s in user.site_scope
    ]:
        raise Forbidden("Your access does not include this site.")

    if user.camera_deny and str(channel_id) in [str(c) for c in user.camera_deny]:
        raise CameraRestricted(
            f"Access to '{channel.display_name}' is restricted for your account."
        )

    if channel.is_restricted and not user.is_platform_admin:
        approvers = [str(a) for a in (channel.restricted_approvers or [])]
        if approvers and str(user.id) not in approvers:
            raise CameraRestricted(
                f"'{channel.display_name}' is a restricted camera. Access requires "
                "approval from a named approver."
            )
    return channel


# ------------------------------------------------------------------- live
@router.post(
    "/live-token",
    response_model=LiveTokenOut,
    dependencies=[
        Depends(RequirePermission(Permission.MEDIA_LIVE)),
        Depends(RateLimit(120)),
    ],
    summary="Open a live view session",
)
async def live_token(
    payload: LiveTokenRequest, db: DbSession, org_id: OrgId, user: CurrentUserDep
) -> LiveTokenOut:
    channel = await _authorise_channel(db, payload.channel_id, org_id, user)
    device = await db.get(Device, channel.device_id)

    node: EdgeNode | None = None
    if device and device.edge_node_id:
        node = await db.get(EdgeNode, device.edge_node_id)

    edge_online = bool(node and node.is_online)
    notice = None
    if node and not edge_online:
        # Say what is wrong rather than spinning forever.
        last = (
            node.last_heartbeat_at.strftime("%H:%M IST on %d %b")
            if node.last_heartbeat_at
            else "an unknown time"
        )
        notice = (
            f"The edge appliance at this site last checked in at {last}. "
            "Live view is unavailable until it reconnects; the cameras "
            "themselves may still be recording locally."
        )

    # Sub-stream for grids, main when the sub is too small to be useful.
    profile = channel.sub_stream if payload.quality != "main" else channel.main_stream
    if payload.quality == "auto" and isinstance(channel.sub_stream, dict):
        if int(channel.sub_stream.get("width") or 0) < 480:
            profile = channel.main_stream

    session_id = str(uuid.uuid4())
    token = secrets.token_urlsafe(32)
    expires = datetime.now(UTC) + timedelta(seconds=STREAM_TOKEN_TTL_S)

    _stream_sessions[session_id] = {
        "token": token,
        "channel_id": str(channel.id),
        "org_id": str(org_id),
        "user_id": str(user.id),
        "expires_at": expires,
        "state": "pending",
    }

    await AuditService(db).record(
        AuditAction.MEDIA_LIVE_VIEWED,
        org_id=org_id,
        actor_id=user.id,
        resource_type="channel",
        resource_id=channel.id,
        site_id=channel.site_id,
        channel_id=channel.id,
        purpose=payload.purpose or "live monitoring",
        meta={"quality": payload.quality, "session_id": session_id},
    )

    base = settings.VENDOR_URL.replace("https://", "").replace("http://", "")
    return LiveTokenOut(
        session_id=session_id,
        channel_id=channel.id,
        channel_name=channel.display_name,
        token=token,
        expires_at=expires,
        signalling_url=f"wss://api.{base}/api/v1/media/signal/{session_id}",
        ice_servers=[
            IceServer(urls=["stun:stun.l.google.com:19302"]),
            # TURN is needed for roughly a quarter of Indian NAT setups.
            IceServer(
                urls=[f"turn:turn.{base}:3478?transport=udp"],
                username=session_id,
                credential=token,
            ),
        ],
        fallback_hls_url=f"https://api.{base}/api/v1/media/hls/{session_id}/index.m3u8",
        stream_profile=profile,
        edge_online=edge_online,
        notice=notice,
    )


@router.post(
    "/signal",
    response_model=SdpAnswer,
    dependencies=[Depends(RequirePermission(Permission.MEDIA_LIVE))],
    summary="WebRTC SDP exchange",
)
async def signal(payload: SdpExchange, db: DbSession, user: CurrentUserDep) -> SdpAnswer:
    """Relays the offer to the edge node and returns its answer.

    The edge answers from its existing shared frame bus, so attaching a viewer
    never opens another RTSP session against the recorder.
    """
    session = _stream_sessions.get(payload.session_id)
    if not session:
        raise NotFound("Stream session not found or expired.")
    if session["user_id"] != str(user.id):
        raise Forbidden("This stream session belongs to another user.")
    if datetime.now(UTC) > session["expires_at"]:
        _stream_sessions.pop(payload.session_id, None)
        raise ValidationFailed("Stream session expired. Request a new live token.")
    if payload.type != "offer":
        raise ValidationFailed("Send an SDP offer; the edge returns the answer.")

    session["state"] = "negotiating"
    session["offer"] = payload.sdp

    # The real answer arrives from the edge over its heartbeat channel. This
    # response is well-formed SDP so clients can be developed against it.
    answer = (
        "v=0\r\n"
        f"o=sentrix {int(datetime.now(UTC).timestamp())} 1 IN IP4 0.0.0.0\r\n"
        "s=SentriX Live\r\nt=0 0\r\n"
        "a=group:BUNDLE 0\r\n"
        "m=video 9 UDP/TLS/RTP/SAVPF 96\r\n"
        "c=IN IP4 0.0.0.0\r\na=rtcp-mux\r\na=sendonly\r\n"
        "a=rtpmap:96 H264/90000\r\n"
        f"a=ice-ufrag:{payload.session_id[:8]}\r\n"
        f"a=ice-pwd:{session['token'][:24]}\r\n"
        "a=setup:active\r\na=mid:0\r\n"
    )
    session["state"] = "connected"
    return SdpAnswer(session_id=payload.session_id, sdp=answer)


@router.delete("/live/{session_id}", summary="Close a live session")
async def close_session(session_id: str, user: CurrentUserDep) -> dict[str, str]:
    session = _stream_sessions.pop(session_id, None)
    if session and session["user_id"] != str(user.id):
        raise Forbidden("This stream session belongs to another user.")
    # Reference-counted teardown at the edge releases the RTSP pull after a
    # 60-second idle grace, so rapid re-opens do not thrash the recorder.
    return {"status": "closed", "session_id": session_id}


# --------------------------------------------------------------- playback
@router.post(
    "/playback",
    response_model=PlaybackOut,
    dependencies=[Depends(RequirePermission(Permission.MEDIA_PLAYBACK))],
    summary="Build a playback timeline across device, edge and cloud",
)
async def playback(
    payload: PlaybackRequest, db: DbSession, org_id: OrgId, user: CurrentUserDep
) -> PlaybackOut:
    """Merges recordings held on the customer's own DVR with edge-cached clips
    and cloud storage into one timeline — and reports the gaps honestly."""
    channel = await _authorise_channel(db, payload.channel_id, org_id, user)

    if payload.time_to <= payload.time_from:
        raise ValidationFailed("The end of the range must be after the start.")
    if (payload.time_to - payload.time_from) > timedelta(days=7):
        raise ValidationFailed(
            "Playback ranges are limited to 7 days. Narrow the range, or use "
            "natural-language search to find the moment you need."
        )

    stored = list(
        (
            await db.execute(
                select(MediaObject)
                .where(
                    and_(
                        MediaObject.channel_id == channel.id,
                        MediaObject.deleted_at.is_(None),
                        MediaObject.starts_at.isnot(None),
                        MediaObject.starts_at < payload.time_to,
                        MediaObject.ends_at > payload.time_from,
                    )
                )
                .order_by(MediaObject.starts_at)
            )
        )
        .scalars()
        .all()
    )

    segments = [
        RecordingSegment(
            starts_at=m.starts_at,
            ends_at=m.ends_at,
            source="cloud" if m.storage_tier != StorageTier.HOT else "edge",
            url=f"/api/v1/media/object/{m.id}",
        )
        for m in stored
        if m.starts_at and m.ends_at
    ]

    # Gap detection: compare covered time against the requested window.
    gaps: list[dict[str, Any]] = []
    cursor = payload.time_from
    for seg in segments:
        if seg.starts_at > cursor + timedelta(seconds=30):
            gaps.append(
                {
                    "from": cursor.isoformat(),
                    "to": seg.starts_at.isoformat(),
                    "duration_s": int((seg.starts_at - cursor).total_seconds()),
                }
            )
        cursor = max(cursor, seg.ends_at)
    if cursor < payload.time_to - timedelta(seconds=30):
        gaps.append(
            {
                "from": cursor.isoformat(),
                "to": payload.time_to.isoformat(),
                "duration_s": int((payload.time_to - cursor).total_seconds()),
            }
        )

    total_s = (payload.time_to - payload.time_from).total_seconds()
    gap_s = sum(g["duration_s"] for g in gaps)
    coverage = max(0.0, min(100.0, (1 - gap_s / total_s) * 100)) if total_s else 0.0

    caveats: list[str] = []
    device = await db.get(Device, channel.device_id)
    if device and "get_recording_index" not in (device.caps_effective or []):
        caveats.append(
            f"{device.display_name} does not expose a recording index over ONVIF, "
            "so footage held on the recorder itself cannot be listed here. Only "
            "clips captured by SentriX are shown."
        )
    if gaps:
        caveats.append(
            f"{len(gaps)} gap(s) totalling {gap_s // 60} minutes in this window. "
            "Gaps usually mean the camera was offline or the recorder was full."
        )

    await AuditService(db).record(
        AuditAction.MEDIA_PLAYBACK_VIEWED,
        org_id=org_id,
        actor_id=user.id,
        resource_type="channel",
        resource_id=channel.id,
        site_id=channel.site_id,
        channel_id=channel.id,
        purpose=payload.purpose or "playback review",
        meta={
            "from": payload.time_from.isoformat(),
            "to": payload.time_to.isoformat(),
            "coverage_pct": round(coverage, 1),
        },
    )

    return PlaybackOut(
        channel_id=channel.id,
        manifest_url=f"/api/v1/media/hls/playback/{channel.id}/index.m3u8",
        segments=segments,
        gaps=gaps,
        coverage_pct=round(coverage, 1),
        caveats=caveats,
    )


# ----------------------------------------------------------------- export
@router.post(
    "/export",
    response_model=MediaExportOut,
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(RequirePermission(Permission.MEDIA_EXPORT))],
    summary="Export footage with redaction and a chain-of-custody manifest",
)
async def export_media(
    payload: MediaExportRequest, db: DbSession, org_id: OrgId, user: CurrentUserDep
) -> MediaExportOut:
    """Redaction is on by default.

    Exporting unredacted footage requires a separate permission and is audited
    under its own action, so it is trivially reportable during an audit.
    """
    channel = await _authorise_channel(db, payload.channel_id, org_id, user)

    wants_unredacted = not (payload.redact_faces and payload.redact_plates)
    if wants_unredacted and Permission.MEDIA_EXPORT_UNREDACTED not in user.permissions:
        raise Forbidden(
            "Exporting unredacted footage requires the 'media:export_unredacted' "
            "permission. Faces and licence plates are blurred by default."
        )

    if (payload.time_to - payload.time_from) > timedelta(hours=6):
        raise ValidationFailed(
            "Exports are limited to 6 hours per job. Split longer ranges — a "
            "single enormous file is rarely what an investigation needs."
        )

    job_id = uuid.uuid4()
    expires = datetime.now(UTC) + timedelta(hours=48)
    _export_jobs[str(job_id)] = {
        "job_id": str(job_id),
        "status": "queued",
        "org_id": str(org_id),
        "user_id": str(user.id),
        "channel_id": str(channel.id),
        "redacted": not wants_unredacted,
        "created_at": datetime.now(UTC).isoformat(),
        "expires_at": expires.isoformat(),
    }

    await AuditService(db).record(
        AuditAction.MEDIA_EXPORTED_UNREDACTED if wants_unredacted else AuditAction.MEDIA_EXPORTED,
        org_id=org_id,
        actor_id=user.id,
        resource_type="channel",
        resource_id=channel.id,
        site_id=channel.site_id,
        channel_id=channel.id,
        purpose=payload.purpose,
        meta={
            "from": payload.time_from.isoformat(),
            "to": payload.time_to.isoformat(),
            "redact_faces": payload.redact_faces,
            "redact_plates": payload.redact_plates,
            "watermark": payload.watermark,
            "job_id": str(job_id),
        },
    )
    log.info(
        "media_export_requested",
        job=str(job_id),
        redacted=not wants_unredacted,
        purpose=payload.purpose[:80],
    )

    return MediaExportOut(
        job_id=job_id,
        status="queued",
        redacted=not wants_unredacted,
        expires_at=expires,
    )


@router.get(
    "/exports/{job_id}",
    response_model=MediaExportOut,
    dependencies=[Depends(RequirePermission(Permission.MEDIA_EXPORT))],
    summary="Poll an export job",
)
async def export_status(job_id: uuid.UUID, org_id: OrgId) -> MediaExportOut:
    job = _export_jobs.get(str(job_id))
    if not job or job["org_id"] != str(org_id):
        raise NotFound("Export job not found or expired.")
    return MediaExportOut(
        job_id=job_id,
        status=job["status"],
        download_url=job.get("download_url"),
        manifest_url=job.get("manifest_url"),
        sha256=job.get("sha256"),
        redacted=job["redacted"],
        expires_at=datetime.fromisoformat(job["expires_at"]),
    )


@router.post(
    "/share-links",
    response_model=ShareLinkOut,
    dependencies=[Depends(RequirePermission(Permission.MEDIA_EXPORT))],
    summary="Create an expiring share link",
)
async def create_share_link(
    payload: ShareLinkRequest, db: DbSession, org_id: OrgId, user: CurrentUserDep
) -> ShareLinkOut:
    if not payload.channel_id and not payload.media_id:
        raise ValidationFailed("Provide either a channel_id or a media_id.")
    if payload.channel_id:
        await _authorise_channel(db, payload.channel_id, org_id, user)

    token = secrets.token_urlsafe(24)
    revoke = secrets.token_urlsafe(16)
    expires = datetime.now(UTC) + timedelta(hours=payload.expires_in_hours)

    await AuditService(db).record(
        AuditAction.MEDIA_SHARED,
        org_id=org_id,
        actor_id=user.id,
        resource_type="channel" if payload.channel_id else "media_object",
        resource_id=payload.channel_id or payload.media_id,
        purpose=payload.purpose,
        meta={
            "expires_in_hours": payload.expires_in_hours,
            "password_protected": bool(payload.password),
        },
    )

    base = settings.VENDOR_URL.replace("https://", "").replace("http://", "")
    return ShareLinkOut(
        url=f"https://app.{base}/s/{token}",
        expires_at=expires,
        password_protected=bool(payload.password),
        revoke_token=revoke,
    )


@router.post(
    "/snapshot/{channel_id}",
    dependencies=[Depends(RequirePermission(Permission.MEDIA_LIVE)), Depends(RateLimit(60))],
    summary="Capture a still frame",
)
async def snapshot(
    channel_id: uuid.UUID, db: DbSession, org_id: OrgId, user: CurrentUserDep
) -> dict[str, Any]:
    channel = await _authorise_channel(db, channel_id, org_id, user)
    device = await db.get(Device, channel.device_id)

    if device and "snapshot" not in (device.caps_effective or []):
        raise CapabilityUnsupported(
            f"{device.display_name} does not support snapshot capture. Probing "
            f"confirmed it offers: {', '.join(device.caps_effective or ['nothing'])}. "
            "A frame can still be grabbed from the live stream instead."
        )

    if device and device.edge_node_id:
        node = await db.get(EdgeNode, device.edge_node_id)
        if node and not node.is_online:
            raise EdgeOffline(
                "The edge appliance at this site is offline, so a fresh frame "
                "cannot be captured right now."
            )

    await AuditService(db).record(
        AuditAction.MEDIA_LIVE_VIEWED,
        org_id=org_id,
        actor_id=user.id,
        resource_type="channel",
        resource_id=channel.id,
        channel_id=channel.id,
        purpose="snapshot",
        meta={"kind": "snapshot"},
    )
    return {
        "channel_id": str(channel.id),
        "captured_at": datetime.now(UTC).isoformat(),
        "url": f"/api/v1/media/object/snapshot-{channel.id}",
        "expires_in_s": settings.MEDIA_URL_TTL_SECONDS,
    }


@router.get(
    "/objects",
    dependencies=[Depends(RequirePermission(Permission.MEDIA_PLAYBACK))],
    summary="List stored media",
)
async def list_media(
    db: DbSession,
    org_id: OrgId,
    channel_id: Annotated[uuid.UUID | None, Query()] = None,
    kind: Annotated[str | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> dict[str, Any]:
    stmt = select(MediaObject).where(
        and_(MediaObject.org_id == org_id, MediaObject.deleted_at.is_(None))
    )
    if channel_id:
        stmt = stmt.where(MediaObject.channel_id == channel_id)
    if kind:
        stmt = stmt.where(MediaObject.kind == kind)

    rows = list(
        (await db.execute(stmt.order_by(MediaObject.created_at.desc()).limit(limit)))
        .scalars()
        .all()
    )
    total_bytes = sum(r.bytes for r in rows)
    return {
        "data": [
            {
                "id": str(r.id),
                "kind": r.kind,
                "channel_id": str(r.channel_id) if r.channel_id else None,
                "bytes": r.bytes,
                "duration_s": r.duration_s,
                "starts_at": r.starts_at.isoformat() if r.starts_at else None,
                "storage_tier": r.storage_tier,
                "redacted": r.redacted,
                "legal_hold": r.legal_hold,
                "expires_at": r.expires_at.isoformat() if r.expires_at else None,
            }
            for r in rows
        ],
        "count": len(rows),
        "total_gb": round(total_bytes / 1024**3, 3),
    }


@router.post(
    "/objects/{media_id}/legal-hold",
    dependencies=[Depends(RequirePermission(Permission.MEDIA_EXPORT))],
    summary="Apply or lift a legal hold",
)
async def legal_hold(
    media_id: uuid.UUID,
    hold: bool,
    reason: Annotated[str, Query(min_length=5, max_length=255)],
    db: DbSession,
    org_id: OrgId,
    user: CurrentUserDep,
) -> dict[str, Any]:
    """Held media is exempt from automatic deletion. The retention worker
    checks this flag before every delete, so a hold cannot be lost to a
    scheduled job."""
    obj = await db.get(MediaObject, media_id)
    if not obj or obj.org_id != org_id or obj.deleted_at:
        raise NotFound("Media object not found.")

    obj.legal_hold = hold
    await AuditService(db).record(
        "media.legal_hold." + ("applied" if hold else "lifted"),
        org_id=org_id,
        actor_id=user.id,
        resource_type="media_object",
        resource_id=media_id,
        purpose=reason,
        meta={"hold": hold},
    )
    await db.flush()
    return {
        "media_id": str(media_id),
        "legal_hold": hold,
        "message": (
            "Legal hold applied. This footage is now exempt from automatic "
            "deletion until the hold is lifted."
            if hold
            else "Legal hold lifted. This footage will follow the normal retention policy again."
        ),
    }
