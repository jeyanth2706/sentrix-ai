"""Incident lifecycle.

The state machine uses **only** the six states already in ``IncidentState``.
No new states are invented here; ``dismiss`` maps to ``false_positive`` and
``escalate`` is a severity/level change rather than a state, because that is
what the existing model supports.

Legal transitions::

    new           → acknowledged, investigating, resolved, false_positive
    acknowledged  → investigating, resolved, false_positive
    investigating → resolved, false_positive, acknowledged
    resolved      → closed, new            (reopen)
    false_positive→ new                    (reopen)
    closed        → new                    (reopen)

Reopening is allowed deliberately: an operator who resolved something in
error must be able to undo it, and a silent "no" there loses evidence.
Closing is one-way from ``resolved`` because "closed" is the accounting
state used by reporting.

Every transition records an audit entry with a *specific* action so the audit
trail answers "who acknowledged this?" rather than only "someone changed it".
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import and_, select

from app.core.exceptions import ValidationFailed
from app.core.logging import get_logger
from app.models.ai import Event, Incident, IncidentComment
from app.models.enums import IncidentState
from app.models.partner import Notification
from app.services.audit import AuditAction, AuditService
from app.services.correlation import TERMINAL_STATES, severity_rank

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

log = get_logger(__name__)

ALLOWED_TRANSITIONS: dict[str, set[str]] = {
    IncidentState.NEW: {
        IncidentState.ACKNOWLEDGED,
        IncidentState.INVESTIGATING,
        IncidentState.RESOLVED,
        IncidentState.FALSE_POSITIVE,
    },
    IncidentState.ACKNOWLEDGED: {
        IncidentState.INVESTIGATING,
        IncidentState.RESOLVED,
        IncidentState.FALSE_POSITIVE,
    },
    IncidentState.INVESTIGATING: {
        IncidentState.ACKNOWLEDGED,
        IncidentState.RESOLVED,
        IncidentState.FALSE_POSITIVE,
    },
    IncidentState.RESOLVED: {IncidentState.CLOSED, IncidentState.NEW},
    IncidentState.FALSE_POSITIVE: {IncidentState.NEW},
    IncidentState.CLOSED: {IncidentState.NEW},
}

# Which audit action a target state deserves.
STATE_ACTIONS: dict[str, str] = {
    IncidentState.ACKNOWLEDGED: AuditAction.INCIDENT_ACKNOWLEDGED,
    IncidentState.INVESTIGATING: AuditAction.INCIDENT_INVESTIGATING,
    IncidentState.RESOLVED: AuditAction.INCIDENT_RESOLVED,
    IncidentState.CLOSED: AuditAction.INCIDENT_CLOSED,
    IncidentState.FALSE_POSITIVE: AuditAction.INCIDENT_DISMISSED,
    IncidentState.NEW: AuditAction.INCIDENT_REOPENED,
}


@dataclass(slots=True)
class TimelineEntry:
    """One row of the event → incident → notification → action → resolution story."""

    at: datetime
    kind: str
    title: str
    detail: str | None = None
    actor_id: uuid.UUID | None = None
    ref_id: uuid.UUID | None = None
    meta: dict[str, Any] | None = None


class IncidentService:
    """Lifecycle operations. Authorisation is the caller's job; this enforces
    the state machine and writes the audit trail."""

    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def get(self, incident_id: uuid.UUID, org_id: uuid.UUID) -> Incident | None:
        inc = await self.db.get(Incident, incident_id)
        return inc if inc is not None and inc.org_id == org_id else None

    def can_transition(self, current: str, target: str) -> bool:
        if current == target:
            return True
        return target in ALLOWED_TRANSITIONS.get(str(current), set())

    async def apply(
        self,
        incident: Incident,
        changes: dict[str, Any],
        *,
        actor_id: uuid.UUID,
        org_id: uuid.UUID,
    ) -> Incident:
        """Apply a validated partial update, with per-field audit actions."""
        now = datetime.now(UTC)
        actions: list[tuple[str, dict[str, Any]]] = []

        target = changes.get("state")
        if target is not None and str(target) != str(incident.state):
            if str(target) not in {s.value for s in IncidentState}:
                raise ValidationFailed(f"'{target}' is not a valid incident state.")
            if not self.can_transition(str(incident.state), str(target)):
                raise ValidationFailed(
                    f"Cannot move an incident from '{incident.state}' to '{target}'."
                )
            previous = str(incident.state)
            self._stamp(incident, str(target), actor_id, now)
            actions.append(
                (
                    STATE_ACTIONS.get(str(target), AuditAction.INCIDENT_UPDATED),
                    {"from": previous, "to": str(target)},
                )
            )

        if "assignee_id" in changes and changes["assignee_id"] != incident.assignee_id:
            actions.append(
                (
                    AuditAction.INCIDENT_ASSIGNED,
                    {
                        "from": str(incident.assignee_id) if incident.assignee_id else None,
                        "to": str(changes["assignee_id"]) if changes["assignee_id"] else None,
                    },
                )
            )

        if "severity" in changes and changes["severity"] is not None:
            if severity_rank(changes["severity"]) > severity_rank(incident.severity):
                actions.append(
                    (
                        AuditAction.INCIDENT_ESCALATED,
                        {"from": str(incident.severity), "to": str(changes["severity"])},
                    )
                )
                incident.escalation_level += 1

        for key, value in changes.items():
            setattr(incident, key, value)

        if not actions:
            actions.append((AuditAction.INCIDENT_UPDATED, dict(changes)))

        audit = AuditService(self.db)
        for action, meta in actions:
            await audit.record(
                action,
                org_id=org_id,
                actor_id=actor_id,
                resource_type="incident",
                resource_id=incident.id,
                site_id=incident.site_id,
                meta={"reference": incident.reference, **_stringify(meta)},
            )

        await self.db.flush()
        log.info(
            "incident_updated",
            incident=incident.reference,
            state=str(incident.state),
            actions=[a for a, _ in actions],
        )
        return incident

    def _stamp(
        self, incident: Incident, target: str, actor_id: uuid.UUID, now: datetime
    ) -> None:
        """Maintain the denormalised who/when columns the model already has."""
        if target == IncidentState.ACKNOWLEDGED:
            incident.acknowledged_by, incident.acknowledged_at = actor_id, now
        elif target in (IncidentState.RESOLVED, IncidentState.CLOSED):
            incident.resolved_by, incident.resolved_at = actor_id, now
            if incident.acknowledged_at is None:
                # Resolving without acknowledging still means a human saw it.
                incident.acknowledged_by, incident.acknowledged_at = actor_id, now
        elif target == IncidentState.FALSE_POSITIVE:
            incident.resolved_by, incident.resolved_at = actor_id, now
        elif target == IncidentState.NEW:
            # Reopen: clear the resolution so the incident reads as live again.
            incident.resolved_by = None
            incident.resolved_at = None
            incident.resolution_note = None

    async def timeline(self, incident: Incident) -> list[TimelineEntry]:
        """Assemble the full causal chain for one incident.

        Deliberately reads from the real tables — events, notifications,
        comments and the audit log — rather than a separate timeline table
        that could drift out of sync with what actually happened.
        """
        entries: list[TimelineEntry] = []

        events = list(
            (
                await self.db.execute(
                    select(Event)
                    .where(Event.incident_id == incident.id)
                    .order_by(Event.occurred_at.asc())
                )
            )
            .scalars()
            .all()
        )
        for e in events:
            entries.append(
                TimelineEntry(
                    at=_as_utc(e.occurred_at),
                    kind="event",
                    title=e.explanation or e.skill_id.replace("_", " ").capitalize(),
                    detail=e.channel_name,
                    ref_id=e.id,
                    meta={
                        "skill_id": e.skill_id,
                        "severity": str(e.severity),
                        "confidence": e.confidence,
                        "zone_name": e.zone_name,
                        "thumb_key": e.thumb_key,
                    },
                )
            )

        entries.append(
            TimelineEntry(
                at=_as_utc(incident.created_at),
                kind="incident",
                title=f"Incident {incident.reference} opened",
                detail=incident.title,
                ref_id=incident.id,
                meta={"severity": str(incident.severity)},
            )
        )

        notifications = list(
            (
                await self.db.execute(
                    select(Notification)
                    .where(Notification.incident_id == incident.id)
                    .order_by(Notification.created_at.asc())
                )
            )
            .scalars()
            .all()
        )
        for n in notifications:
            entries.append(
                TimelineEntry(
                    at=_as_utc(n.created_at),
                    kind="notification",
                    title=f"Notified via {n.channel}",
                    detail=n.status,
                    actor_id=n.user_id,
                    ref_id=n.id,
                    meta={
                        "status": n.status,
                        "provider": n.provider,
                        "attempts": n.attempts,
                        "read": n.read_at is not None,
                    },
                )
            )

        comments = list(
            (
                await self.db.execute(
                    select(IncidentComment)
                    .where(IncidentComment.incident_id == incident.id)
                    .order_by(IncidentComment.created_at.asc())
                )
            )
            .scalars()
            .all()
        )
        for c in comments:
            entries.append(
                TimelineEntry(
                    at=_as_utc(c.created_at),
                    kind="comment",
                    title="Comment added",
                    detail=c.body,
                    actor_id=c.author_id,
                    ref_id=c.id,
                )
            )

        for row in await self._audit_rows(incident):
            entries.append(
                TimelineEntry(
                    at=_as_utc(row.ts),
                    kind="action",
                    title=_action_title(row.action),
                    detail=None,
                    actor_id=row.actor_id,
                    ref_id=None,
                    meta=dict(row.meta or {}),
                )
            )

        if incident.resolved_at is not None:
            entries.append(
                TimelineEntry(
                    at=_as_utc(incident.resolved_at),
                    kind="resolution",
                    title=f"Incident {incident.state}",
                    detail=incident.resolution_note,
                    actor_id=incident.resolved_by,
                    ref_id=incident.id,
                )
            )

        entries.sort(key=lambda e: e.at)
        return entries

    async def _audit_rows(self, incident: Incident) -> list[Any]:
        from app.models.compliance import AuditLog

        return list(
            (
                await self.db.execute(
                    select(AuditLog)
                    .where(
                        and_(
                            AuditLog.resource_type == "incident",
                            AuditLog.resource_id == incident.id,
                        )
                    )
                    .order_by(AuditLog.ts.asc())
                    .limit(200)
                )
            )
            .scalars()
            .all()
        )


def is_open(incident: Incident) -> bool:
    return str(incident.state) not in TERMINAL_STATES


def _action_title(action: str) -> str:
    return str(action).split(".")[-1].replace("_", " ").capitalize()


def _stringify(meta: dict[str, Any]) -> dict[str, Any]:
    """JSONB-safe: UUIDs and datetimes are not natively serialisable."""
    out: dict[str, Any] = {}
    for k, v in meta.items():
        if isinstance(v, uuid.UUID):
            out[k] = str(v)
        elif isinstance(v, datetime):
            out[k] = v.isoformat()
        else:
            out[k] = v
    return out


def _as_utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value
