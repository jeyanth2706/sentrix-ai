"""Daily usage metering.

Captures an immutable snapshot of the two billing meters — connected channels
and AI channels — per site, per day. This is the basis for invoicing and for
resolving any billing dispute, so it is written once and never mutated.

Run daily just after midnight IST:  python -m app.workers.metering
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

from sqlalchemy import select

from app.core.database import SessionLocal
from app.core.logging import configure_logging, get_logger
from app.models.tenancy import Organization
from app.services.billing import BillingService

configure_logging()
log = get_logger("worker.metering")


async def main() -> None:
    # Meter the day that just closed, in IST terms.
    target = (datetime.now(UTC) + timedelta(hours=5, minutes=30)).date() - timedelta(days=1)
    captured = 0

    async with SessionLocal() as db:
        orgs = list(
            (await db.execute(select(Organization).where(Organization.deleted_at.is_(None))))
            .scalars()
            .all()
        )
        svc = BillingService(db)

        for org in orgs:
            try:
                snapshots = await svc.capture_usage(org.id, target)
                for site_id in {s.site_id for s in snapshots if s.site_id}:
                    await svc.sync_subscription_quantities(site_id)
                estimate = await svc.estimate_org_monthly(org.id)
                await db.commit()
                captured += len(snapshots)
                log.info(
                    "usage_captured",
                    org=org.slug,
                    sites=len(snapshots),
                    ai_channels=sum(s.channels_ai for s in snapshots),
                    connected=sum(s.channels_connected for s in snapshots),
                    est_monthly_rupees=estimate["total_rupees"],
                )
            except Exception as exc:
                await db.rollback()
                log.exception("metering_failed", org=org.slug, error=str(exc)[:200])

    log.info("metering_complete", date=str(target), snapshots=captured)


if __name__ == "__main__":
    asyncio.run(main())
