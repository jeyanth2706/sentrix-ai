"""Notification delivery worker.

Ingest creates notification rows in a ``queued`` state and returns. This job
does the slow, failure-prone part — talking to FCM, an SMS gateway, a customer
webhook — where a timeout costs a retry rather than a dropped detection.

Follows the existing worker convention exactly (``SessionLocal``, structlog,
``asyncio.run(main())``, ``python -m``). No new queue technology is introduced:
the ``notifications`` table *is* the queue, claimed via the
``ix_notifications_dispatch`` index on ``(status, next_retry_at)``. That is
sufficient at this scale and it keeps delivery state in one transactional place
with the alert it belongs to — a separate broker would let the two disagree
about whether a customer was told about a break-in.

Run every 30 seconds:  python -m app.workers.notifications
Run once (cron/CI):    python -m app.workers.notifications --once
"""

from __future__ import annotations

import asyncio
import sys
from datetime import UTC, datetime
from typing import Any

from app.core.config import settings
from app.core.database import SessionLocal
from app.core.logging import configure_logging, get_logger
from app.services.delivery import DeliveryDispatcher

configure_logging()
log = get_logger("worker.notifications")

BATCH_SIZE = 100
IDLE_SLEEP_SECONDS = 30
# When a batch comes back full there is probably more waiting, so loop again
# quickly instead of sleeping through a backlog.
BUSY_SLEEP_SECONDS = 1


async def drain_once(
    limit: int = BATCH_SIZE, *, session_factory: Any = None
) -> dict[str, int]:
    """Dispatch one batch of pending notifications.

    Each batch commits on its own. A provider that fails hard halfway through
    must not roll back the deliveries that already succeeded — re-sending an
    alert someone already received is exactly the duplicate the dedupe key
    exists to prevent.

    ``session_factory`` is injectable so tests can drive the worker against a
    throwaway database instead of the process-wide engine.
    """
    factory = session_factory or SessionLocal
    async with factory() as db:
        try:
            stats = await DeliveryDispatcher(db).dispatch_pending(limit=limit)
            await db.commit()
            return stats
        except Exception as exc:
            await db.rollback()
            log.exception("notification_batch_failed", error=str(exc)[:200])
            return {"attempted": 0, "sent": 0, "failed": 0, "not_configured": 0}


async def main(*, once: bool = False) -> None:
    started = datetime.now(UTC)
    totals = {"attempted": 0, "sent": 0, "failed": 0, "not_configured": 0}
    log.info(
        "notification_worker_start",
        batch_size=BATCH_SIZE,
        max_attempts=settings.NOTIFICATION_MAX_ATTEMPTS,
        once=once,
    )

    while True:
        stats = await drain_once()
        for k, v in stats.items():
            totals[k] = totals.get(k, 0) + v

        if stats["attempted"]:
            log.info("notification_batch", **stats)

        if once:
            break
        await asyncio.sleep(
            BUSY_SLEEP_SECONDS if stats["attempted"] >= BATCH_SIZE else IDLE_SLEEP_SECONDS
        )

    log.info(
        "notification_worker_complete",
        duration_s=round((datetime.now(UTC) - started).total_seconds(), 2),
        **totals,
    )


if __name__ == "__main__":
    asyncio.run(main(once="--once" in sys.argv))
