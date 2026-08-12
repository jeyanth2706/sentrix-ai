"""Notification delivery: provider abstraction and dispatcher.

Two rules drive the design.

**No hard-coded provider.** Indian deployments switch between MSG91, Gupshup
and Twilio for SMS depending on DLT registration and price, and WhatsApp is
either Gupshup or Meta direct. A provider is therefore resolved at runtime from
settings, exactly like ``app.services.payments`` does for payment gateways.

**Never fake success.** If FCM has no credentials, the honest outcome is
``provider_not_configured`` — recorded, visible in the API, counted in metrics.
A demo that shows a green tick for a push notification nobody received is the
single most dangerous thing a security product can do, because the customer
discovers it during an actual incident.

``in_app`` is the one channel that is genuinely complete without an external
provider: the row in the database *is* the delivery, and the app reads it.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import random
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from sqlalchemy import and_, or_, select

from app.core.config import settings
from app.core.logging import get_logger
from app.core.metrics import (
    NOTIFICATION_DELIVERY_LATENCY,
    NOTIFICATIONS_FAILED,
    NOTIFICATIONS_SENT,
)
from app.models.enums import NotificationChannel
from app.models.partner import Notification, Webhook, WebhookDelivery

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

log = get_logger(__name__)

# Terminal and transient delivery states.
STATUS_QUEUED = "queued"
STATUS_SENT = "sent"
STATUS_DELIVERED = "delivered"
STATUS_FAILED = "failed"
STATUS_NOT_CONFIGURED = "provider_not_configured"

TERMINAL_STATUSES = frozenset({STATUS_DELIVERED, STATUS_SENT, STATUS_NOT_CONFIGURED})


@dataclass(slots=True)
class DeliveryResult:
    """What a provider actually managed to do."""

    status: str
    provider: str
    reference: str | None = None
    error: str | None = None
    # Transient failures are worth retrying; a malformed phone number is not.
    retryable: bool = False

    @property
    def ok(self) -> bool:
        return self.status in (STATUS_SENT, STATUS_DELIVERED)


class DeliveryProvider:
    """Interface every transport implements."""

    name: str = "base"
    channel: str = "unknown"

    def configured(self) -> bool:
        raise NotImplementedError

    async def send(self, notification: Notification) -> DeliveryResult:
        raise NotImplementedError

    def _unconfigured(self, missing: str) -> DeliveryResult:
        return DeliveryResult(
            status=STATUS_NOT_CONFIGURED,
            provider=self.name,
            error=(
                f"{self.channel} delivery is not configured in this environment "
                f"({missing} is unset). The notification was stored and is visible "
                f"in the app, but nothing was sent to an external provider."
            ),
            retryable=False,
        )


class InAppProvider(DeliveryProvider):
    """The database row is the delivery. Nothing external to call."""

    name = "in_app"
    channel = NotificationChannel.IN_APP

    def configured(self) -> bool:
        return True

    async def send(self, notification: Notification) -> DeliveryResult:
        return DeliveryResult(
            status=STATUS_DELIVERED,
            provider=self.name,
            reference=str(notification.id),
        )


class PushProvider(DeliveryProvider):
    """FCM. Requires a service-account JSON blob."""

    name = "fcm"
    channel = NotificationChannel.PUSH

    def configured(self) -> bool:
        return bool(settings.FCM_CREDENTIALS_JSON.strip())

    async def send(self, notification: Notification) -> DeliveryResult:
        if not self.configured():
            return self._unconfigured("FCM_CREDENTIALS_JSON")
        # A real FCM client belongs behind this branch. Until credentials and
        # device-token registration exist we refuse to claim a send.
        return DeliveryResult(
            status=STATUS_FAILED,
            provider=self.name,
            error="FCM credentials present but no device-token registry is implemented yet.",
            retryable=False,
        )


class SmsProvider(DeliveryProvider):
    """MSG91 / Gupshup / Twilio, chosen by SMS_PROVIDER."""

    channel = NotificationChannel.SMS

    def __init__(self) -> None:
        self.name = settings.SMS_PROVIDER

    def configured(self) -> bool:
        if settings.SMS_PROVIDER == "mock":
            return False
        if not settings.SMS_API_KEY.strip():
            return False
        # India-specific: transactional SMS without a DLT entity id is rejected
        # by the operator, so an unset entity id is a configuration failure and
        # not something to discover at 2 a.m.
        return bool(settings.SMS_DLT_ENTITY_ID.strip())

    async def send(self, notification: Notification) -> DeliveryResult:
        if settings.SMS_PROVIDER == "mock":
            return self._unconfigured("SMS_PROVIDER is 'mock'")
        if not settings.SMS_API_KEY.strip():
            return self._unconfigured("SMS_API_KEY")
        if not settings.SMS_DLT_ENTITY_ID.strip():
            return self._unconfigured("SMS_DLT_ENTITY_ID (required for Indian DLT)")
        return DeliveryResult(
            status=STATUS_FAILED,
            provider=self.name,
            error=f"No SMS client implemented for provider '{self.name}'.",
            retryable=False,
        )


class WhatsAppProvider(DeliveryProvider):
    channel = NotificationChannel.WHATSAPP

    def __init__(self) -> None:
        self.name = settings.WHATSAPP_PROVIDER

    def configured(self) -> bool:
        return settings.WHATSAPP_PROVIDER != "mock" and bool(settings.WHATSAPP_API_KEY.strip())

    async def send(self, notification: Notification) -> DeliveryResult:
        if not self.configured():
            return self._unconfigured("WHATSAPP_API_KEY / WHATSAPP_PROVIDER")
        return DeliveryResult(
            status=STATUS_FAILED,
            provider=self.name,
            error=f"No WhatsApp client implemented for provider '{self.name}'.",
            retryable=False,
        )


class EmailProvider(DeliveryProvider):
    name = "smtp"
    channel = NotificationChannel.EMAIL

    def configured(self) -> bool:
        # localhost:1025 is the MailHog default in docker-compose — useful for
        # development, but not something to report as production delivery.
        return bool(settings.SMTP_HOST.strip()) and settings.SMTP_HOST != "localhost"

    async def send(self, notification: Notification) -> DeliveryResult:
        if not self.configured():
            return self._unconfigured("SMTP_HOST (currently the local dev catcher)")
        return DeliveryResult(
            status=STATUS_FAILED,
            provider=self.name,
            error="SMTP host configured but no mail client is implemented yet.",
            retryable=False,
        )


class WebhookProvider(DeliveryProvider):
    """Fan-out to the org's registered webhooks.

    Unlike the other transports this one is fully implemented, because the
    dependency is just HTTP and the signing scheme already exists in the
    ``Webhook``/``WebhookDelivery`` models.
    """

    name = "webhook"
    channel = NotificationChannel.WEBHOOK

    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    def configured(self) -> bool:
        return True

    async def send(self, notification: Notification) -> DeliveryResult:
        hooks = list(
            (
                await self.db.execute(
                    select(Webhook).where(
                        and_(
                            Webhook.org_id == notification.org_id,
                            Webhook.active.is_(True),
                            Webhook.disabled_at.is_(None),
                        )
                    )
                )
            )
            .scalars()
            .all()
        )
        event_name = "incident.created" if notification.incident_id else "event.created"
        targets = [h for h in hooks if not h.events or event_name in h.events]
        if not targets:
            return DeliveryResult(
                status=STATUS_NOT_CONFIGURED,
                provider=self.name,
                error="No active webhook is subscribed to this event type.",
            )

        payload = {
            "type": event_name,
            "notification_id": str(notification.id),
            "org_id": str(notification.org_id),
            "incident_id": str(notification.incident_id) if notification.incident_id else None,
            "event_id": str(notification.event_id) if notification.event_id else None,
            "severity": notification.severity,
            "title": notification.title,
            "body": notification.body,
            "deep_link": notification.deep_link,
            "created_at": _iso(notification.created_at),
        }
        body = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode()

        delivered = 0
        errors: list[str] = []
        for hook in targets:
            result = await self._deliver_one(hook, body, event_name)
            if result:
                delivered += 1
            else:
                errors.append(hook.url)

        if delivered:
            return DeliveryResult(
                status=STATUS_DELIVERED,
                provider=self.name,
                reference=f"{delivered}/{len(targets)} endpoints",
                error="; ".join(errors)[:500] or None,
            )
        return DeliveryResult(
            status=STATUS_FAILED,
            provider=self.name,
            error=f"All {len(targets)} webhook endpoints failed.",
            retryable=True,
        )

    async def _deliver_one(self, hook: Webhook, body: bytes, event_name: str) -> bool:
        # Alerts carry personal data (a camera name, a face thumbnail link).
        # Shipping that over plaintext HTTP would be a DPDP problem, so it is
        # refused rather than downgraded.
        if settings.WEBHOOK_REQUIRE_HTTPS and not hook.url.lower().startswith("https://"):
            self.db.add(
                WebhookDelivery(
                    org_id=hook.org_id,
                    webhook_id=hook.id,
                    event_type=event_name,
                    payload={"refused": "insecure_transport"},
                    attempt=1,
                    succeeded=False,
                    error="Refused: webhook URL must use HTTPS.",
                )
            )
            hook.consecutive_failures += 1
            return False

        timestamp = str(int(datetime.now(UTC).timestamp()))
        signature = hmac.new(
            hook.secret.encode(), timestamp.encode() + b"." + body, hashlib.sha256
        ).hexdigest()

        started = datetime.now(UTC)
        attempt = hook.consecutive_failures + 1
        try:
            import httpx

            async with httpx.AsyncClient(
                timeout=settings.NOTIFICATION_DELIVERY_TIMEOUT_SECONDS
            ) as client:
                response = await client.post(
                    hook.url,
                    content=body,
                    headers={
                        "Content-Type": "application/json",
                        "X-Sentrix-Event": event_name,
                        "X-Sentrix-Timestamp": timestamp,
                        "X-Sentrix-Signature": f"sha256={signature}",
                    },
                )
            elapsed = int((datetime.now(UTC) - started).total_seconds() * 1000)
            ok = 200 <= response.status_code < 300
            self.db.add(
                WebhookDelivery(
                    org_id=hook.org_id,
                    webhook_id=hook.id,
                    event_type=event_name,
                    payload=json.loads(body),
                    attempt=attempt,
                    status_code=response.status_code,
                    response_ms=elapsed,
                    succeeded=ok,
                    error=None if ok else f"HTTP {response.status_code}",
                    next_retry_at=None if ok else _backoff_at(attempt),
                )
            )
            if ok:
                hook.consecutive_failures = 0
                hook.last_success_at = datetime.now(UTC)
            else:
                hook.consecutive_failures += 1
                hook.last_failure_at = datetime.now(UTC)
            return ok
        except Exception as exc:  # noqa: BLE001 - a bad endpoint must not break ingest
            elapsed = int((datetime.now(UTC) - started).total_seconds() * 1000)
            self.db.add(
                WebhookDelivery(
                    org_id=hook.org_id,
                    webhook_id=hook.id,
                    event_type=event_name,
                    payload=json.loads(body),
                    attempt=attempt,
                    response_ms=elapsed,
                    succeeded=False,
                    error=str(exc)[:500],
                    next_retry_at=_backoff_at(attempt),
                )
            )
            hook.consecutive_failures += 1
            return False


def get_provider(channel: str, db: AsyncSession) -> DeliveryProvider:
    """Resolve the transport for a channel. Never hard-code a vendor."""
    match channel:
        case NotificationChannel.IN_APP:
            return InAppProvider()
        case NotificationChannel.PUSH:
            return PushProvider()
        case NotificationChannel.SMS:
            return SmsProvider()
        case NotificationChannel.WHATSAPP:
            return WhatsAppProvider()
        case NotificationChannel.EMAIL:
            return EmailProvider()
        case NotificationChannel.WEBHOOK:
            return WebhookProvider(db)
        case _:
            return _UnsupportedProvider(channel)


class _UnsupportedProvider(DeliveryProvider):
    def __init__(self, channel: str) -> None:
        self.channel = channel
        self.name = "none"

    def configured(self) -> bool:
        return False

    async def send(self, notification: Notification) -> DeliveryResult:
        return self._unconfigured(f"no provider is registered for '{self.channel}'")


class DeliveryDispatcher:
    """Attempts delivery and records the honest outcome with backoff."""

    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def dispatch(self, notification: Notification) -> DeliveryResult:
        """Deliver one notification exactly once per successful attempt."""
        if notification.status in TERMINAL_STATUSES:
            # Idempotent: already handled, do not send twice.
            return DeliveryResult(
                status=notification.status,
                provider=notification.provider or "none",
                reference=notification.provider_ref,
            )

        provider = get_provider(notification.channel, self.db)
        notification.attempts += 1
        notification.last_attempt_at = datetime.now(UTC)
        notification.provider = provider.name

        started = datetime.now(UTC)
        try:
            result = await asyncio.wait_for(
                provider.send(notification),
                timeout=settings.NOTIFICATION_DELIVERY_TIMEOUT_SECONDS + 5,
            )
        except TimeoutError:
            result = DeliveryResult(
                status=STATUS_FAILED,
                provider=provider.name,
                error="Provider timed out.",
                retryable=True,
            )
        except Exception as exc:  # noqa: BLE001
            result = DeliveryResult(
                status=STATUS_FAILED,
                provider=provider.name,
                error=str(exc)[:500],
                retryable=True,
            )
        elapsed = (datetime.now(UTC) - started).total_seconds()

        self._apply(notification, result)
        NOTIFICATION_DELIVERY_LATENCY.labels(notification.channel, result.status).observe(elapsed)
        if result.ok:
            NOTIFICATIONS_SENT.labels(notification.channel, result.provider).inc()
        else:
            NOTIFICATIONS_FAILED.labels(notification.channel, result.status).inc()
        await self.db.flush()
        return result

    def _apply(self, notification: Notification, result: DeliveryResult) -> None:
        now = datetime.now(UTC)
        notification.status = result.status
        notification.provider_ref = result.reference
        notification.failed_reason = result.error

        if result.status in (STATUS_SENT, STATUS_DELIVERED):
            notification.sent_at = notification.sent_at or now
            if result.status == STATUS_DELIVERED:
                notification.delivered_at = now
            notification.next_retry_at = None
            return

        if result.status == STATUS_NOT_CONFIGURED:
            # Deterministic dev state. Not a success, not worth retrying —
            # the configuration will not change between attempts.
            notification.next_retry_at = None
            return

        if result.retryable and notification.attempts < settings.NOTIFICATION_MAX_ATTEMPTS:
            notification.next_retry_at = _backoff_at(notification.attempts)
            notification.status = STATUS_QUEUED
            notification.failed_reason = result.error
        else:
            notification.status = STATUS_FAILED
            notification.next_retry_at = None

    async def dispatch_pending(self, limit: int = 100) -> dict[str, int]:
        """Drain the queue. Used by the worker and by ingest's background task."""
        now = datetime.now(UTC)
        rows = list(
            (
                await self.db.execute(
                    select(Notification)
                    .where(
                        and_(
                            Notification.status == STATUS_QUEUED,
                            Notification.attempts < settings.NOTIFICATION_MAX_ATTEMPTS,
                            or_(
                                Notification.next_retry_at.is_(None),
                                Notification.next_retry_at <= now,
                            ),
                        )
                    )
                    .order_by(Notification.created_at)
                    .limit(limit)
                )
            )
            .scalars()
            .all()
        )
        counts = {"attempted": 0, "sent": 0, "failed": 0, "not_configured": 0}
        for row in rows:
            result = await self.dispatch(row)
            counts["attempted"] += 1
            if result.ok:
                counts["sent"] += 1
            elif result.status == STATUS_NOT_CONFIGURED:
                counts["not_configured"] += 1
            else:
                counts["failed"] += 1
        return counts


def _backoff_at(attempt: int) -> datetime:
    """Exponential backoff with full jitter.

    Jitter matters here: a flaky endpoint that fails 400 notifications at once
    would otherwise get all 400 retries in the same second and stay down.
    """
    base = settings.NOTIFICATION_RETRY_BASE_SECONDS * (2 ** max(attempt - 1, 0))
    capped = min(base, settings.NOTIFICATION_RETRY_MAX_SECONDS)
    jittered = random.uniform(capped / 2, capped)  # noqa: S311 - not cryptographic
    return datetime.now(UTC) + timedelta(seconds=jittered)


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    return (value.replace(tzinfo=UTC) if value.tzinfo is None else value).isoformat()


def build_dedupe_key(
    *,
    user_id: uuid.UUID | None,
    channel: str,
    event_id: uuid.UUID | None,
    incident_id: uuid.UUID | None,
) -> str:
    """Stable key so a replayed event cannot notify the same person twice."""
    anchor = f"e:{event_id}" if event_id else f"i:{incident_id}"
    return f"{user_id or 'org'}:{channel}:{anchor}"[:160]
