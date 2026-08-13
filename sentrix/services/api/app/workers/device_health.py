"""Device liveness reconciliation worker.

Without this, a device's state only changed when something actively touched
it, so a camera whose edge node went quiet stayed ``active`` indefinitely. The
dashboard then shows a green badge next to "last seen 6 days ago", which is
the single fastest way to lose an operator's trust in every other number on
the screen.

The worker itself is deliberately thin: all of the judgement lives in
``app.services.device_health.DeviceHealthService`` so it can be unit tested
without a scheduler, exactly as the metering and prediction workers are
arranged. No new worker framework is introduced — this is the same
plain-``asyncio`` entrypoint driven by the same Kubernetes CronJob mechanism
as its three siblings.

Run every 5 minutes:  python -m app.workers.device_health
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime

from sqlalchemy import select

from app.core.database import SessionLocal
from app.core.logging import configure_logging, get_logger
from app.models.tenancy import Site
from app.services.device_health import DeviceHealthService

configure_logging()
log = get_logger("worker.device_health")


async def main() -> None:
    started = datetime.now(UTC)
    examined = marked = 0

    async with SessionLocal() as db:
        sites = list(
            (await db.execute(select(Site).where(Site.deleted_at.is_(None)))).scalars().all()
        )
        svc = DeviceHealthService(db)

        for site in sites:
            # Per site, so one site's bad data cannot abort the whole sweep.
            try:
                tally = await svc.reconcile_site(site.id)
                await db.commit()
                examined += tally["examined"]
                marked += tally["marked_offline"]
                if tally["marked_offline"]:
                    log.info(
                        "site_devices_reconciled",
                        site=site.name,
                        examined=tally["examined"],
                        marked_offline=tally["marked_offline"],
                    )
            except Exception as exc:
                await db.rollback()
                log.exception("device_health_failed", site=site.name, error=str(exc)[:200])

    log.info(
        "device_health_complete",
        sites=len(sites),
        devices_examined=examined,
        marked_offline=marked,
        elapsed_s=round((datetime.now(UTC) - started).total_seconds(), 1),
    )


if __name__ == "__main__":
    asyncio.run(main())
