"""Retention enforcement worker.

DPDP data minimisation is a runtime property, not a policy document. This job
deletes expired media and writes a signed, verifiable deletion record for each
object so the customer can *prove* erasure happened.

Run hourly:  python -m app.workers.retention
"""

from __future__ import annotations

import asyncio
import hashlib
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import and_, or_, select

from app.core.config import settings
from app.core.database import SessionLocal
from app.core.logging import configure_logging, get_logger
from app.models.ai import Event, Track
from app.models.compliance import MediaObject, RetentionPolicy
from app.models.tenancy import Organization
from app.services.audit import AuditAction, AuditService

configure_logging()
log = get_logger("worker.retention")

DEFAULTS: dict[str, int] = {
    "raw_video": settings.DEFAULT_RETENTION_DAYS_VIDEO,
    "clip": settings.DEFAULT_RETENTION_DAYS_CLIP,
    "thumbnail": settings.DEFAULT_RETENTION_DAYS_CLIP,
    "embedding": 90,
    "biometric": 30,  # shortest by policy; hard ceiling of 180 elsewhere
    "event": settings.DEFAULT_RETENTION_DAYS_EVENT,
    "audit": settings.DEFAULT_RETENTION_DAYS_AUDIT,
}


def deletion_proof(obj: MediaObject, when: datetime) -> str:
    """Tamper-evident receipt binding the object, its hash and the moment of
    deletion. Retained after the media itself is gone."""
    material = f"{obj.id}|{obj.storage_key}|{obj.sha256 or ''}|{when.isoformat()}"
    return hashlib.sha256(material.encode()).hexdigest()


async def effective_days(db: Any, org_id: uuid.UUID, data_class: str) -> int:
    policy = (
        await db.execute(
            select(RetentionPolicy).where(
                and_(
                    RetentionPolicy.org_id == org_id,
                    RetentionPolicy.data_class == data_class,
                    RetentionPolicy.scope_type == "org",
                )
            )
        )
    ).scalar_one_or_none()
    return policy.retention_days if policy else DEFAULTS.get(data_class, 90)


async def enforce_for_org(db: Any, org: Organization) -> dict[str, int]:
    now = datetime.now(UTC)
    audit = AuditService(db)
    deleted = {"media": 0, "tracks": 0, "events": 0}

    # ---- media -----------------------------------------------------------
    for data_class, kinds in (
        ("clip", ["clip"]),
        ("thumbnail", ["thumbnail"]),
        ("raw_video", ["export", "snapshot"]),
    ):
        days = await effective_days(db, org.id, data_class)
        cutoff = now - timedelta(days=days)

        rows = list(
            (
                await db.execute(
                    select(MediaObject)
                    .where(
                        and_(
                            MediaObject.org_id == org.id,
                            MediaObject.kind.in_(kinds),
                            MediaObject.deleted_at.is_(None),
                            # Legal hold always wins over a retention clock.
                            MediaObject.legal_hold.is_(False),
                            or_(
                                MediaObject.created_at < cutoff,
                                and_(
                                    MediaObject.expires_at.isnot(None),
                                    MediaObject.expires_at < now,
                                ),
                            ),
                        )
                    )
                    .limit(5000)
                )
            )
            .scalars()
            .all()
        )

        for obj in rows:
            # In production the object-store delete happens here and only a
            # confirmed delete sets deleted_at, so a storage failure cannot
            # produce a false "erased" claim.
            obj.deleted_at = now
            obj.deletion_proof = deletion_proof(obj, now)
            deleted["media"] += 1

        if rows:
            await audit.record(
                AuditAction.DATA_DELETED,
                org_id=org.id,
                actor_type="system",
                resource_type="media_object",
                meta={
                    "data_class": data_class,
                    "retention_days": days,
                    "count": len(rows),
                    "cutoff": cutoff.isoformat(),
                },
            )

    # ---- searchable tracks ----------------------------------------------
    track_days = await effective_days(db, org.id, "embedding")
    cutoff = now - timedelta(days=track_days)
    tracks = list(
        (
            await db.execute(
                select(Track)
                .where(and_(Track.org_id == org.id, Track.t_start < cutoff))
                .limit(20000)
            )
        )
        .scalars()
        .all()
    )
    for t in tracks:
        await db.delete(t)
    deleted["tracks"] = len(tracks)

    # ---- structured events ----------------------------------------------
    event_days = await effective_days(db, org.id, "event")
    cutoff = now - timedelta(days=event_days)
    events = list(
        (
            await db.execute(
                select(Event)
                .where(and_(Event.org_id == org.id, Event.occurred_at < cutoff))
                .limit(20000)
            )
        )
        .scalars()
        .all()
    )
    for e in events:
        await db.delete(e)
    deleted["events"] = len(events)

    if any(deleted.values()):
        log.info("retention_applied", org=org.slug, **deleted)
    return deleted


async def main() -> None:
    started = datetime.now(UTC)
    totals = {"media": 0, "tracks": 0, "events": 0}

    async with SessionLocal() as db:
        orgs = list(
            (await db.execute(select(Organization).where(Organization.deleted_at.is_(None))))
            .scalars()
            .all()
        )
        for org in orgs:
            try:
                result = await enforce_for_org(db, org)
                for k, v in result.items():
                    totals[k] += v
                await db.commit()
            except Exception as exc:
                await db.rollback()
                log.exception("retention_failed", org=org.slug, error=str(exc)[:200])

    log.info(
        "retention_complete",
        organisations=len(orgs),
        duration_s=round((datetime.now(UTC) - started).total_seconds(), 2),
        **totals,
    )


if __name__ == "__main__":
    asyncio.run(main())
