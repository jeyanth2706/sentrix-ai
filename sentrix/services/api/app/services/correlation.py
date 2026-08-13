"""Event → Incident correlation.

The single hardest thing about an alerting product is not detecting things,
it is *not* telling the operator about the same thing eleven times. One person
loitering at a gate for four minutes produces dozens of detections across
several cameras. A system that emits dozens of alerts gets muted, and a muted
app is a churned customer.

So this service answers one question per event: **does this belong to
something the operator already knows about?**

Correlation rules, in order:

1. Same camera + same skill, inside ``INCIDENT_CORRELATION_WINDOW_SECONDS`` of
   the incident's last event → same incident. This is the common case.
2. Same site + same skill on a *different* camera, inside the tighter
   ``INCIDENT_CROSS_CAMERA_WINDOW_SECONDS`` → same incident, because one person
   walking past three cameras is one occurrence, not three.
3. Otherwise open a new incident — unless the event is below
   ``INCIDENT_MIN_SEVERITY``, in which case it is stored and indexed but raises
   nothing. Informational detections are evidence, not alarms.

Only *open* incidents absorb events. Once an operator has resolved, closed or
dismissed something, a new detection is genuinely new information and must not
silently reopen a case they already dealt with.

This is a service and not endpoint code on purpose: the ingest route, the
future replay tooling and the tests all need the identical decision.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

from sqlalchemy import and_, or_, select

from app.core.config import settings
from app.core.logging import get_logger
from app.core.metrics import INCIDENTS_CORRELATED, INCIDENTS_CREATED
from app.models.ai import Event, Incident
from app.models.enums import IncidentState, Severity
from app.services.audit import AuditAction, AuditService

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

log = get_logger(__name__)

# Ordering for "highest severity wins". StrEnum has no natural order, and
# comparing strings alphabetically would rank "critical" below "low".
SEVERITY_ORDER: dict[str, int] = {
    Severity.INFO: 0,
    Severity.LOW: 1,
    Severity.MEDIUM: 2,
    Severity.HIGH: 3,
    Severity.CRITICAL: 4,
}

# States in which an incident is still the operator's live problem and may
# therefore absorb further events.
OPEN_STATES: tuple[str, ...] = (
    IncidentState.NEW,
    IncidentState.ACKNOWLEDGED,
    IncidentState.INVESTIGATING,
)

# States that mean a human has finished with it.
TERMINAL_STATES: tuple[str, ...] = (
    IncidentState.RESOLVED,
    IncidentState.CLOSED,
    IncidentState.FALSE_POSITIVE,
)

# Human titles. Falls back to a de-slugged skill id so an unknown skill still
# reads like English rather than "person_loitering".
SKILL_TITLES: dict[str, str] = {
    "intrusion": "Intrusion detected",
    "loitering": "Loitering detected",
    "perimeter_breach": "Perimeter breach",
    "tailgating": "Tailgating at the entrance",
    "crowd": "Crowd forming",
    "fire_smoke": "Possible fire or smoke",
    "weapon": "Possible weapon detected",
    "fall": "Person fall detected",
    "ppe": "PPE violation",
    "helmet": "Helmet violation",
    "anpr": "Vehicle plate recognised",
    "frt": "Face match",
    "camera_tamper": "Camera tampering",
    "line_crossing": "Line crossing",
    "object_left": "Unattended object",
    "object_removed": "Object removed",
    "people_count": "People counting threshold",
    "queue": "Queue build-up",
    "safe_zone": "Safe-zone breach",
}


def severity_rank(severity: str | None) -> int:
    return SEVERITY_ORDER.get(str(severity or Severity.INFO).lower(), 0)


def highest_severity(a: str | None, b: str | None) -> str:
    """Return whichever of the two severities is more serious."""
    return str(a) if severity_rank(a) >= severity_rank(b) else str(b)


def humanise_skill(skill_id: str) -> str:
    return SKILL_TITLES.get(skill_id, skill_id.replace("_", " ").capitalize())


@dataclass(slots=True)
class CorrelationResult:
    """Outcome of correlating one event.

    ``incident`` is ``None`` when the event was deliberately not escalated —
    which is a success, not a failure.
    """

    incident: Incident | None
    created: bool
    correlated: bool
    reason: str

    @property
    def escalated(self) -> bool:
        return self.incident is not None


class CorrelationService:
    """Decides whether an event joins an incident, opens one, or neither."""

    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    # ------------------------------------------------------------ public
    async def correlate(
        self,
        event: Event,
        *,
        actor_id: uuid.UUID | None = None,
        audit: bool = True,
    ) -> CorrelationResult:
        """Attach ``event`` to an incident, creating one when justified.

        The event must already carry a validated ``org_id``/``site_id``/
        ``channel_id`` — ownership is the caller's job (see
        ``IngestService.validate_scope``), because correlation should not be
        able to *rescue* an event that failed validation.
        """
        if event.incident_id:
            # Already linked. Replays must be inert.
            existing = await self.db.get(Incident, event.incident_id)
            return CorrelationResult(existing, False, False, "already_linked")

        if not self._is_escalatable(event):
            log.debug(
                "event_not_escalated",
                event_id=str(event.id),
                skill=event.skill_id,
                severity=event.severity,
            )
            return CorrelationResult(None, False, False, "below_min_severity")

        match = await self._find_open_incident(event)
        if match is not None:
            self._absorb(match, event)
            event.incident_id = match.id
            await self.db.flush()
            INCIDENTS_CORRELATED.labels(str(match.severity)).inc()
            if audit:
                await AuditService(self.db).record(
                    AuditAction.INCIDENT_CORRELATED,
                    org_id=event.org_id,
                    actor_id=actor_id,
                    actor_type="system" if actor_id is None else "user",
                    resource_type="incident",
                    resource_id=match.id,
                    site_id=event.site_id,
                    channel_id=event.channel_id,
                    meta={
                        "event_id": str(event.id),
                        "skill_id": event.skill_id,
                        "event_count": match.event_count,
                        "severity": str(match.severity),
                    },
                )
            log.info(
                "event_correlated",
                event_id=str(event.id),
                incident=match.reference,
                event_count=match.event_count,
            )
            return CorrelationResult(match, False, True, "window_match")

        incident = await self._open_incident(event)
        event.incident_id = incident.id
        await self.db.flush()
        INCIDENTS_CREATED.labels(str(incident.severity)).inc()
        if audit:
            await AuditService(self.db).record(
                AuditAction.INCIDENT_CREATED,
                org_id=event.org_id,
                actor_id=actor_id,
                actor_type="system" if actor_id is None else "user",
                resource_type="incident",
                resource_id=incident.id,
                site_id=event.site_id,
                channel_id=event.channel_id,
                meta={
                    "event_id": str(event.id),
                    "skill_id": event.skill_id,
                    "severity": str(incident.severity),
                    "reference": incident.reference,
                },
            )
        log.info(
            "incident_created",
            incident=incident.reference,
            severity=incident.severity,
            skill=event.skill_id,
        )
        return CorrelationResult(incident, True, False, "new_incident")

    # ----------------------------------------------------------- internals
    def _is_escalatable(self, event: Event) -> bool:
        """Informational noise is stored and searchable but raises nothing."""
        floor = severity_rank(settings.INCIDENT_MIN_SEVERITY)
        return severity_rank(event.severity) >= floor

    async def _find_open_incident(self, event: Event) -> Incident | None:
        """Newest open incident this event plausibly belongs to."""
        same_cam_window = timedelta(seconds=settings.INCIDENT_CORRELATION_WINDOW_SECONDS)
        cross_cam_window = timedelta(seconds=settings.INCIDENT_CROSS_CAMERA_WINDOW_SECONDS)
        widest = max(same_cam_window, cross_cam_window)
        if widest <= timedelta(0):
            return None

        occurred = _as_utc(event.occurred_at)

        # Candidate set is bounded by site + widest window + open state, then
        # filtered in Python. The two windows differ per candidate, which SQL
        # would express only as an unreadable CASE expression.
        stmt = (
            select(Incident)
            .where(
                and_(
                    Incident.org_id == event.org_id,
                    Incident.site_id == event.site_id,
                    Incident.state.in_(OPEN_STATES),
                    Incident.last_event_at >= occurred - widest,
                    # An event that arrives late (store-and-forward replay from
                    # an edge box that was offline) must still join an incident
                    # it predates.
                    Incident.first_event_at <= occurred + widest,
                )
            )
            .order_by(Incident.last_event_at.desc())
            .limit(20)
        )
        candidates = list((await self.db.execute(stmt)).scalars().all())
        if not candidates:
            return None

        # Which incidents already contain this skill, and on which cameras?
        ids = [c.id for c in candidates]
        rows = (
            await self.db.execute(
                select(Event.incident_id, Event.channel_id).where(
                    and_(
                        Event.incident_id.in_(ids),
                        Event.skill_id == event.skill_id,
                        or_(Event.id != event.id, Event.id.is_(None)),
                    )
                )
            )
        ).all()
        by_incident: dict[uuid.UUID, set[uuid.UUID]] = {}
        for inc_id, ch_id in rows:
            if inc_id is not None:
                by_incident.setdefault(inc_id, set()).add(ch_id)

        for cand in candidates:
            channels = by_incident.get(cand.id)
            if not channels:
                continue  # different skill entirely — not the same occurrence
            gap = abs(occurred - _as_utc(cand.last_event_at))
            if event.channel_id in channels:
                if gap <= same_cam_window:
                    return cand
            elif gap <= cross_cam_window:
                return cand
        return None

    def _absorb(self, incident: Incident, event: Event) -> None:
        """Fold an event into an existing incident."""
        occurred = _as_utc(event.occurred_at)
        incident.event_count += 1
        incident.last_event_at = max(_as_utc(incident.last_event_at), occurred)
        incident.first_event_at = min(_as_utc(incident.first_event_at), occurred)

        # Severity only ever ratchets up. An incident that started as "medium"
        # and then produced a critical detection is a critical incident.
        incident.severity = highest_severity(incident.severity, event.severity)

        name = event.channel_name or str(event.channel_id)
        channels = list(incident.channels or [])
        if name not in channels:
            channels.append(name)
            # Reassign rather than mutate: JSONB columns do not track in-place
            # list mutation without MutableList.
            incident.channels = channels

        incident.summary = self._summarise(incident, event)

    async def _open_incident(self, event: Event) -> Incident:
        occurred = _as_utc(event.occurred_at)
        name = event.channel_name or str(event.channel_id)
        incident = Incident(
            org_id=event.org_id,
            site_id=event.site_id,
            reference=await self._next_reference(event.org_id),
            title=self._title(event),
            severity=str(event.severity),
            state=IncidentState.NEW,
            event_count=1,
            first_event_at=occurred,
            last_event_at=occurred,
            channels=[name],
        )
        incident.summary = self._summarise(incident, event)
        self.db.add(incident)
        await self.db.flush()
        return incident

    def _title(self, event: Event) -> str:
        where = event.zone_name or event.channel_name
        base = humanise_skill(event.skill_id)
        return f"{base} — {where}"[:255] if where else base[:255]

    def _summarise(self, incident: Incident, event: Event) -> str:
        """Plain language. An operator should never read 'motion detected'."""
        if incident.event_count > 1:
            span = int(
                (_as_utc(incident.last_event_at) - _as_utc(incident.first_event_at)).total_seconds()
            )
            cams = len(incident.channels or [])
            where = f"{cams} cameras" if cams > 1 else (incident.channels or ["this camera"])[0]
            detail = (
                f"{incident.event_count} related detections over "
                f"{_human_duration(span)} on {where}."
            )
        else:
            detail = event.explanation or (
                f"{humanise_skill(event.skill_id)} on {event.channel_name or 'a camera'}."
            )
        return detail[:2000]

    async def _next_reference(self, org_id: uuid.UUID) -> str:
        """Human-quotable reference, unique per org (uq_incident_ref).

        Date-prefixed and sequential within the day, so "INC-20260813-0007" is
        something an operator can read over the phone. On collision — two
        concurrent ingests — we widen with a random suffix rather than retry a
        lock, because references are cosmetic and availability is not.
        """
        today = datetime.now(UTC).strftime("%Y%m%d")
        prefix = f"INC-{today}-"
        rows = (
            await self.db.execute(
                select(Incident.reference).where(
                    and_(Incident.org_id == org_id, Incident.reference.like(f"{prefix}%"))
                )
            )
        ).scalars()
        highest = 0
        for ref in rows:
            tail = ref.rsplit("-", 1)[-1]
            if tail.isdigit():
                highest = max(highest, int(tail))
        candidate = f"{prefix}{highest + 1:04d}"
        clash = (
            await self.db.execute(
                select(Incident.id).where(
                    and_(Incident.org_id == org_id, Incident.reference == candidate)
                )
            )
        ).scalar_one_or_none()
        if clash:
            candidate = f"{prefix}{highest + 1:04d}-{uuid.uuid4().hex[:4]}"
        return candidate


def _as_utc(value: datetime) -> datetime:
    """SQLite hands back naive datetimes; Postgres hands back aware ones."""
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value


def _human_duration(seconds: int) -> str:
    if seconds < 60:
        return f"{max(seconds, 1)} seconds"
    if seconds < 3600:
        return f"{seconds // 60} minutes"
    return f"{seconds / 3600:.1f} hours"
