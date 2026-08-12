"""Notification inbox schemas.

``status``/``attempts``/``failed_reason`` are exposed on purpose. An operator
looking at an alert that never reached their phone deserves to see *why* —
"provider_not_configured" is honest and actionable, a silent absence is not.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from pydantic import Field

from app.schemas.common import SentrixModel


class NotificationOut(SentrixModel):
    id: uuid.UUID
    org_id: uuid.UUID
    user_id: uuid.UUID | None = None
    channel: str
    title: str
    body: str
    language: str = "en"
    severity: str
    deep_link: str | None = None
    thumb_url: str | None = None
    event_id: uuid.UUID | None = None
    incident_id: uuid.UUID | None = None

    status: str
    provider: str | None = None
    attempts: int = 0
    sent_at: datetime | None = None
    delivered_at: datetime | None = None
    read_at: datetime | None = None
    failed_reason: str | None = None
    created_at: datetime


class NotificationCounts(SentrixModel):
    unread: int = 0
    total: int = 0


class MarkAllReadResponse(SentrixModel):
    ok: bool = True
    marked: int = Field(default=0, description="How many notifications were newly marked read.")
