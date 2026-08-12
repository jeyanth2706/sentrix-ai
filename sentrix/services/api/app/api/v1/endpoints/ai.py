"""Skills, events, incidents, natural-language search and the AI Copilot."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from time import perf_counter
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, status
from fastapi.responses import StreamingResponse
from sqlalchemy import and_, func, select

from app.api.deps import (
    CurrentUserDep,
    DbSession,
    OrgId,
    PaginationDep,
    RateLimit,
    RequirePermission,
    require_gated_skill_authorisation,
)
from app.core.config import settings
from app.core.exceptions import Forbidden, NotFound, ValidationFailed
from app.core.logging import get_logger
from app.core.metrics import (
    EVENT_PROCESSING_LATENCY,
    EVENTS_DUPLICATE,
    EVENTS_INGESTED,
    NOTIFICATIONS_SUPPRESSED,
)
from app.core.permissions import GATED_SKILLS, Permission
from app.models.ai import ChannelSkill, Event, Incident, IncidentComment, Skill
from app.models.device import Channel
from app.schemas.ai import (
    ChannelSkillIn,
    ChannelSkillOut,
    CopilotRequest,
    CopilotResponse,
    DailyBrief,
    EventBatch,
    EventMedia,
    EventOut,
    FeedbackIn,
    IncidentOut,
    IncidentUpdate,
    NaturalSearchRequest,
    SearchResponse,
    SimulationRequest,
    SimulationResult,
    SkillOut,
    TimelineEntryOut,
)
from app.schemas.ai import (
    IncidentComment as IncidentCommentIn,
)
from app.schemas.common import OkResponse, Page
from app.services.audit import AuditAction, AuditService
from app.services.billing import BillingService
from app.services.copilot import CopilotService
from app.services.correlation import CorrelationService
from app.services.incidents import IncidentService
from app.services.notifications import NotificationService
from app.services.search import SearchService
from app.services.skills import CALIBRATION_HOURS, SkillService
from app.services.tracks import TrackIndexService

log = get_logger(__name__)
router = APIRouter()


def _enforce_site_scope(user: Any, site_id: uuid.UUID) -> None:
    """A site-scoped operator must not read an incident from another site.

    Tenant isolation is already handled by ``org_id``; this is the second,
    finer boundary that keeps a franchise manager out of a sibling branch.
    """
    if user.site_scope is not None and str(site_id) not in [str(s) for s in user.site_scope]:
        raise Forbidden("Your access does not include this site.")

CONFIDENCE_LABELS = [
    (0.90, "very likely"),
    (0.75, "likely"),
    (0.60, "possible"),
    (0.00, "uncertain"),
]


def confidence_label(c: float) -> str:
    for threshold, label in CONFIDENCE_LABELS:
        if c >= threshold:
            return label
    return "uncertain"


def _to_event_out(e: Event) -> EventOut:
    return EventOut(
        id=e.id,
        org_id=e.org_id,
        site_id=e.site_id,
        channel_id=e.channel_id,
        channel_name=e.channel_name,
        skill_id=e.skill_id,
        skill_version=e.skill_version,
        occurred_at=e.occurred_at,
        detected_at=e.detected_at,
        severity=e.severity,
        confidence=e.confidence,
        confidence_label=confidence_label(e.confidence),
        verified_by_vlm=e.verified_by_vlm,
        explanation=e.explanation,
        object_class=e.object_class,
        object_count=e.object_count,
        attributes=e.attributes or {},
        zone_name=e.zone_name,
        media=EventMedia(clip_duration_s=e.clip_duration_s) if e.clip_key else None,
        inference_location=e.inference_location,
        model_ids=e.model_ids or {},
        incident_id=e.incident_id,
        feedback=e.feedback,
    )


# ----------------------------------------------------------------- skills
@router.get("/skills", response_model=list[SkillOut], summary="Skill catalogue")
async def list_skills(
    db: DbSession,
    tier: Annotated[str | None, Query()] = None,
    category: Annotated[str | None, Query()] = None,
    india_only: Annotated[bool, Query()] = False,
) -> list[SkillOut]:
    stmt = select(Skill)
    if tier:
        stmt = stmt.where(Skill.tier == tier)
    if category:
        stmt = stmt.where(Skill.category == category)
    if india_only:
        stmt = stmt.where(Skill.india_specific.is_(True))
    rows = list((await db.execute(stmt.order_by(Skill.category, Skill.id))).scalars().all())
    return [
        SkillOut(
            id=s.id,
            name=s.name,
            category=s.category,
            tier=s.tier,
            version=s.version,
            description=s.description,
            min_hw_profile=s.min_hw_profile,
            fps_cost=s.fps_cost,
            published_precision=s.published_precision,
            published_recall=s.published_recall,
            max_fp_per_day=s.max_fp_per_day,
            requires_attestation=s.requires_attestation,
            is_beta=s.is_beta,
            price_rupees_month=s.price_paise_month / 100,
            india_specific=s.india_specific,
            config_schema=s.config_schema or {},
        )
        for s in rows
    ]


@router.get(
    "/channels/{channel_id}/skills",
    response_model=list[ChannelSkillOut],
    summary="Skills enabled on a channel",
)
async def channel_skills(
    channel_id: uuid.UUID, db: DbSession, org_id: OrgId
) -> list[ChannelSkillOut]:
    rows = list(
        (
            await db.execute(
                select(ChannelSkill).where(
                    and_(ChannelSkill.channel_id == channel_id, ChannelSkill.org_id == org_id)
                )
            )
        )
        .scalars()
        .all()
    )
    out = []
    for cs in rows:
        skill = await db.get(Skill, cs.skill_id)
        out.append(
            ChannelSkillOut(
                id=cs.id,
                channel_id=cs.channel_id,
                skill_id=cs.skill_id,
                skill_name=skill.name if skill else None,
                tier=skill.tier if skill else None,
                skill_version=cs.skill_version,
                enabled=cs.enabled,
                config=cs.config or {},
                confidence_threshold=cs.confidence_threshold,
                auto_threshold=cs.auto_threshold,
                severity=cs.severity,
                schedule=cs.schedule,
                alert_budget_day=cs.alert_budget_day,
                alerts_today=cs.alerts_today,
                suppressed_until=cs.suppressed_until,
                simulated_at=cs.simulated_at,
                sim_predicted_per_day=cs.sim_predicted_per_day,
                created_at=cs.created_at,
            )
        )
    return out


@router.post(
    "/channels/{channel_id}/skills/{skill_id}/simulate",
    response_model=SimulationResult,
    dependencies=[Depends(RequirePermission(Permission.SKILL_MANAGE))],
    summary="Simulate a skill config before arming it",
)
async def simulate_skill(
    channel_id: uuid.UUID,
    skill_id: str,
    payload: SimulationRequest,
    db: DbSession,
    org_id: OrgId,
) -> SimulationResult:
    """Mandatory commissioning step. Shows the installer exactly how many
    alerts a configuration will produce *before* the camera goes live —
    arming AI cold produces a flood of false positives on day one and a
    churned customer on day three."""
    ch = await db.get(Channel, channel_id)
    if not ch or ch.org_id != org_id or ch.deleted_at:
        raise NotFound(f"Channel {channel_id} not found.")
    try:
        result = await SkillService(db).simulate(
            channel_id, skill_id, payload.config, payload.confidence_threshold, payload.hours
        )
    except ValueError as exc:
        raise ValidationFailed(str(exc)) from exc
    return SimulationResult(**result)


@router.put(
    "/channels/{channel_id}/skills/{skill_id}",
    response_model=ChannelSkillOut,
    dependencies=[Depends(RequirePermission(Permission.SKILL_MANAGE))],
    summary="Enable or reconfigure a skill on a channel",
)
async def set_channel_skill(
    channel_id: uuid.UUID,
    skill_id: str,
    payload: ChannelSkillIn,
    db: DbSession,
    org_id: OrgId,
    user: CurrentUserDep,
) -> ChannelSkillOut:
    """Enabling a skill converts the channel into a billable AI channel.

    Gated skills (face recognition, ANPR, weapon detection) additionally
    require a legal attestation, a two-person DPIA and recent MFA.
    """
    ch = await db.get(Channel, channel_id)
    if not ch or ch.org_id != org_id or ch.deleted_at:
        raise NotFound(f"Channel {channel_id} not found.")

    skill = await db.get(Skill, skill_id)
    if not skill:
        raise NotFound(f"Unknown skill '{skill_id}'.")

    if skill_id in GATED_SKILLS:
        await require_gated_skill_authorisation(skill_id, db, user, org_id)

    audit = AuditService(db)
    svc = SkillService(db)

    existing = (
        await db.execute(
            select(ChannelSkill).where(
                and_(ChannelSkill.channel_id == channel_id, ChannelSkill.skill_id == skill_id)
            )
        )
    ).scalar_one_or_none()

    sim_per_day = None
    sim_at = None
    if payload.enabled and not payload.skip_simulation:
        sim = await svc.simulate(
            channel_id,
            skill_id,
            payload.config,
            payload.confidence_threshold,
            CALIBRATION_HOURS,
        )
        sim_per_day = sim["predicted_alerts_per_day"]
        sim_at = datetime.now(UTC)
        if not sim["within_budget"]:
            raise ValidationFailed(
                sim["recommendation"],
                extra={
                    "predicted_alerts_per_day": sim_per_day,
                    "alert_budget": sim["alert_budget"],
                    "warnings": sim["warnings"],
                    "override": "Set skip_simulation=true to arm anyway (not recommended).",
                },
            )

    if existing:
        existing.enabled = payload.enabled
        existing.config = payload.config
        existing.confidence_threshold = payload.confidence_threshold
        existing.severity = payload.severity
        existing.schedule = payload.schedule.model_dump() if payload.schedule else None
        existing.notify_config = payload.notify.model_dump() if payload.notify else {}
        existing.alert_budget_day = payload.alert_budget_day
        existing.sim_predicted_per_day = sim_per_day
        existing.simulated_at = sim_at
        cs = existing
    else:
        cs = ChannelSkill(
            org_id=org_id,
            channel_id=channel_id,
            skill_id=skill_id,
            skill_version=skill.version,
            enabled=payload.enabled,
            config=payload.config,
            confidence_threshold=payload.confidence_threshold,
            severity=payload.severity,
            schedule=payload.schedule.model_dump() if payload.schedule else None,
            notify_config=payload.notify.model_dump() if payload.notify else {},
            alert_budget_day=payload.alert_budget_day,
            sim_predicted_per_day=sim_per_day,
            simulated_at=sim_at,
            enabled_by=user.id,
        )
        db.add(cs)

    await db.flush()

    active = int(
        (
            await db.execute(
                select(func.count(ChannelSkill.id)).where(
                    and_(
                        ChannelSkill.channel_id == channel_id,
                        ChannelSkill.enabled.is_(True),
                    )
                )
            )
        ).scalar_one()
        or 0
    )
    was_ai = ch.ai_enabled
    ch.ai_enabled = active > 0
    if ch.ai_enabled and not was_ai:
        ch.ai_enabled_at = datetime.now(UTC)
        # 48-hour learning window before alerts arm — this is what turns a
        # technical necessity into a demonstration of sophistication.
        ch.calibration_until = datetime.now(UTC) + timedelta(hours=CALIBRATION_HOURS)

    await audit.record(
        AuditAction.GATED_SKILL_ENABLED
        if skill_id in GATED_SKILLS
        else (AuditAction.SKILL_ENABLED if payload.enabled else AuditAction.SKILL_DISABLED),
        org_id=org_id,
        actor_id=user.id,
        resource_type="channel_skill",
        resource_id=cs.id,
        channel_id=channel_id,
        site_id=ch.site_id,
        meta={
            "skill_id": skill_id,
            "enabled": payload.enabled,
            "threshold": payload.confidence_threshold,
            "predicted_alerts_per_day": sim_per_day,
        },
    )
    await db.flush()
    await BillingService(db).sync_subscription_quantities(ch.site_id)

    return ChannelSkillOut(
        id=cs.id,
        channel_id=cs.channel_id,
        skill_id=cs.skill_id,
        skill_name=skill.name,
        tier=skill.tier,
        skill_version=cs.skill_version,
        enabled=cs.enabled,
        config=cs.config or {},
        confidence_threshold=cs.confidence_threshold,
        severity=cs.severity,
        schedule=cs.schedule,
        alert_budget_day=cs.alert_budget_day,
        alerts_today=cs.alerts_today,
        simulated_at=cs.simulated_at,
        sim_predicted_per_day=cs.sim_predicted_per_day,
        created_at=cs.created_at,
    )


@router.delete(
    "/channels/{channel_id}/skills/{skill_id}",
    response_model=OkResponse,
    dependencies=[Depends(RequirePermission(Permission.SKILL_MANAGE))],
    summary="Disable a skill",
)
async def delete_channel_skill(
    channel_id: uuid.UUID, skill_id: str, db: DbSession, org_id: OrgId, user: CurrentUserDep
) -> OkResponse:
    cs = (
        await db.execute(
            select(ChannelSkill).where(
                and_(
                    ChannelSkill.channel_id == channel_id,
                    ChannelSkill.skill_id == skill_id,
                    ChannelSkill.org_id == org_id,
                )
            )
        )
    ).scalar_one_or_none()
    if not cs:
        raise NotFound("That skill is not enabled on this channel.")
    await db.delete(cs)
    await db.flush()

    ch = await db.get(Channel, channel_id)
    if ch:
        active = int(
            (
                await db.execute(
                    select(func.count(ChannelSkill.id)).where(
                        and_(
                            ChannelSkill.channel_id == channel_id,
                            ChannelSkill.enabled.is_(True),
                        )
                    )
                )
            ).scalar_one()
            or 0
        )
        ch.ai_enabled = active > 0
        await db.flush()
        await BillingService(db).sync_subscription_quantities(ch.site_id)

    await AuditService(db).record(
        AuditAction.SKILL_DISABLED,
        org_id=org_id,
        actor_id=user.id,
        resource_type="channel_skill",
        channel_id=channel_id,
        meta={"skill_id": skill_id},
    )
    return OkResponse(message=f"'{skill_id}' disabled on this channel.")


# ----------------------------------------------------------------- events
@router.get("/events", response_model=Page[EventOut], summary="Query events")
async def list_events(
    db: DbSession,
    org_id: OrgId,
    user: CurrentUserDep,
    page: PaginationDep,
    time_from: Annotated[datetime | None, Query(alias="from")] = None,
    time_to: Annotated[datetime | None, Query(alias="to")] = None,
    site_id: Annotated[uuid.UUID | None, Query()] = None,
    channel_id: Annotated[uuid.UUID | None, Query()] = None,
    skill_id: Annotated[str | None, Query()] = None,
    severity: Annotated[str | None, Query()] = None,
    min_confidence: Annotated[float | None, Query(ge=0, le=1)] = None,
) -> Page[EventOut]:
    time_to = time_to or datetime.now(UTC)
    time_from = time_from or (time_to - timedelta(days=1))

    stmt = select(Event).where(
        and_(
            Event.org_id == org_id,
            Event.occurred_at >= time_from,
            Event.occurred_at <= time_to,
        )
    )
    if site_id:
        stmt = stmt.where(Event.site_id == site_id)
    if channel_id:
        stmt = stmt.where(Event.channel_id == channel_id)
    if skill_id:
        stmt = stmt.where(Event.skill_id == skill_id)
    if severity:
        stmt = stmt.where(Event.severity == severity)
    if min_confidence is not None:
        stmt = stmt.where(Event.confidence >= min_confidence)
    if user.site_scope is not None:
        stmt = stmt.where(Event.site_id.in_([uuid.UUID(str(s)) for s in user.site_scope]))
    if user.camera_deny:
        stmt = stmt.where(Event.channel_id.notin_([uuid.UUID(str(c)) for c in user.camera_deny]))

    rows = list(
        (await db.execute(stmt.order_by(Event.occurred_at.desc()).limit(page.limit + 1)))
        .scalars()
        .all()
    )
    has_more = len(rows) > page.limit
    return Page[EventOut](data=[_to_event_out(e) for e in rows[: page.limit]], has_more=has_more)


@router.post(
    "/events/ingest",
    response_model=dict,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Ingest a batch of edge-detected events (idempotent)",
)
async def ingest_events(payload: EventBatch, db: DbSession, org_id: OrgId) -> dict[str, Any]:
    """Called by the edge agent. Every event carries a client-generated
    idempotency key so a store-and-forward replay after reconnection cannot
    create duplicates.

    The full value chain runs here — persist → correlate → index → notify —
    but *delivery does not*. Notifications are created in a ``queued`` state
    and the delivery worker drains them. The edge agent must never wait on an
    SMS gateway to acknowledge its batch: a slow provider would push back on
    ingest and start dropping detections, which is the one failure a security
    system may not have.
    """
    accepted, duplicates, rejected = 0, 0, 0
    incidents_created, incidents_correlated, tracks_indexed, notifications = 0, 0, 0, 0
    svc = SkillService(db)
    correlator = CorrelationService(db)
    indexer = TrackIndexService(db)
    notifier = NotificationService(db)

    for ev in payload.events:
        started = perf_counter()
        outcome = "accepted"

        dupe = (
            await db.execute(select(Event.id).where(Event.idempotency_key == ev.idempotency_key))
        ).scalar_one_or_none()
        if dupe:
            duplicates += 1
            EVENTS_DUPLICATE.inc()
            EVENT_PROCESSING_LATENCY.labels("duplicate").observe(perf_counter() - started)
            continue

        # Ownership check. An edge node authenticated for org A must not be
        # able to write an event onto org B's camera by guessing a channel id.
        ch = await db.get(Channel, ev.channel_id)
        if not ch or ch.org_id != org_id or ch.deleted_at is not None:
            rejected += 1
            EVENT_PROCESSING_LATENCY.labels("rejected").observe(perf_counter() - started)
            continue

        cs = (
            await db.execute(
                select(ChannelSkill).where(
                    and_(
                        ChannelSkill.channel_id == ev.channel_id,
                        ChannelSkill.skill_id == ev.skill_id,
                    )
                )
            )
        ).scalar_one_or_none()

        # Roll the daily counter over before the policy layer reads it.
        # ``notified`` records whether this event was allowed to raise an
        # alert; the notification service decides who actually hears about it.
        within_budget = True
        if cs:
            within_budget = await svc.check_alert_budget(cs)

        event = Event(
            occurred_at=ev.occurred_at,
            org_id=org_id,
            site_id=ch.site_id,
            channel_id=ev.channel_id,
            channel_name=ch.display_name,
            skill_id=ev.skill_id,
            skill_version=ev.skill_version,
            detected_at=datetime.now(UTC),
            severity=ev.severity,
            confidence=ev.confidence,
            verified_by_vlm=ev.verified_by_vlm,
            explanation=ev.explanation,
            object_class=ev.object_class,
            object_count=ev.object_count,
            attributes=ev.attributes,
            zone_name=ev.zone_name,
            thumb_key=ev.thumb_key,
            clip_key=ev.clip_key,
            clip_duration_s=ev.clip_duration_s,
            model_ids=ev.model_ids,
            idempotency_key=ev.idempotency_key,
            notified=False,
        )
        db.add(event)
        await db.flush()  # assigns event.id, needed by correlation and tracks
        accepted += 1
        EVENTS_INGESTED.labels(ev.skill_id, str(ev.severity)).inc()

        # 1. Correlate into an incident (or deliberately into nothing).
        result = await correlator.correlate(event)
        if result.created:
            incidents_created += 1
        elif result.correlated:
            incidents_correlated += 1

        # 2. Project into the searchable track index. This happens for every
        #    event, including informational ones that never raise an incident —
        #    "show me vehicles at the entrance yesterday" must find them.
        if await indexer.index_event(event) is not None:
            tracks_indexed += 1

        # 3. Notification policy. Only escalated events reach a human, and
        #    only if every guardrail agrees.
        if result.incident is not None and within_budget:
            decision = await notifier.notify_incident(
                result.incident,
                event,
                channel_skill=cs,
                is_new_incident=result.created or result.escalated,
            )
            notifications += decision.count
            if decision.count:
                event.notified = True
        elif result.incident is not None and not within_budget:
            outcome = "budget_exhausted"
            NOTIFICATIONS_SUPPRESSED.labels("alert_budget_exhausted").inc()

        EVENT_PROCESSING_LATENCY.labels(outcome).observe(perf_counter() - started)

    await db.flush()
    log.info(
        "events_ingested",
        org_id=str(org_id),
        accepted=accepted,
        duplicates=duplicates,
        rejected=rejected,
        incidents_created=incidents_created,
        notifications=notifications,
    )
    return {
        "accepted": accepted,
        "duplicates": duplicates,
        "rejected": rejected,
        "total": len(payload.events),
        "incidents_created": incidents_created,
        "incidents_correlated": incidents_correlated,
        "tracks_indexed": tracks_indexed,
        "notifications_queued": notifications,
    }


@router.post(
    "/events/{event_id}/feedback",
    response_model=OkResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Submit accuracy feedback on an event",
)
async def event_feedback(
    event_id: uuid.UUID,
    payload: FeedbackIn,
    db: DbSession,
    org_id: OrgId,
    user: CurrentUserDep,
) -> OkResponse:
    """One tap. Immediately adapts this camera's threshold and enters the
    hard-negative mining queue. Feedback never auto-trains a model."""
    ev = await db.get(Event, event_id)
    if not ev or ev.org_id != org_id:
        raise NotFound(f"Event {event_id} not found.")

    ev.feedback = payload.verdict
    ev.feedback_by = user.id
    ev.feedback_at = datetime.now(UTC)
    ev.feedback_reason = payload.reason

    message = "Thanks — recorded."
    if payload.verdict == "wrong":
        cs = (
            await db.execute(
                select(ChannelSkill).where(
                    and_(
                        ChannelSkill.channel_id == ev.channel_id,
                        ChannelSkill.skill_id == ev.skill_id,
                    )
                )
            )
        ).scalar_one_or_none()
        if cs:
            current = cs.auto_threshold or cs.confidence_threshold
            cs.auto_threshold = min(0.95, current + 0.02)
            message = (
                f"Thanks — this camera's threshold for {ev.skill_id} has been raised "
                f"to {cs.auto_threshold:.2f} and the frame has been queued for review."
            )

    await AuditService(db).record(
        AuditAction.EVENT_FEEDBACK,
        org_id=org_id,
        actor_id=user.id,
        resource_type="event",
        resource_id=event_id,
        channel_id=ev.channel_id,
        meta={"verdict": payload.verdict, "reason": payload.reason},
    )
    return OkResponse(message=message)


# -------------------------------------------------------------- incidents
@router.get("/incidents", response_model=Page[IncidentOut], summary="List incidents")
async def list_incidents(
    db: DbSession,
    org_id: OrgId,
    user: CurrentUserDep,
    page: PaginationDep,
    state: Annotated[str | None, Query()] = None,
    severity: Annotated[str | None, Query()] = None,
    site_id: Annotated[uuid.UUID | None, Query()] = None,
    channel_id: Annotated[uuid.UUID | None, Query()] = None,
    since: Annotated[datetime | None, Query()] = None,
    until: Annotated[datetime | None, Query()] = None,
) -> Page[IncidentOut]:
    stmt = select(Incident).where(Incident.org_id == org_id)
    if state:
        stmt = stmt.where(Incident.state == state)
    if severity:
        stmt = stmt.where(Incident.severity == severity)
    if site_id:
        # Ask for a site you cannot see and you get a 403, not an empty list —
        # an empty list would imply the site exists and is quiet.
        _enforce_site_scope(user, site_id)
        stmt = stmt.where(Incident.site_id == site_id)
    if channel_id:
        # ``channels`` is a JSON array of the cameras that contributed. It is
        # small (one incident spans a handful of cameras), so a correlated
        # EXISTS against events is clearer and more portable than JSON
        # containment operators that differ between Postgres and SQLite.
        stmt = stmt.where(
            select(Event.id)
            .where(and_(Event.incident_id == Incident.id, Event.channel_id == channel_id))
            .exists()
        )
    if since:
        stmt = stmt.where(Incident.last_event_at >= since)
    if until:
        stmt = stmt.where(Incident.first_event_at <= until)
    if user.site_scope is not None:
        stmt = stmt.where(Incident.site_id.in_([uuid.UUID(str(s)) for s in user.site_scope]))
    rows = list(
        (await db.execute(stmt.order_by(Incident.created_at.desc()).limit(page.limit + 1)))
        .scalars()
        .all()
    )
    has_more = len(rows) > page.limit
    return Page[IncidentOut](
        data=[IncidentOut.model_validate(i) for i in rows[: page.limit]],
        has_more=has_more,
    )


@router.patch(
    "/incidents/{incident_id}",
    response_model=IncidentOut,
    dependencies=[Depends(RequirePermission(Permission.INCIDENT_MANAGE))],
    summary="Update an incident",
)
async def update_incident(
    incident_id: uuid.UUID,
    payload: IncidentUpdate,
    db: DbSession,
    org_id: OrgId,
    user: CurrentUserDep,
) -> IncidentOut:
    svc = IncidentService(db)
    inc = await svc.get(incident_id, org_id)
    if not inc:
        raise NotFound(f"Incident {incident_id} not found.")
    _enforce_site_scope(user, inc.site_id)

    data = payload.model_dump(exclude_unset=True)
    inc = await svc.apply(inc, data, actor_id=user.id, org_id=org_id)
    return IncidentOut.model_validate(inc)


@router.get(
    "/incidents/{incident_id}",
    response_model=IncidentOut,
    dependencies=[Depends(RequirePermission(Permission.INCIDENT_READ))],
    summary="Get one incident",
)
async def get_incident(
    incident_id: uuid.UUID,
    db: DbSession,
    org_id: OrgId,
    user: CurrentUserDep,
) -> IncidentOut:
    inc = await IncidentService(db).get(incident_id, org_id)
    if not inc:
        raise NotFound(f"Incident {incident_id} not found.")
    _enforce_site_scope(user, inc.site_id)
    return IncidentOut.model_validate(inc)


@router.get(
    "/incidents/{incident_id}/timeline",
    response_model=list[TimelineEntryOut],
    dependencies=[Depends(RequirePermission(Permission.INCIDENT_READ))],
    summary="Full causal timeline: event → incident → notification → action → resolution",
)
async def incident_timeline(
    incident_id: uuid.UUID,
    db: DbSession,
    org_id: OrgId,
    user: CurrentUserDep,
) -> list[TimelineEntryOut]:
    svc = IncidentService(db)
    inc = await svc.get(incident_id, org_id)
    if not inc:
        raise NotFound(f"Incident {incident_id} not found.")
    _enforce_site_scope(user, inc.site_id)
    return [TimelineEntryOut.model_validate(e, from_attributes=True) for e in await svc.timeline(inc)]


@router.get(
    "/incidents/{incident_id}/events",
    response_model=list[EventOut],
    dependencies=[Depends(RequirePermission(Permission.INCIDENT_READ))],
    summary="Events correlated into this incident",
)
async def incident_events(
    incident_id: uuid.UUID,
    db: DbSession,
    org_id: OrgId,
    user: CurrentUserDep,
) -> list[EventOut]:
    inc = await IncidentService(db).get(incident_id, org_id)
    if not inc:
        raise NotFound(f"Incident {incident_id} not found.")
    _enforce_site_scope(user, inc.site_id)

    stmt = select(Event).where(Event.incident_id == incident_id)
    if user.camera_deny:
        stmt = stmt.where(Event.channel_id.notin_([uuid.UUID(str(c)) for c in user.camera_deny]))
    rows = (await db.execute(stmt.order_by(Event.occurred_at.asc()).limit(200))).scalars().all()
    return [_to_event_out(e) for e in rows]


@router.post(
    "/incidents/{incident_id}/comments",
    response_model=OkResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Comment on an incident",
)
async def comment_incident(
    incident_id: uuid.UUID,
    payload: IncidentCommentIn,
    db: DbSession,
    org_id: OrgId,
    user: CurrentUserDep,
) -> OkResponse:
    inc = await db.get(Incident, incident_id)
    if not inc or inc.org_id != org_id:
        raise NotFound(f"Incident {incident_id} not found.")
    db.add(
        IncidentComment(
            org_id=org_id,
            incident_id=incident_id,
            author_id=user.id,
            body=payload.body,
            attachments=payload.attachments,
        )
    )
    return OkResponse(message="Comment added.")


# ----------------------------------------------------------------- search
@router.post(
    "/search/natural",
    response_model=SearchResponse,
    dependencies=[
        Depends(RequirePermission(Permission.AI_SEARCH)),
        Depends(RateLimit(settings.RATE_LIMIT_SEARCH_PER_MIN)),
    ],
    summary="Natural-language footage search",
)
async def natural_search(
    payload: NaturalSearchRequest, db: DbSession, org_id: OrgId, user: CurrentUserDep
) -> SearchResponse:
    """Searches a structured track index plus vector similarity — never raw
    video. Accepts English, Tamil, Hindi, Telugu, Kannada, Malayalam, Marathi
    and Bengali, and plans the query in the original language.

    Where an attribute could not be evaluated (a camera in infrared, say), the
    response says so in `caveats` rather than silently omitting results.
    """
    allowed: list[uuid.UUID] | None = None
    if user.camera_deny or user.site_scope is not None:
        stmt = select(Channel.id).where(
            and_(Channel.org_id == org_id, Channel.deleted_at.is_(None))
        )
        if user.site_scope is not None:
            stmt = stmt.where(Channel.site_id.in_([uuid.UUID(str(s)) for s in user.site_scope]))
        if user.camera_deny:
            stmt = stmt.where(Channel.id.notin_([uuid.UUID(str(c)) for c in user.camera_deny]))
        allowed = list((await db.execute(stmt)).scalars().all())

    result = await SearchService(db).natural_search(
        org_id,
        user.id,
        payload.query,
        language=payload.language,
        site_ids=payload.scope.site_ids if payload.scope else None,
        channel_ids=payload.scope.channel_ids if payload.scope else None,
        allowed_channel_ids=allowed,
        limit=payload.limit,
    )
    await AuditService(db).record(
        AuditAction.SEARCH_EXECUTED,
        org_id=org_id,
        actor_id=user.id,
        meta={
            "query": payload.query[:200],
            "results": result["total"],
            "took_ms": result["took_ms"],
        },
    )
    return SearchResponse(**result)


# ---------------------------------------------------------------- copilot
@router.post(
    "/copilot/messages",
    response_model=CopilotResponse,
    dependencies=[
        Depends(RequirePermission(Permission.AI_COPILOT)),
        Depends(RateLimit(60)),
    ],
    summary="Ask the AI Copilot",
)
async def copilot_message(
    payload: CopilotRequest, db: DbSession, org_id: OrgId, user: CurrentUserDep
) -> CopilotResponse:
    """Retrieval-grounded operational assistant. Read and diagnostic tools run
    freely; mutating actions are returned as confirmation requests and are
    audited when approved."""
    sites = [uuid.UUID(str(s)) for s in user.site_scope] if user.site_scope is not None else None
    result = await CopilotService(db).ask(
        org_id,
        user.id,
        payload.message,
        language=payload.language or user.preferred_language,
        allowed_site_ids=sites,
        conversation_id=payload.conversation_id,
    )
    await AuditService(db).record(
        AuditAction.COPILOT_QUERY,
        org_id=org_id,
        actor_id=user.id,
        meta={"message": payload.message[:200], "tools": result["tools_called"]},
    )
    return CopilotResponse(**result)


@router.post(
    "/copilot/stream",
    dependencies=[Depends(RequirePermission(Permission.AI_COPILOT))],
    summary="Ask the AI Copilot (Server-Sent Events)",
)
async def copilot_stream(
    payload: CopilotRequest, db: DbSession, org_id: OrgId, user: CurrentUserDep
) -> StreamingResponse:
    sites = [uuid.UUID(str(s)) for s in user.site_scope] if user.site_scope is not None else None
    gen = CopilotService(db).stream(
        org_id,
        user.id,
        payload.message,
        language=payload.language or user.preferred_language,
        allowed_site_ids=sites,
    )
    return StreamingResponse(
        gen,
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.get(
    "/copilot/brief",
    response_model=DailyBrief,
    summary="Daily brief for the home screen",
)
async def daily_brief(db: DbSession, org_id: OrgId, user: CurrentUserDep) -> DailyBrief:
    """One sentence describing the estate's condition.

    'Nothing unusual happened' is as valuable as an alert — most security
    products only speak when something is wrong, which makes silence
    ambiguous. We close that loop explicitly, every day.
    """
    sites = [uuid.UUID(str(s)) for s in user.site_scope] if user.site_scope is not None else None
    return DailyBrief(**await CopilotService(db).daily_brief(org_id, sites))
