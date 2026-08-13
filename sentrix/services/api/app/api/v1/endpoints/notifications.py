"""Notification inbox.

Access rule, applied on every route: a notification belongs to exactly one
user within one organisation, and only that user may read it. Org-scoped rows
with ``user_id IS NULL`` (webhook fan-outs) are system integrations and are
never shown in a personal inbox.
"""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from sqlalchemy import and_, func, select

from app.api.deps import CurrentUserDep, DbSession, OrgId, PaginationDep, RequirePermission
from app.core.exceptions import NotFound
from app.core.logging import get_logger
from app.core.permissions import Permission
from app.models.partner import Notification
from app.schemas.common import Page
from app.schemas.notification import (
    MarkAllReadResponse,
    NotificationCounts,
    NotificationOut,
)
from app.services.audit import AuditAction, AuditService
from app.services.notifications import NotificationService

log = get_logger(__name__)
router = APIRouter()


@router.get(
    "/notifications",
    response_model=Page[NotificationOut],
    dependencies=[Depends(RequirePermission(Permission.INCIDENT_READ))],
    summary="List my notifications",
)
async def list_notifications(
    db: DbSession,
    org_id: OrgId,
    user: CurrentUserDep,
    page: PaginationDep,
    unread_only: Annotated[bool, Query()] = False,
    severity: Annotated[str | None, Query()] = None,
    channel: Annotated[str | None, Query()] = None,
    incident_id: Annotated[uuid.UUID | None, Query()] = None,
) -> Page[NotificationOut]:
    stmt = select(Notification).where(
        and_(Notification.org_id == org_id, Notification.user_id == user.id)
    )
    if unread_only:
        stmt = stmt.where(Notification.read_at.is_(None))
    if severity:
        stmt = stmt.where(Notification.severity == severity)
    if channel:
        stmt = stmt.where(Notification.channel == channel)
    if incident_id:
        stmt = stmt.where(Notification.incident_id == incident_id)

    rows = list(
        (await db.execute(stmt.order_by(Notification.created_at.desc()).limit(page.limit + 1)))
        .scalars()
        .all()
    )
    has_more = len(rows) > page.limit
    return Page[NotificationOut](
        data=[NotificationOut.model_validate(n) for n in rows[: page.limit]],
        has_more=has_more,
    )


@router.get(
    "/notifications/counts",
    response_model=NotificationCounts,
    dependencies=[Depends(RequirePermission(Permission.INCIDENT_READ))],
    summary="Unread badge counts",
)
async def notification_counts(
    db: DbSession, org_id: OrgId, user: CurrentUserDep
) -> NotificationCounts:
    total = int(
        (
            await db.execute(
                select(func.count(Notification.id)).where(
                    and_(Notification.org_id == org_id, Notification.user_id == user.id)
                )
            )
        ).scalar_one()
        or 0
    )
    unread = await NotificationService(db).unread_count(user.id, org_id)
    return NotificationCounts(unread=unread, total=total)


@router.get(
    "/notifications/{notification_id}",
    response_model=NotificationOut,
    dependencies=[Depends(RequirePermission(Permission.INCIDENT_READ))],
    summary="Get one notification",
)
async def get_notification(
    notification_id: uuid.UUID,
    db: DbSession,
    org_id: OrgId,
    user: CurrentUserDep,
) -> NotificationOut:
    row = await db.get(Notification, notification_id)
    # Same 404 for "does not exist" and "not yours": a different status code
    # would let a caller enumerate other tenants' notification ids.
    if row is None or row.org_id != org_id or row.user_id != user.id:
        raise NotFound(f"Notification {notification_id} not found.")
    return NotificationOut.model_validate(row)


@router.post(
    "/notifications/{notification_id}/read",
    response_model=NotificationOut,
    dependencies=[Depends(RequirePermission(Permission.INCIDENT_READ))],
    summary="Mark a notification read",
)
async def mark_notification_read(
    notification_id: uuid.UUID,
    db: DbSession,
    org_id: OrgId,
    user: CurrentUserDep,
) -> NotificationOut:
    row = await db.get(Notification, notification_id)
    if row is None or row.org_id != org_id or row.user_id != user.id:
        raise NotFound(f"Notification {notification_id} not found.")

    was_unread = row.read_at is None
    updated = await NotificationService(db).mark_read(notification_id, user.id, org_id)
    if updated is None:  # pragma: no cover - guarded above
        raise NotFound(f"Notification {notification_id} not found.")

    if was_unread:
        await AuditService(db).record(
            AuditAction.NOTIFICATION_READ,
            org_id=org_id,
            actor_id=user.id,
            resource_type="notification",
            resource_id=notification_id,
            meta={
                "channel": updated.channel,
                "incident_id": str(updated.incident_id) if updated.incident_id else None,
            },
        )
        await db.flush()
    return NotificationOut.model_validate(updated)


@router.post(
    "/notifications/read-all",
    response_model=MarkAllReadResponse,
    dependencies=[Depends(RequirePermission(Permission.INCIDENT_READ))],
    summary="Mark every notification read",
)
async def mark_all_notifications_read(
    db: DbSession, org_id: OrgId, user: CurrentUserDep
) -> MarkAllReadResponse:
    marked = await NotificationService(db).mark_all_read(user.id, org_id)
    if marked:
        await AuditService(db).record(
            AuditAction.NOTIFICATION_READ_ALL,
            org_id=org_id,
            actor_id=user.id,
            resource_type="notification",
            meta={"count": marked},
        )
        await db.flush()
    return MarkAllReadResponse(ok=True, marked=marked)
