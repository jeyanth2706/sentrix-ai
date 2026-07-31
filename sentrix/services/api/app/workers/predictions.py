"""Predictive maintenance worker.

Runs the health models across every site and turns forecasts into tickets in
the assigned partner's queue — which is what makes the dealer look prescient
rather than reactive, and is the strongest driver of AMC renewal.

Run every 6 hours:  python -m app.workers.predictions
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

from sqlalchemy import and_, func, select

from app.core.database import SessionLocal
from app.core.logging import configure_logging, get_logger
from app.models.device import MaintenancePrediction
from app.models.enums import Severity, TicketSource
from app.models.partner import Ticket
from app.models.tenancy import Organization, Site
from app.services.health import HealthService

configure_logging()
log = get_logger("worker.predictions")


async def main() -> None:
    started = datetime.now(UTC)
    total_predictions = total_tickets = 0

    async with SessionLocal() as db:
        sites = list(
            (await db.execute(select(Site).where(Site.deleted_at.is_(None)))).scalars().all()
        )
        svc = HealthService(db)

        for site in sites:
            try:
                # Refresh health first; predictions read the same telemetry.
                health = await svc.refresh_site_health(site.id)

                # Avoid duplicate predictions for a device already flagged.
                existing = {
                    (p.device_id, p.prediction_type)
                    for p in (
                        await db.execute(
                            select(MaintenancePrediction).where(
                                and_(
                                    MaintenancePrediction.site_id == site.id,
                                    MaintenancePrediction.state == "open",
                                )
                            )
                        )
                    )
                    .scalars()
                    .all()
                }

                predictions = await svc.predict_failures(site.id)
                fresh = [p for p in predictions if (p.device_id, p.prediction_type) not in existing]
                total_predictions += len(fresh)

                org = await db.get(Organization, site.org_id)
                if org and org.partner_id:
                    base = int(
                        (
                            await db.execute(
                                select(func.count(Ticket.id)).where(
                                    Ticket.partner_id == org.partner_id
                                )
                            )
                        ).scalar_one()
                        or 0
                    )
                    for p in fresh:
                        if p.confidence < 0.7:
                            continue
                        base += 1
                        eta = p.eta_days or 14
                        priority = (
                            Severity.HIGH
                            if eta <= 7
                            else Severity.MEDIUM
                            if eta <= 21
                            else Severity.LOW
                        )
                        db.add(
                            Ticket(
                                org_id=p.org_id,
                                partner_id=org.partner_id,
                                site_id=p.site_id,
                                device_id=p.device_id,
                                reference=f"TKT-{started.year}-{base:05d}",
                                title=f"Predicted: {p.prediction_type.replace('_', ' ')}",
                                description=p.recommended_action,
                                priority=priority,
                                source=TicketSource.PREDICTIVE,
                                prediction_id=p.id,
                                # Schedule ahead of the forecast failure.
                                sla_due_at=started + timedelta(days=max(1, int(eta / 2))),
                            )
                        )
                        total_tickets += 1

                await db.commit()
                if fresh:
                    log.info(
                        "predictions_generated",
                        site=site.name,
                        count=len(fresh),
                        health=health.score,
                    )
            except Exception as exc:
                await db.rollback()
                log.exception("prediction_failed", site=site.name, error=str(exc)[:200])

    log.info(
        "predictions_complete",
        sites=len(sites),
        predictions=total_predictions,
        tickets=total_tickets,
        duration_s=round((datetime.now(UTC) - started).total_seconds(), 2),
    )


if __name__ == "__main__":
    asyncio.run(main())
