"""Hash-chained, append-only audit trail.

Every authentication, permission change, config change, footage view, export
and search lands here. Tampering breaks the chain and is detectable by
re-walking prev_hash — which is what makes the log evidentiary rather than
merely informative.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.logging import get_logger, request_id_ctx
from app.models.compliance import AuditLog

log = get_logger(__name__)


class AuditAction:
    # auth
    LOGIN_SUCCESS = "auth.login.success"
    LOGIN_FAILED = "auth.login.failed"
    LOGOUT = "auth.logout"
    MFA_ENABLED = "auth.mfa.enabled"
    MFA_VERIFIED = "auth.mfa.verified"
    PASSWORD_CHANGED = "auth.password.changed"
    TOKEN_REFRESHED = "auth.token.refreshed"
    TOKEN_REUSE_DETECTED = "auth.token.reuse_detected"
    # org / users
    ORG_CREATED = "org.created"
    ORG_UPDATED = "org.updated"
    USER_INVITED = "user.invited"
    USER_ROLE_CHANGED = "user.role.changed"
    USER_REMOVED = "user.removed"
    API_KEY_CREATED = "apikey.created"
    API_KEY_REVOKED = "apikey.revoked"
    # devices
    DEVICE_DISCOVERED = "device.discovered"
    DEVICE_CREATED = "device.created"
    DEVICE_UPDATED = "device.updated"
    DEVICE_DELETED = "device.deleted"
    DEVICE_PROBED = "device.probed"
    DEVICE_REBOOTED = "device.rebooted"
    DEVICE_CREDENTIALS_SET = "device.credentials.set"
    DEVICE_CREDENTIALS_READ = "device.credentials.read"
    DISCOVERY_STARTED = "discovery.started"
    # media — DPDP-critical
    MEDIA_LIVE_VIEWED = "media.live.viewed"
    MEDIA_PLAYBACK_VIEWED = "media.playback.viewed"
    MEDIA_EXPORTED = "media.exported"
    MEDIA_EXPORTED_UNREDACTED = "media.exported.unredacted"
    MEDIA_DELETED = "media.deleted"
    MEDIA_SHARED = "media.shared"
    # ai
    SKILL_ENABLED = "skill.enabled"
    SKILL_DISABLED = "skill.disabled"
    SKILL_CONFIGURED = "skill.configured"
    GATED_SKILL_ENABLED = "skill.gated.enabled"
    GATED_SKILL_BLOCKED = "skill.gated.blocked"
    SEARCH_EXECUTED = "search.executed"
    COPILOT_QUERY = "copilot.query"
    COPILOT_ACTION = "copilot.action"
    EVENT_FEEDBACK = "event.feedback"
    # incidents — the operator-action half of the event value chain
    INCIDENT_CREATED = "incident.created"
    INCIDENT_CORRELATED = "incident.correlated"
    INCIDENT_UPDATED = "incident.updated"
    INCIDENT_ACKNOWLEDGED = "incident.acknowledged"
    INCIDENT_INVESTIGATING = "incident.investigating"
    INCIDENT_ASSIGNED = "incident.assigned"
    INCIDENT_ESCALATED = "incident.escalated"
    INCIDENT_RESOLVED = "incident.resolved"
    INCIDENT_CLOSED = "incident.closed"
    INCIDENT_DISMISSED = "incident.dismissed"
    INCIDENT_REOPENED = "incident.reopened"
    INCIDENT_COMMENTED = "incident.commented"
    # notifications
    NOTIFICATION_READ = "notification.read"
    NOTIFICATION_READ_ALL = "notification.read_all"
    # compliance
    DPIA_CREATED = "compliance.dpia.created"
    DPIA_REVOKED = "compliance.dpia.revoked"
    ATTESTATION_CREATED = "compliance.attestation.created"
    RETENTION_CHANGED = "compliance.retention.changed"
    DPR_RECEIVED = "compliance.dpr.received"
    DPR_FULFILLED = "compliance.dpr.fulfilled"
    SIGNAGE_GENERATED = "compliance.signage.generated"
    DATA_DELETED = "compliance.data.deleted"
    BREACH_REPORTED = "compliance.breach.reported"
    TRAINING_OPTIN_CHANGED = "compliance.training_optin.changed"
    CROSS_BORDER_CHANGED = "compliance.cross_border.changed"
    # billing
    SUBSCRIPTION_CHANGED = "billing.subscription.changed"
    INVOICE_ISSUED = "billing.invoice.issued"
    PAYMENT_SUCCEEDED = "billing.payment.succeeded"
    PAYMENT_FAILED = "billing.payment.failed"
    MANDATE_CREATED = "billing.mandate.created"


def _canonical(payload: dict[str, Any]) -> str:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)


class AuditService:
    """Writes hash-chained entries. The chain is per-organisation so a
    tenant can independently verify their own log."""

    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def _last_hash(self, org_id: uuid.UUID | None) -> str | None:
        stmt = (
            select(AuditLog.entry_hash)
            .where(AuditLog.org_id == org_id)
            .order_by(desc(AuditLog.id))
            .limit(1)
        )
        return (await self.db.execute(stmt)).scalar_one_or_none()

    @staticmethod
    def compute_hash(prev_hash: str | None, entry: dict[str, Any]) -> str:
        return hashlib.sha256(f"{prev_hash or ''}|{_canonical(entry)}".encode()).hexdigest()

    async def record(
        self,
        action: str,
        *,
        org_id: uuid.UUID | None = None,
        actor_id: uuid.UUID | None = None,
        actor_type: str = "user",
        resource_type: str | None = None,
        resource_id: uuid.UUID | None = None,
        site_id: uuid.UUID | None = None,
        channel_id: uuid.UUID | None = None,
        purpose: str | None = None,
        ip_address: str | None = None,
        user_agent: str | None = None,
        meta: dict[str, Any] | None = None,
    ) -> AuditLog:
        ts = datetime.now(UTC)
        prev = await self._last_hash(org_id)
        body = {
            "ts": ts.isoformat(),
            "org_id": str(org_id) if org_id else None,
            "actor_id": str(actor_id) if actor_id else None,
            "actor_type": actor_type,
            "action": action,
            "resource_type": resource_type,
            "resource_id": str(resource_id) if resource_id else None,
            "meta": meta or {},
        }
        entry = AuditLog(
            ts=ts,
            org_id=org_id,
            actor_id=actor_id,
            actor_type=actor_type,
            action=action,
            resource_type=resource_type,
            resource_id=resource_id,
            site_id=site_id,
            channel_id=channel_id,
            purpose=purpose,
            ip_address=ip_address,
            user_agent=(user_agent or "")[:512] or None,
            request_id=request_id_ctx.get(),
            meta=meta or {},
            prev_hash=prev,
            entry_hash=self.compute_hash(prev, body),
        )
        self.db.add(entry)
        await self.db.flush()
        log.info(
            "audit", action=action, org_id=str(org_id) if org_id else None, resource=resource_type
        )
        return entry

    async def verify_chain(
        self, org_id: uuid.UUID, limit: int = 10_000
    ) -> tuple[bool, int, int | None]:
        """Re-walk the chain. Returns (ok, entries_checked, broken_at_id)."""
        stmt = select(AuditLog).where(AuditLog.org_id == org_id).order_by(AuditLog.id).limit(limit)
        rows = (await self.db.execute(stmt)).scalars().all()
        prev: str | None = None
        for i, row in enumerate(rows):
            body = {
                "ts": row.ts.isoformat(),
                "org_id": str(row.org_id) if row.org_id else None,
                "actor_id": str(row.actor_id) if row.actor_id else None,
                "actor_type": row.actor_type,
                "action": row.action,
                "resource_type": row.resource_type,
                "resource_id": str(row.resource_id) if row.resource_id else None,
                "meta": row.meta or {},
            }
            if row.prev_hash != prev or row.entry_hash != self.compute_hash(prev, body):
                return False, i, row.id
            prev = row.entry_hash
        return True, len(rows), None

    async def list(
        self,
        org_id: uuid.UUID,
        *,
        action: str | None = None,
        actor_id: uuid.UUID | None = None,
        resource_id: uuid.UUID | None = None,
        since: datetime | None = None,
        until: datetime | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[AuditLog]:
        stmt = select(AuditLog).where(AuditLog.org_id == org_id)
        if action:
            stmt = stmt.where(AuditLog.action == action)
        if actor_id:
            stmt = stmt.where(AuditLog.actor_id == actor_id)
        if resource_id:
            stmt = stmt.where(AuditLog.resource_id == resource_id)
        if since:
            stmt = stmt.where(AuditLog.ts >= since)
        if until:
            stmt = stmt.where(AuditLog.ts <= until)
        stmt = stmt.order_by(desc(AuditLog.ts)).limit(limit).offset(offset)
        return list((await self.db.execute(stmt)).scalars().all())
