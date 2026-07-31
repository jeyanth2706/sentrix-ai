"""Health scoring, fault diagnosis and predictive maintenance.

This is the wedge. Field experience across Indian estates consistently finds
20–35% of cameras dead, misaimed or not recording — and the owner does not
know until a footage request comes back empty. Surfacing that requires no
GPU, produces daily engagement, and earns the right to sell AI later.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import and_, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.logging import get_logger
from app.models.device import (
    Channel,
    Device,
    DeviceTelemetry,
    MaintenancePrediction,
)
from app.models.enums import DeviceState, PredictionType
from app.models.tenancy import Site

log = get_logger(__name__)

WEIGHTS: dict[str, int] = {
    "availability": 30,
    "recording": 25,
    "image_quality": 15,
    "storage": 15,
    "network": 10,
    "security": 5,
}

COMPONENT_LABELS: dict[str, str] = {
    "availability": "Camera availability",
    "recording": "Recording integrity",
    "image_quality": "Image quality",
    "storage": "Storage headroom",
    "network": "Network stability",
    "security": "Security posture",
}


def grade_for(score: int) -> str:
    if score >= 90:
        return "A"
    if score >= 75:
        return "B"
    if score >= 60:
        return "C"
    if score >= 40:
        return "D"
    return "F"


def humanise_duration(delta: timedelta) -> str:
    secs = int(delta.total_seconds())
    if secs < 60:
        return f"{secs}s"
    if secs < 3600:
        return f"{secs // 60}m"
    if secs < 86400:
        return f"{secs // 3600}h {(secs % 3600) // 60}m"
    return f"{secs // 86400}d {(secs % 86400) // 3600}h"


@dataclass(slots=True)
class HealthResult:
    score: int
    grade: str
    components: dict[str, int]
    weakest: str
    details: dict[str, Any]


class HealthService:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    # ------------------------------------------------------------- scoring
    async def compute_site_health(self, site_id: uuid.UUID) -> HealthResult:
        since = datetime.now(UTC) - timedelta(hours=24)

        devices = list(
            (
                await self.db.execute(
                    select(Device).where(
                        and_(Device.site_id == site_id, Device.deleted_at.is_(None))
                    )
                )
            )
            .scalars()
            .all()
        )
        channels = list(
            (
                await self.db.execute(
                    select(Channel).where(
                        and_(Channel.site_id == site_id, Channel.deleted_at.is_(None))
                    )
                )
            )
            .scalars()
            .all()
        )

        if not devices:
            return HealthResult(
                100,
                "A",
                dict.fromkeys(WEIGHTS, 100),
                "availability",
                {"note": "No devices onboarded yet."},
            )

        # ---- availability
        active = sum(1 for d in devices if d.state == DeviceState.ACTIVE)
        degraded = sum(1 for d in devices if d.state == DeviceState.DEGRADED)
        offline = sum(1 for d in devices if d.state == DeviceState.OFFLINE)
        availability = int(((active + degraded * 0.5) / len(devices)) * 100)

        # ---- telemetry aggregates
        tel = (
            await self.db.execute(
                select(
                    func.avg(DeviceTelemetry.packet_loss_pct),
                    func.avg(DeviceTelemetry.blur_score),
                    func.max(DeviceTelemetry.disk_used_pct),
                    func.avg(DeviceTelemetry.rtt_ms),
                    func.count(DeviceTelemetry.id),
                ).where(and_(DeviceTelemetry.site_id == site_id, DeviceTelemetry.ts >= since))
            )
        ).one()
        avg_loss = float(tel[0] or 0)
        avg_blur = float(tel[1]) if tel[1] is not None else None
        max_disk = float(tel[2] or 0)
        avg_rtt = float(tel[3] or 0)
        sample_count = int(tel[4] or 0)

        # ---- recording integrity
        total_rec = int(
            (
                await self.db.execute(
                    select(func.count(DeviceTelemetry.id)).where(
                        and_(
                            DeviceTelemetry.site_id == site_id,
                            DeviceTelemetry.ts >= since,
                            DeviceTelemetry.recording_ok.isnot(None),
                        )
                    )
                )
            ).scalar_one()
            or 0
        )
        ok_rec = int(
            (
                await self.db.execute(
                    select(func.count(DeviceTelemetry.id)).where(
                        and_(
                            DeviceTelemetry.site_id == site_id,
                            DeviceTelemetry.ts >= since,
                            DeviceTelemetry.recording_ok.is_(True),
                        )
                    )
                )
            ).scalar_one()
            or 0
        )
        recording = int((ok_rec / total_rec) * 100) if total_rec else (95 if active else 0)

        # ---- image quality: blur below baseline means defocus or dirty lens
        if avg_blur is None:
            image_quality = 90 if sample_count else 100
        else:
            image_quality = max(0, min(100, int(avg_blur * 100) if avg_blur <= 1 else 100))

        # ---- storage headroom
        storage = max(0, min(100, int(100 - max_disk))) if max_disk else 100
        if max_disk >= 95:
            storage = min(storage, 15)

        # ---- network
        network = max(0, 100 - int(avg_loss * 8) - (10 if avg_rtt > 120 else 0))

        # ---- security posture
        weak = sum(1 for d in devices if d.cred_is_weak)
        security = 100 if not devices else max(0, int(100 - (weak / len(devices)) * 100))

        components = {
            "availability": availability,
            "recording": recording,
            "image_quality": image_quality,
            "storage": storage,
            "network": network,
            "security": security,
        }
        score = int(sum(components[k] * WEIGHTS[k] for k in WEIGHTS) / sum(WEIGHTS.values()))
        weakest = min(components, key=lambda k: components[k])

        return HealthResult(
            score=score,
            grade=grade_for(score),
            components=components,
            weakest=weakest,
            details={
                "devices_total": len(devices),
                "devices_active": active,
                "devices_offline": offline,
                "devices_degraded": degraded,
                "channels_total": len(channels),
                "weak_credentials": weak,
                "avg_packet_loss_pct": round(avg_loss, 2),
                "max_disk_used_pct": round(max_disk, 1),
                "telemetry_samples_24h": sample_count,
            },
        )

    async def refresh_site_health(self, site_id: uuid.UUID) -> HealthResult:
        result = await self.compute_site_health(site_id)
        site = await self.db.get(Site, site_id)
        if site:
            site.health_score = result.score
            site.health_components = result.components
            site.health_updated_at = datetime.now(UTC)
            await self.db.flush()
        return result

    # ----------------------------------------------------------- diagnosis
    async def diagnose_device(self, device_id: uuid.UUID) -> dict[str, Any]:
        """Produce a grounded fault explanation with correlated evidence.

        The correlation step is what makes this useful: three cameras failing
        in the same second is a switch or power event, not three faults.
        """
        device = await self.db.get(Device, device_id)
        if not device:
            raise ValueError("Device not found")

        now = datetime.now(UTC)
        checks: list[dict[str, Any]] = []
        causes: list[dict[str, str]] = []
        actions: list[str] = []
        correlated: list[str] = []

        last_seen = device.last_seen_at
        offline_for = (now - last_seen) if last_seen else None
        is_offline = device.state in (DeviceState.OFFLINE, DeviceState.DEGRADED)

        recent = list(
            (
                await self.db.execute(
                    select(DeviceTelemetry)
                    .where(
                        and_(
                            DeviceTelemetry.device_id == device_id,
                            DeviceTelemetry.ts >= now - timedelta(hours=6),
                        )
                    )
                    .order_by(DeviceTelemetry.ts.desc())
                    .limit(200)
                )
            )
            .scalars()
            .all()
        )

        if recent:
            latest = recent[0]
            checks.append(
                {
                    "name": "Last telemetry",
                    "passed": latest.reachable is True,
                    "detail": (
                        f"Last contact {humanise_duration(now - latest.ts)} ago; "
                        f"reachable={latest.reachable}"
                    ),
                    "latency_ms": latest.rtt_ms,
                }
            )
            if latest.packet_loss_pct and latest.packet_loss_pct > 5:
                checks.append(
                    {
                        "name": "Packet loss",
                        "passed": False,
                        "detail": f"{latest.packet_loss_pct:.1f}% loss on the last sample",
                    }
                )
                causes.append(
                    {
                        "cause": "Network congestion or a failing cable/switch port",
                        "confidence": "medium",
                        "evidence": f"Sustained packet loss of {latest.packet_loss_pct:.1f}%",
                    }
                )
            if latest.disk_used_pct and latest.disk_used_pct > 92:
                checks.append(
                    {
                        "name": "Storage",
                        "passed": False,
                        "detail": f"Disk {latest.disk_used_pct:.0f}% full",
                    }
                )
                actions.append("Expand storage or reduce the retention window.")
        else:
            checks.append(
                {
                    "name": "Telemetry",
                    "passed": False,
                    "detail": "No telemetry received in the last 6 hours",
                }
            )

        if is_offline and last_seen:
            # Correlate with siblings on the same site failing within ±120s.
            window_lo, window_hi = (
                last_seen - timedelta(seconds=120),
                last_seen + timedelta(seconds=120),
            )
            siblings = list(
                (
                    await self.db.execute(
                        select(Device).where(
                            and_(
                                Device.site_id == device.site_id,
                                Device.id != device.id,
                                Device.deleted_at.is_(None),
                                Device.state.in_([DeviceState.OFFLINE, DeviceState.DEGRADED]),
                                Device.last_seen_at.between(window_lo, window_hi),
                            )
                        )
                    )
                )
                .scalars()
                .all()
            )
            correlated = [s.display_name for s in siblings]

            if len(siblings) >= 2:
                causes.insert(
                    0,
                    {
                        "cause": "PoE switch or its power source",
                        "confidence": "high",
                        "evidence": (
                            f"{len(siblings) + 1} devices stopped responding within the same "
                            "two-minute window. Simultaneous failure of several cameras is a "
                            "switch or power event, not several independent faults."
                        ),
                    },
                )
                actions = [
                    "Check the PoE switch serving these cameras — power LED and port LEDs.",
                    "If the switch is dark, check its adapter and the MCB feeding that rack.",
                    "If ports are dark but the switch is lit, power-cycle it (≈30s outage).",
                    "If ports return but cameras do not, verify the PoE power budget.",
                ]
            elif len(siblings) == 1:
                causes.insert(
                    0,
                    {
                        "cause": "Shared switch port group or cable run",
                        "confidence": "medium",
                        "evidence": f"'{siblings[0].display_name}' failed at the same time.",
                    },
                )
                actions = [
                    "Trace the shared cable run or switch port group.",
                    "Test each camera on a known-good port.",
                ]
            else:
                causes.extend(
                    [
                        {
                            "cause": "Power loss to the camera",
                            "confidence": "medium",
                            "evidence": "Single-device failure with no correlated outage.",
                        },
                        {
                            "cause": "Cable or connector fault",
                            "confidence": "medium",
                            "evidence": "No response on any probed port.",
                        },
                        {
                            "cause": "IP address conflict or DHCP lease change",
                            "confidence": "low",
                            "evidence": "Device was reachable previously at this address.",
                        },
                    ]
                )
                actions = [
                    f"Ping {device.ip_address} from a device on the same VLAN.",
                    "Check the PoE injector or power adapter for this camera.",
                    "Verify the cable at both ends; re-seat the RJ45.",
                    "Confirm no other device has taken the same IP address.",
                ]

        if device.cred_is_weak:
            checks.append(
                {
                    "name": "Credential strength",
                    "passed": False,
                    "detail": "Device is using default or weak credentials",
                }
            )
            actions.append("Rotate the device password — default credentials are a live risk.")

        symptom = (
            f"{device.display_name} has not responded since "
            f"{last_seen.strftime('%H:%M IST on %d %b') if last_seen else 'an unknown time'}"
            if is_offline
            else f"{device.display_name} is responding normally"
        )

        return {
            "device_id": str(device.id),
            "device_name": device.display_name,
            "symptom": symptom,
            "since": last_seen,
            "duration_human": humanise_duration(offline_for) if offline_for else None,
            "checks": checks,
            "probable_causes": causes,
            "recommended_actions": actions,
            "correlated_devices": correlated,
        }

    # ------------------------------------------------- predictive maintenance
    async def predict_failures(self, site_id: uuid.UUID) -> list[MaintenancePrediction]:
        """Generate predictions with evidence and a recommended action.

        Every prediction states what it saw, how confident it is, when it
        expects failure, and what to do — never a bare warning.
        """
        now = datetime.now(UTC)
        since = now - timedelta(days=14)
        out: list[MaintenancePrediction] = []

        devices = list(
            (
                await self.db.execute(
                    select(Device).where(
                        and_(Device.site_id == site_id, Device.deleted_at.is_(None))
                    )
                )
            )
            .scalars()
            .all()
        )

        for dev in devices:
            rows = list(
                (
                    await self.db.execute(
                        select(DeviceTelemetry)
                        .where(
                            and_(
                                DeviceTelemetry.device_id == dev.id,
                                DeviceTelemetry.ts >= since,
                            )
                        )
                        .order_by(DeviceTelemetry.ts)
                    )
                )
                .scalars()
                .all()
            )
            if len(rows) < 8:
                continue

            # --- storage exhaustion (linear fit on disk usage)
            disk = [(r.ts, r.disk_used_pct) for r in rows if r.disk_used_pct is not None]
            if len(disk) >= 8:
                t0 = disk[0][0]
                xs = [(t - t0).total_seconds() / 86400 for t, _ in disk]
                ys = [v for _, v in disk]
                slope = _slope(xs, ys)
                current = ys[-1]
                if slope > 0.05 and current > 60:
                    days = (100 - current) / slope
                    if days < 30:
                        out.append(
                            MaintenancePrediction(
                                org_id=dev.org_id,
                                site_id=site_id,
                                device_id=dev.id,
                                prediction_type=PredictionType.STORAGE_FULL,
                                predicted_at=now,
                                eta_days=round(days, 1),
                                confidence=min(0.93, 0.6 + len(disk) / 200),
                                evidence={
                                    "current_used_pct": round(current, 1),
                                    "growth_pct_per_day": round(slope, 2),
                                    "samples": len(disk),
                                },
                                recommended_action=(
                                    f"Storage reaches capacity in about {days:.0f} days at the "
                                    f"current write rate ({slope:.2f}%/day). Add a drive or "
                                    "shorten the retention window before recordings start "
                                    "overwriting."
                                ),
                                est_cost_paise=680000,
                            )
                        )

            # --- HDD failure from SMART attributes
            smart_rows = [r for r in rows if r.disk_smart]
            if smart_rows:
                latest = smart_rows[-1].disk_smart or {}
                realloc = int(latest.get("reallocated_sectors", 0) or 0)
                pending = int(latest.get("pending_sectors", 0) or 0)
                crc = int(latest.get("crc_errors", 0) or 0)
                if realloc > 40 or pending > 8:
                    severity = min(0.95, 0.55 + realloc / 400 + pending / 40)
                    eta = max(2.0, 21 - realloc / 12 - pending * 1.2)
                    out.append(
                        MaintenancePrediction(
                            org_id=dev.org_id,
                            site_id=site_id,
                            device_id=dev.id,
                            prediction_type=PredictionType.HDD_FAILURE,
                            predicted_at=now,
                            eta_days=round(eta, 1),
                            confidence=round(severity, 2),
                            evidence={
                                "reallocated_sectors": realloc,
                                "pending_sectors": pending,
                                "crc_errors": crc,
                            },
                            recommended_action=(
                                f"The recording drive shows {realloc} reallocated and {pending} "
                                f"pending sectors — a reliable precursor to failure. Replace it "
                                f"within {eta:.0f} days and copy any footage you need to keep first."
                            ),
                            est_cost_paise=680000,
                        )
                    )

            # --- night-vision (IR) degradation
            night = [r for r in rows if r.ir_active and r.brightness is not None]
            if len(night) >= 10:
                first_half = night[: len(night) // 2]
                second_half = night[len(night) // 2 :]
                b1 = sum(r.brightness for r in first_half) / len(first_half)
                b2 = sum(r.brightness for r in second_half) / len(second_half)
                if b1 > 0 and (b1 - b2) / b1 > 0.28:
                    out.append(
                        MaintenancePrediction(
                            org_id=dev.org_id,
                            site_id=site_id,
                            device_id=dev.id,
                            prediction_type=PredictionType.IR_DEGRADATION,
                            predicted_at=now,
                            eta_days=25.0,
                            confidence=0.74,
                            evidence={
                                "baseline_brightness": round(b1, 3),
                                "current_brightness": round(b2, 3),
                                "drop_pct": round((b1 - b2) / b1 * 100, 1),
                            },
                            recommended_action=(
                                f"Night-time image brightness has fallen "
                                f"{(b1 - b2) / b1 * 100:.0f}% against this camera's own baseline. "
                                "The infrared LEDs are failing — expect unusable night footage "
                                "within a month. Schedule a camera replacement."
                            ),
                            est_cost_paise=250000,
                        )
                    )

            # --- lens obstruction / defocus
            blurs = [r.blur_score for r in rows if r.blur_score is not None]
            if len(blurs) >= 10:
                base = sum(blurs[: len(blurs) // 2]) / max(1, len(blurs) // 2)
                cur = sum(blurs[-5:]) / 5
                if base > 0 and (base - cur) / base > 0.35:
                    out.append(
                        MaintenancePrediction(
                            org_id=dev.org_id,
                            site_id=site_id,
                            device_id=dev.id,
                            prediction_type=PredictionType.IMAGE_DEGRADATION,
                            predicted_at=now,
                            eta_days=0.0,
                            confidence=0.81,
                            evidence={
                                "baseline_sharpness": round(base, 3),
                                "current_sharpness": round(cur, 3),
                            },
                            recommended_action=(
                                "Image sharpness has dropped sharply against this camera's own "
                                "baseline. Usually a dirty lens, a spider web, or a knocked "
                                "focus ring. Clean the dome and re-check focus — a five-minute fix."
                            ),
                            est_cost_paise=0,
                        )
                    )

            # --- thermal stress (an India-specific failure mode)
            temps = [r.temperature_c for r in rows if r.temperature_c is not None]
            if temps and max(temps) > 68:
                out.append(
                    MaintenancePrediction(
                        org_id=dev.org_id,
                        site_id=site_id,
                        device_id=dev.id,
                        prediction_type=PredictionType.OVERHEAT,
                        predicted_at=now,
                        eta_days=14.0,
                        confidence=0.70,
                        evidence={
                            "max_temp_c": round(max(temps), 1),
                            "avg_temp_c": round(sum(temps) / len(temps), 1),
                        },
                        recommended_action=(
                            f"Peak temperature reached {max(temps):.0f}°C. Sustained heat shortens "
                            "sensor life and causes afternoon frame drops. Add shade, improve "
                            "airflow, or relocate the enclosure away from direct sun."
                        ),
                        est_cost_paise=150000,
                    )
                )

        for p in out:
            self.db.add(p)
        if out:
            await self.db.flush()
            log.info("predictions_generated", site_id=str(site_id), count=len(out))
        return out


def _slope(xs: list[float], ys: list[float]) -> float:
    """Ordinary least-squares slope."""
    n = len(xs)
    if n < 2:
        return 0.0
    mx, my = sum(xs) / n, sum(ys) / n
    num = sum((x - mx) * (y - my) for x, y in zip(xs, ys, strict=True))
    den = sum((x - mx) ** 2 for x in xs)
    return num / den if den else 0.0
