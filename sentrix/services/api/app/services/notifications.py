"""Notification policy: who gets told, on which channel, and when not to.

This service exists to answer "should we interrupt a human?" — a question with
far more *no* answers than yes. Every guardrail below was chosen because
violating it is how alerting products get muted:

* **Tenant + site scope** — a user only ever hears about sites their membership
  covers. This is a security boundary, not a preference.
* **Camera deny-list** — a membership can exclude specific cameras (a changing
  room, an owner's office). A deny-list always wins, including over an explicit
  subscription.
* **RBAC** — you need ``incident:read`` to be told about an incident. Telling
  someone about something they cannot then open is worse than silence.
* **Alert budget** — the per-camera daily cap already modelled on
  ``ChannelSkill``. Past it we stop notifying, but keep recording.
* **Quiet hours** — from the channel-skill ``notify_config``. Critical severity
  overrides quiet hours; nothing else does, because a customer who is woken at
  3 a.m. for a cat turns the product off.
* **Severity floor** — per channel-skill.
* **Dedupe** — one notification per user per channel per event.

Nothing here sends anything. Creating a notification and delivering it are
deliberately separate so that ingest stays fast and delivery can retry.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, time
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

from sqlalchemy import and_, select
from sqlalchemy.exc import IntegrityError

from app.core.config import settings
from app.core.logging import get_logger
from app.core.metrics import NOTIFICATIONS_CREATED, NOTIFICATIONS_SUPPRESSED
from app.core.permissions import Permission, permissions_for_roles
from app.models.ai import ChannelSkill, Event, Incident
from app.models.enums import NotificationChannel, Severity
from app.models.partner import Notification
from app.models.tenancy import Membership, Organization, User
from app.services.correlation import humanise_skill, severity_rank
from app.services.delivery import STATUS_QUEUED, build_dedupe_key

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

log = get_logger(__name__)

DAY_KEYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")

# Channels a policy may emit without an explicit per-user preference.
DEFAULT_CHANNELS: tuple[str, ...] = (NotificationChannel.IN_APP, NotificationChannel.PUSH)


@dataclass(slots=True)
class NotificationOutcome:
    """What the policy decided, including everything it chose *not* to do."""

    created: list[Notification] = field(default_factory=list)
    suppressed: list[str] = field(default_factory=list)

    @property
    def count(self) -> int:
        return len(self.created)


class NotificationService:
    """Turns an escalated event into notifications for the right people."""

    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    # ------------------------------------------------------------- public
    async def notify_incident(
        self,
        incident: Incident,
        event: Event,
        *,
        channel_skill: ChannelSkill | None = None,
        is_new_incident: bool = True,
    ) -> NotificationOutcome:
        """Create notifications for one incident escalation.

        Only *new* incidents notify by default. An incident that absorbed its
        fourth detection is the same problem the operator was already told
        about — re-alerting is precisely the noise correlation exists to stop.
        The exception is a severity escalation, which is new information.
        """
        outcome = NotificationOutcome()

        if not is_new_incident:
            outcome.suppressed.append("already_notified")
            NOTIFICATIONS_SUPPRESSED.labels("already_notified").inc()
            return outcome

        notify_config = _notify_config(channel_skill)

        # Severity floor from the channel-skill configuration.
        floor = str((channel_skill.severity if channel_skill else None) or Severity.LOW)
        if severity_rank(incident.severity) < severity_rank(floor):
            outcome.suppressed.append("below_channel_severity_floor")
            NOTIFICATIONS_SUPPRESSED.labels("below_channel_severity_floor").inc()
            return outcome

        # Explicit operator suppression on this camera+skill.
        if channel_skill is not None and channel_skill.suppressed_until is not None:
            until = _as_utc(channel_skill.suppressed_until)
            if until > datetime.now(UTC):
                reason = channel_skill.suppress_reason or "manually suppressed"
                outcome.suppressed.append(f"suppressed:{reason}")
                NOTIFICATIONS_SUPPRESSED.labels("channel_suppressed").inc()
                return outcome

        # Alert budget. Critical never gets budgeted away — running out of
        # allowance is not a reason to stay silent about a weapon.
        if channel_skill is not None and str(incident.severity) != Severity.CRITICAL:
            if channel_skill.alerts_today >= channel_skill.alert_budget_day:
                outcome.suppressed.append("alert_budget_exhausted")
                NOTIFICATIONS_SUPPRESSED.labels("alert_budget_exhausted").inc()
                return outcome

        # Quiet hours, evaluated in the organisation's timezone.
        tz = await self._org_timezone(incident.org_id)
        if self._in_quiet_hours(notify_config.get("quiet_hours"), tz):
            if str(incident.severity) != Severity.CRITICAL:
                outcome.suppressed.append("quiet_hours")
                NOTIFICATIONS_SUPPRESSED.labels("quiet_hours").inc()
                return outcome

        recipients = await self.resolve_recipients(incident)
        if not recipients:
            outcome.suppressed.append("no_eligible_recipients")
            NOTIFICATIONS_SUPPRESSED.labels("no_eligible_recipients").inc()
            return outcome

        channels = _channels(notify_config)
        title, body = self._compose(incident, event)

        for user_id, language in recipients:
            for channel in channels:
                notification = await self._create(
                    org_id=incident.org_id,
                    user_id=user_id,
                    channel=channel,
                    title=title,
                    body=body,
                    language=language,
                    severity=str(incident.severity),
                    incident_id=incident.id,
                    event_id=event.id,
                    thumb_key=event.thumb_key,
                )
                if notification is not None:
                    outcome.created.append(notification)

        # Org-wide webhook fan-out is not per-user: a webhook is a system
        # integration, so it fires once with no user attached.
        if NotificationChannel.WEBHOOK in channels or notify_config.get("webhook"):
            hook = await self._create(
                org_id=incident.org_id,
                user_id=None,
                channel=NotificationChannel.WEBHOOK,
                title=title,
                body=body,
                language="en",
                severity=str(incident.severity),
                incident_id=incident.id,
                event_id=event.id,
                thumb_key=event.thumb_key,
            )
            if hook is not None:
                outcome.created.append(hook)

        if outcome.created and channel_skill is not None:
            channel_skill.alerts_today += 1

        log.info(
            "notifications_created",
            incident=incident.reference,
            count=outcome.count,
            suppressed=outcome.suppressed,
        )
        return outcome

    async def resolve_recipients(self, incident: Incident) -> list[tuple[uuid.UUID, str]]:
        """Members entitled to hear about this incident.

        Returns ``(user_id, language)`` — language matters because the alert
        text is what a shop owner in Coimbatore actually reads.
        """
        memberships = list(
            (
                await self.db.execute(
                    select(Membership).where(
                        and_(
                            Membership.org_id == incident.org_id,
                            Membership.revoked_at.is_(None),
                        )
                    )
                )
            )
            .scalars()
            .all()
        )

        channel_ids = await self._incident_channel_ids(incident)
        now = datetime.now(UTC)
        out: list[tuple[uuid.UUID, str]] = []

        for m in memberships:
            if m.expires_at and _as_utc(m.expires_at) < now:
                continue

            # RBAC: no incident:read, no alert.
            perms = permissions_for_roles([m.role_name])
            if Permission.INCIDENT_READ not in perms and Permission.PLATFORM_ADMIN not in perms:
                continue

            # Site scope. None means "all sites".
            if m.site_scope is not None:
                scoped = {str(s) for s in m.site_scope}
                if str(incident.site_id) not in scoped:
                    continue

            # Camera deny-list wins over everything. If every camera that
            # contributed to this incident is denied to this user, they must
            # not be told it happened.
            denied = {str(c) for c in (m.camera_deny or [])}
            if denied and channel_ids and {str(c) for c in channel_ids} <= denied:
                continue

            user = await self.db.get(User, m.user_id)
            if not user or user.deleted_at:
                continue
            out.append((user.id, user.preferred_language or settings.DEFAULT_LANGUAGE))

        return out

    async def mark_read(
        self, notification_id: uuid.UUID, user_id: uuid.UUID, org_id: uuid.UUID
    ) -> Notification | None:
        """Mark one notification read. Tenant- and owner-checked by the caller."""
        row = await self.db.get(Notification, notification_id)
        if row is None or row.org_id != org_id:
            return None
        if row.user_id is not None and row.user_id != user_id:
            return None
        if row.read_at is None:
            row.read_at = datetime.now(UTC)
            await self.db.flush()
        return row

    async def mark_all_read(self, user_id: uuid.UUID, org_id: uuid.UUID) -> int:
        rows = list(
            (
                await self.db.execute(
                    select(Notification).where(
                        and_(
                            Notification.org_id == org_id,
                            Notification.user_id == user_id,
                            Notification.read_at.is_(None),
                        )
                    )
                )
            )
            .scalars()
            .all()
        )
        now = datetime.now(UTC)
        for row in rows:
            row.read_at = now
        await self.db.flush()
        return len(rows)

    async def unread_count(self, user_id: uuid.UUID, org_id: uuid.UUID) -> int:
        from sqlalchemy import func

        return int(
            (
                await self.db.execute(
                    select(func.count(Notification.id)).where(
                        and_(
                            Notification.org_id == org_id,
                            Notification.user_id == user_id,
                            Notification.read_at.is_(None),
                        )
                    )
                )
            ).scalar_one()
            or 0
        )

    # ---------------------------------------------------------- internals
    async def _create(
        self,
        *,
        org_id: uuid.UUID,
        user_id: uuid.UUID | None,
        channel: str,
        title: str,
        body: str,
        language: str,
        severity: str,
        incident_id: uuid.UUID | None,
        event_id: uuid.UUID | None,
        thumb_key: str | None,
    ) -> Notification | None:
        """Insert one notification, or nothing if it is a duplicate."""
        dedupe = build_dedupe_key(
            user_id=user_id, channel=channel, event_id=event_id, incident_id=incident_id
        )
        existing = (
            await self.db.execute(select(Notification).where(Notification.dedupe_key == dedupe))
        ).scalar_one_or_none()
        if existing is not None:
            NOTIFICATIONS_SUPPRESSED.labels("duplicate").inc()
            return None

        row = Notification(
            org_id=org_id,
            user_id=user_id,
            channel=channel,
            title=title[:255],
            body=body,
            language=language[:2],
            severity=severity,
            deep_link=f"/incidents/{incident_id}" if incident_id else None,
            thumb_url=thumb_key,
            event_id=event_id,
            incident_id=incident_id,
            status=STATUS_QUEUED,
            dedupe_key=dedupe,
        )
        self.db.add(row)
        try:
            await self.db.flush()
        except IntegrityError:
            # Concurrent ingest won the race. Their row is as good as ours.
            await self.db.rollback()
            NOTIFICATIONS_SUPPRESSED.labels("duplicate").inc()
            return None
        NOTIFICATIONS_CREATED.labels(channel, severity).inc()
        return row

    def _compose(self, incident: Incident, event: Event) -> tuple[str, str]:
        """Plain language an operator can act on, never a raw score."""
        where = event.zone_name or event.channel_name or "a camera"
        title = incident.title or humanise_skill(event.skill_id)
        body = event.explanation or incident.summary or f"{humanise_skill(event.skill_id)} at {where}."
        if incident.event_count > 1:
            body = f"{body} ({incident.event_count} related detections.)"
        return title, f"{body} Reference {incident.reference}."

    async def _incident_channel_ids(self, incident: Incident) -> list[uuid.UUID]:
        rows = (
            await self.db.execute(
                select(Event.channel_id).where(Event.incident_id == incident.id).distinct()
            )
        ).scalars()
        return [r for r in rows if r is not None]

    async def _org_timezone(self, org_id: uuid.UUID) -> ZoneInfo:
        org = await self.db.get(Organization, org_id)
        name = getattr(org, "timezone", None) or settings.DEFAULT_TIMEZONE
        try:
            return ZoneInfo(name)
        except Exception:  # noqa: BLE001 - a bad tz must not block an alert
            return ZoneInfo(settings.DEFAULT_TIMEZONE)

    def _in_quiet_hours(self, window: dict[str, Any] | None, tz: ZoneInfo) -> bool:
        if not window:
            return False
        start = _parse_time(window.get("from") or window.get("from_time"))
        end = _parse_time(window.get("to") or window.get("to_time"))
        if start is None or end is None:
            return False

        now = datetime.now(tz)
        days = window.get("days") or list(DAY_KEYS)
        today = DAY_KEYS[now.weekday()]
        current = now.time()

        if start <= end:
            inside = start <= current < end
            return inside and today in days
        # Window crosses midnight (22:00 → 06:00). The "day" the window belongs
        # to is the day it started on, so an 02:00 alert is inside Friday's
        # 22:00–06:00 window even though it is Saturday.
        if current >= start:
            return today in days
        yesterday = DAY_KEYS[(now.weekday() - 1) % 7]
        return current < end and yesterday in days


def _notify_config(channel_skill: ChannelSkill | None) -> dict[str, Any]:
    if channel_skill is None:
        return {}
    cfg = channel_skill.notify_config
    return dict(cfg) if isinstance(cfg, dict) else {}


def _channels(notify_config: dict[str, Any]) -> list[str]:
    raw = notify_config.get("channels")
    valid = {c.value for c in NotificationChannel}
    if isinstance(raw, list) and raw:
        picked = [str(c) for c in raw if str(c) in valid]
        if picked:
            # in_app is never optional: it is the record the operator sees when
            # they open the app, independent of any push transport.
            if NotificationChannel.IN_APP not in picked:
                picked.insert(0, NotificationChannel.IN_APP)
            return picked
    return list(DEFAULT_CHANNELS)


def _parse_time(value: Any) -> time | None:
    if not isinstance(value, str) or ":" not in value:
        return None
    try:
        hh, mm = value.split(":")[:2]
        return time(int(hh), int(mm))
    except (TypeError, ValueError):
        return None


def _as_utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value
