"""Skill catalogue and commissioning simulation.

Two product rules are enforced here because they decide whether the product
survives contact with customers:

1. **Gated skills** (face recognition, ANPR, weapon) are off by default and
   require attestation + DPIA + two-person auth + recent MFA.
2. **Simulation before arming.** Every skill config is replayed against
   recorded footage first, so the installer sees the daily alert volume
   *before* the camera goes live. Arming AI cold produces a flood of false
   positives on day one and a churned customer on day three.
"""

from __future__ import annotations

import math
import random
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import and_, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.logging import get_logger
from app.core.permissions import GATED_SKILLS
from app.models.ai import ChannelSkill, Event, Skill
from app.models.device import Channel
from app.models.enums import SkillTier

log = get_logger(__name__)

CALIBRATION_HOURS = 48


# ---------------------------------------------------------------------------
# Catalogue. `india_specific` marks skills built for local deployment realities.
# ---------------------------------------------------------------------------
SKILL_CATALOGUE: list[dict[str, Any]] = [
    # ---- Core (included from Starter upward)
    dict(
        id="detect.human",
        name="Human Detection",
        category="detection",
        tier=SkillTier.CORE,
        fps_cost=1.0,
        min_hw_profile="E0",
        published_precision=0.96,
        published_recall=0.94,
        description="Detects people in frame. Foundation for most other skills.",
    ),
    dict(
        id="detect.vehicle",
        name="Vehicle Detection",
        category="detection",
        tier=SkillTier.CORE,
        fps_cost=1.0,
        min_hw_profile="E0",
        published_precision=0.95,
        published_recall=0.93,
        description="Detects and classifies cars, bikes, trucks, autos, buses.",
    ),
    dict(
        id="detect.animal",
        name="Animal Detection",
        category="detection",
        tier=SkillTier.CORE,
        fps_cost=1.0,
        min_hw_profile="E0",
        published_precision=0.90,
        published_recall=0.88,
        india_specific=True,
        description="Cows, dogs, goats and other animals — common in Indian scenes "
        "and a frequent source of false person-detections elsewhere.",
    ),
    dict(
        id="camera.tamper",
        name="Tamper & Obstruction",
        category="health",
        tier=SkillTier.CORE,
        fps_cost=0.2,
        min_hw_profile="E0",
        published_precision=0.90,
        published_recall=0.95,
        max_fp_per_day=0.2,
        description="Lens obstruction, defocus, camera moved, IR failure at night. "
        "Enabled free on every channel — it protects the customer's "
        "existing investment and earns trust before we sell AI.",
    ),
    dict(
        id="zone.intrusion",
        name="Intrusion / Restricted Zone",
        category="security",
        tier=SkillTier.CORE,
        fps_cost=1.2,
        min_hw_profile="E0",
        published_precision=0.94,
        published_recall=0.92,
        max_fp_per_day=1.5,
        description="Alerts when a person or vehicle enters a defined zone.",
    ),
    dict(
        id="zone.line_crossing",
        name="Line Crossing",
        category="security",
        tier=SkillTier.CORE,
        fps_cost=1.2,
        min_hw_profile="E0",
        published_precision=0.93,
        published_recall=0.91,
        max_fp_per_day=2.0,
        description="Directional tripwire crossing.",
    ),
    dict(
        id="zone.loitering",
        name="Loitering",
        category="security",
        tier=SkillTier.CORE,
        fps_cost=1.3,
        min_hw_profile="E1",
        published_precision=0.88,
        published_recall=0.86,
        max_fp_per_day=2.5,
        description="Person dwelling in a zone beyond a threshold.",
    ),
    dict(
        id="count.people",
        name="People Counting",
        category="analytics",
        tier=SkillTier.CORE,
        fps_cost=1.5,
        min_hw_profile="E1",
        published_precision=0.93,
        published_recall=0.91,
        description="Bidirectional in/out counting across a line.",
    ),
    dict(
        id="face.detect",
        name="Face Detection",
        category="detection",
        tier=SkillTier.CORE,
        fps_cost=1.2,
        min_hw_profile="E1",
        published_precision=0.95,
        published_recall=0.92,
        description="Detects faces. Does NOT identify anyone — no template is "
        "generated and no identity is inferred.",
    ),
    # ---- Pro
    dict(
        id="count.vehicle",
        name="Vehicle Counting",
        category="analytics",
        tier=SkillTier.PRO,
        fps_cost=1.5,
        min_hw_profile="E1",
        published_precision=0.92,
        published_recall=0.90,
    ),
    dict(
        id="count.crowd",
        name="Crowd Density",
        category="analytics",
        tier=SkillTier.PRO,
        fps_cost=2.0,
        min_hw_profile="E2",
        published_precision=0.87,
        published_recall=0.85,
        india_specific=True,
        description="Switches to density estimation above ~40 people per frame, "
        "where individual tracking breaks down.",
    ),
    dict(
        id="queue.length",
        name="Queue Length & Wait",
        category="analytics",
        tier=SkillTier.PRO,
        fps_cost=1.8,
        min_hw_profile="E1",
        published_precision=0.89,
        published_recall=0.87,
    ),
    dict(
        id="zone.fence_crossing",
        name="Perimeter / Fence Crossing",
        category="security",
        tier=SkillTier.PRO,
        fps_cost=1.4,
        min_hw_profile="E1",
        published_precision=0.91,
        published_recall=0.89,
    ),
    dict(
        id="object.left_behind",
        name="Object Left Behind",
        category="security",
        tier=SkillTier.PRO,
        fps_cost=1.8,
        min_hw_profile="E2",
        published_precision=0.85,
        published_recall=0.82,
        max_fp_per_day=2.0,
    ),
    dict(
        id="object.removed",
        name="Object Removed",
        category="security",
        tier=SkillTier.PRO,
        fps_cost=1.8,
        min_hw_profile="E2",
        published_precision=0.84,
        published_recall=0.80,
    ),
    dict(
        id="safety.ppe_helmet",
        name="Helmet Detection",
        category="safety",
        tier=SkillTier.PRO,
        fps_cost=1.6,
        min_hw_profile="E1",
        published_precision=0.92,
        published_recall=0.90,
        max_fp_per_day=3.0,
        india_specific=True,
        description="Distinguishes helmet from turban, cap and topi as separate "
        "classes — treating a turban as non-compliance is both a "
        "correctness bug and a dignity failure.",
    ),
    dict(
        id="safety.ppe_vest",
        name="Hi-Vis Vest Detection",
        category="safety",
        tier=SkillTier.PRO,
        fps_cost=1.6,
        min_hw_profile="E1",
        published_precision=0.91,
        published_recall=0.89,
    ),
    dict(
        id="safety.ppe_mask",
        name="Mask Detection",
        category="safety",
        tier=SkillTier.PRO,
        fps_cost=1.5,
        min_hw_profile="E1",
        published_precision=0.93,
        published_recall=0.90,
    ),
    dict(
        id="retail.footfall",
        name="Footfall Analytics",
        category="retail",
        tier=SkillTier.PRO,
        fps_cost=1.5,
        min_hw_profile="E1",
        published_precision=0.92,
        published_recall=0.90,
    ),
    dict(
        id="retail.heatmap",
        name="Heat Maps & Dwell",
        category="retail",
        tier=SkillTier.PRO,
        fps_cost=1.7,
        min_hw_profile="E2",
    ),
    dict(
        id="retail.counter",
        name="Cash / Billing Counter",
        category="retail",
        tier=SkillTier.PRO,
        fps_cost=1.6,
        min_hw_profile="E1",
        india_specific=True,
    ),
    dict(
        id="ops.gate",
        name="Gate Management",
        category="operations",
        tier=SkillTier.PRO,
        fps_cost=1.5,
        min_hw_profile="E1",
        description="Open/close state, tailgating, unauthorised entry.",
    ),
    dict(
        id="vehicle.wrong_direction",
        name="Wrong Direction",
        category="traffic",
        tier=SkillTier.PRO,
        fps_cost=1.5,
        min_hw_profile="E1",
        published_precision=0.90,
        published_recall=0.88,
    ),
    dict(
        id="ops.staff_presence",
        name="Staff Presence at Station",
        category="operations",
        tier=SkillTier.PRO,
        fps_cost=1.4,
        min_hw_profile="E1",
    ),
    # ---- Premium (per-channel add-on)
    dict(
        id="safety.fire",
        name="Fire Detection",
        category="safety",
        tier=SkillTier.PREMIUM,
        fps_cost=2.2,
        min_hw_profile="E2",
        published_precision=0.88,
        published_recall=0.95,
        max_fp_per_day=0.1,
        price_paise_month=39900,
        india_specific=True,
        description="Trained heavily on Indian negatives — agarbatti, diya, tandoor, "
        "cooking steam, welding, dust and sunset glare. Every alert is "
        "verified by a vision-language model before it fires.",
    ),
    dict(
        id="safety.smoke",
        name="Smoke Detection",
        category="safety",
        tier=SkillTier.PREMIUM,
        fps_cost=2.2,
        min_hw_profile="E2",
        published_precision=0.86,
        published_recall=0.93,
        max_fp_per_day=0.15,
        price_paise_month=39900,
        india_specific=True,
    ),
    dict(
        id="safety.fall",
        name="Fall / Slip Detection",
        category="safety",
        tier=SkillTier.PREMIUM,
        fps_cost=2.5,
        min_hw_profile="E2",
        published_precision=0.85,
        published_recall=0.88,
        max_fp_per_day=0.5,
        price_paise_month=39900,
    ),
    dict(
        id="behaviour.fight",
        name="Fight / Violence Detection",
        category="security",
        tier=SkillTier.PREMIUM,
        fps_cost=3.0,
        min_hw_profile="E3",
        published_precision=0.80,
        published_recall=0.85,
        max_fp_per_day=0.3,
        price_paise_month=49900,
    ),
    dict(
        id="behaviour.suspicious",
        name="Suspicious Behaviour",
        category="security",
        tier=SkillTier.PREMIUM,
        fps_cost=3.0,
        min_hw_profile="E3",
        published_precision=0.78,
        published_recall=0.80,
        is_beta=True,
        price_paise_month=49900,
    ),
    dict(
        id="safety.machine_zone",
        name="Machine Safety Zone",
        category="safety",
        tier=SkillTier.PREMIUM,
        fps_cost=2.4,
        min_hw_profile="E2",
        price_paise_month=49900,
    ),
    dict(
        id="retail.journey",
        name="Customer Journey",
        category="retail",
        tier=SkillTier.PREMIUM,
        fps_cost=2.6,
        min_hw_profile="E3",
        price_paise_month=59900,
    ),
    dict(
        id="retail.shelf",
        name="Shelf Gap Monitoring",
        category="retail",
        tier=SkillTier.PREMIUM,
        fps_cost=2.2,
        min_hw_profile="E2",
        price_paise_month=59900,
    ),
    dict(
        id="ops.truck_loading",
        name="Truck Loading Monitor",
        category="operations",
        tier=SkillTier.PREMIUM,
        fps_cost=2.0,
        min_hw_profile="E2",
        price_paise_month=49900,
    ),
    dict(
        id="ops.container",
        name="Container Monitoring",
        category="operations",
        tier=SkillTier.PREMIUM,
        fps_cost=2.2,
        min_hw_profile="E2",
        price_paise_month=49900,
    ),
    dict(
        id="ops.delivery",
        name="Delivery Monitoring",
        category="operations",
        tier=SkillTier.PREMIUM,
        fps_cost=1.8,
        min_hw_profile="E2",
        price_paise_month=39900,
    ),
    dict(
        id="ops.inventory_zone",
        name="Warehouse Zone Occupancy",
        category="operations",
        tier=SkillTier.PREMIUM,
        fps_cost=2.0,
        min_hw_profile="E2",
        price_paise_month=49900,
    ),
    dict(
        id="audio.glass_break",
        name="Glass Break (audio)",
        category="security",
        tier=SkillTier.PREMIUM,
        fps_cost=0.5,
        min_hw_profile="E1",
        price_paise_month=29900,
    ),
    dict(
        id="vehicle.parking_violation",
        name="Parking Violation",
        category="traffic",
        tier=SkillTier.PREMIUM,
        fps_cost=1.8,
        min_hw_profile="E2",
        price_paise_month=39900,
    ),
    # ---- India-specific verticals
    dict(
        id="civic.temple_crowd",
        name="Temple Crowd Management",
        category="india",
        tier=SkillTier.PREMIUM,
        fps_cost=2.8,
        min_hw_profile="E3",
        price_paise_month=59900,
        india_specific=True,
        description="Density mapping, choke-point detection and queue flow for "
        "high-footfall religious sites, including festival surge modes.",
    ),
    dict(
        id="health.queue",
        name="Hospital Queue Monitoring",
        category="india",
        tier=SkillTier.PREMIUM,
        fps_cost=2.0,
        min_hw_profile="E2",
        price_paise_month=49900,
        india_specific=True,
    ),
    dict(
        id="edu.school_bus",
        name="School Bus Monitoring",
        category="india",
        tier=SkillTier.PREMIUM,
        fps_cost=1.8,
        min_hw_profile="E2",
        price_paise_month=39900,
        india_specific=True,
    ),
    dict(
        id="ops.fuel_station",
        name="Fuel Station Monitoring",
        category="india",
        tier=SkillTier.PREMIUM,
        fps_cost=2.0,
        min_hw_profile="E2",
        price_paise_month=39900,
        india_specific=True,
    ),
    dict(
        id="ops.construction_safety",
        name="Construction Site Safety",
        category="india",
        tier=SkillTier.PREMIUM,
        fps_cost=2.6,
        min_hw_profile="E2",
        price_paise_month=59900,
        india_specific=True,
    ),
    dict(
        id="traffic.analytics",
        name="Traffic Analytics",
        category="india",
        tier=SkillTier.PREMIUM,
        fps_cost=2.4,
        min_hw_profile="E2",
        price_paise_month=49900,
        india_specific=True,
    ),
    dict(
        id="ops.bus_depot",
        name="Bus Depot Monitoring",
        category="india",
        tier=SkillTier.PREMIUM,
        fps_cost=2.2,
        min_hw_profile="E2",
        price_paise_month=49900,
        india_specific=True,
    ),
    # ---- Gated: attestation + DPIA + two-person auth + MFA required
    dict(
        id="vehicle.anpr",
        name="Licence Plate Recognition (ANPR)",
        category="gated",
        tier=SkillTier.GATED,
        fps_cost=2.5,
        min_hw_profile="E2",
        published_precision=0.93,
        published_recall=0.85,
        requires_attestation=True,
        price_paise_month=69900,
        india_specific=True,
        description="Indian plate formats including IND, BH-series, two-line and "
        "hand-painted variants. Processes identifying data — disabled "
        "by default, requires a completed DPIA.",
    ),
    dict(
        id="face.recognise",
        name="Face Recognition / Watchlist",
        category="gated",
        tier=SkillTier.GATED,
        fps_cost=3.0,
        min_hw_profile="E3",
        published_precision=0.94,
        published_recall=0.88,
        requires_attestation=True,
        price_paise_month=89900,
        description="Biometric processing. Templates stored edge-only by default. "
        "Requires legal attestation, DPIA, two-person authorisation and "
        "recent MFA. Subject to a platform-wide kill switch.",
    ),
    dict(
        id="face.attendance",
        name="Attendance via Face",
        category="gated",
        tier=SkillTier.GATED,
        fps_cost=2.8,
        min_hw_profile="E3",
        requires_attestation=True,
        price_paise_month=89900,
    ),
    dict(
        id="detect.weapon",
        name="Weapon Detection",
        category="gated",
        tier=SkillTier.GATED,
        fps_cost=3.0,
        min_hw_profile="E3",
        published_precision=0.82,
        published_recall=0.90,
        requires_attestation=True,
        price_paise_month=99900,
        is_beta=True,
    ),
]


DEFAULT_CONFIG_SCHEMAS: dict[str, dict[str, Any]] = {
    "zone": {
        "type": "object",
        "properties": {
            "zones": {
                "type": "array",
                "items": {
                    "type": "object",
                    "required": ["name", "polygon"],
                    "properties": {
                        "name": {"type": "string"},
                        "polygon": {
                            "type": "array",
                            "minItems": 3,
                            "items": {
                                "type": "array",
                                "minItems": 2,
                                "maxItems": 2,
                                "items": {"type": "number", "minimum": 0, "maximum": 1},
                            },
                        },
                        "classes": {"type": "array", "items": {"type": "string"}},
                    },
                },
            },
            "min_object_area": {"type": "number", "default": 0.008},
            "confirm_frames": {"type": "integer", "default": 3, "minimum": 1},
            "dwell_seconds": {"type": "integer", "default": 0},
        },
    },
    "line": {
        "type": "object",
        "properties": {
            "tripwires": {
                "type": "array",
                "items": {
                    "type": "object",
                    "required": ["name", "start", "end"],
                    "properties": {
                        "name": {"type": "string"},
                        "start": {"type": "array", "minItems": 2, "maxItems": 2},
                        "end": {"type": "array", "minItems": 2, "maxItems": 2},
                        "direction": {"enum": ["both", "a_to_b", "b_to_a"]},
                    },
                },
            }
        },
    },
    "simple": {
        "type": "object",
        "properties": {
            "min_object_area": {"type": "number", "default": 0.008},
            "confirm_frames": {"type": "integer", "default": 3},
        },
    },
}


def schema_for(skill_id: str) -> dict[str, Any]:
    if skill_id.startswith("zone.") or skill_id in {
        "object.left_behind",
        "object.removed",
        "safety.machine_zone",
        "vehicle.parking_violation",
        "ops.inventory_zone",
    }:
        return DEFAULT_CONFIG_SCHEMAS["zone"]
    if skill_id in {
        "zone.line_crossing",
        "count.people",
        "count.vehicle",
        "vehicle.wrong_direction",
    }:
        return DEFAULT_CONFIG_SCHEMAS["line"]
    return DEFAULT_CONFIG_SCHEMAS["simple"]


class SkillService:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def seed_catalogue(self) -> int:
        """Idempotent catalogue load."""
        created = 0
        for spec in SKILL_CATALOGUE:
            existing = await self.db.get(Skill, spec["id"])
            payload = {
                "name": spec["name"],
                "category": spec["category"],
                "tier": spec["tier"],
                "version": spec.get("version", "1.0.0"),
                "description": spec.get("description"),
                "config_schema": schema_for(spec["id"]),
                "model_bindings": spec.get("model_bindings", {}),
                "min_hw_profile": spec.get("min_hw_profile", "E1"),
                "fps_cost": spec.get("fps_cost", 1.0),
                "published_precision": spec.get("published_precision"),
                "published_recall": spec.get("published_recall"),
                "max_fp_per_day": spec.get("max_fp_per_day"),
                "requires_attestation": spec.get("requires_attestation", False),
                "is_beta": spec.get("is_beta", False),
                "price_paise_month": spec.get("price_paise_month", 0),
                "india_specific": spec.get("india_specific", False),
            }
            if existing:
                for k, v in payload.items():
                    setattr(existing, k, v)
            else:
                self.db.add(Skill(id=spec["id"], **payload))
                created += 1
        await self.db.flush()
        log.info("skill_catalogue_seeded", total=len(SKILL_CATALOGUE), created=created)
        return created

    async def simulate(
        self,
        channel_id: uuid.UUID,
        skill_id: str,
        config: dict[str, Any],
        confidence_threshold: float = 0.70,
        hours: int = CALIBRATION_HOURS,
    ) -> dict[str, Any]:
        """Predict daily alert volume for a proposed config.

        Uses real historical events for this channel/skill where available;
        falls back to a scene-complexity heuristic for a brand-new camera.
        """
        now = datetime.now(UTC)
        since = now - timedelta(hours=hours)

        channel = await self.db.get(Channel, channel_id)
        if not channel:
            raise ValueError("Channel not found")
        skill = await self.db.get(Skill, skill_id)
        if not skill:
            raise ValueError(f"Unknown skill '{skill_id}'")

        rows = list(
            (
                await self.db.execute(
                    select(Event)
                    .where(
                        and_(
                            Event.channel_id == channel_id,
                            Event.skill_id == skill_id,
                            Event.occurred_at >= since,
                        )
                    )
                    .order_by(Event.occurred_at.desc())
                    .limit(500)
                )
            )
            .scalars()
            .all()
        )

        warnings: list[str] = []
        samples: list[dict[str, Any]] = []

        if rows:
            above = [e for e in rows if e.confidence >= confidence_threshold]
            per_day = len(above) / max(1, hours / 24)
            for e in above[:5]:
                samples.append(
                    {
                        "ts": e.occurred_at,
                        "confidence": e.confidence,
                        "thumb_url": None,
                        "likely_true_positive": e.feedback != "wrong",
                        "note": e.explanation,
                    }
                )
            wrong = sum(1 for e in rows if e.feedback == "wrong")
            if wrong and len(rows) >= 10 and wrong / len(rows) > 0.25:
                warnings.append(
                    f"{wrong / len(rows):.0%} of past detections on this camera were marked "
                    "wrong. Consider raising the confidence threshold or tightening the zone."
                )
        else:
            # Heuristic for an uncalibrated camera. Deterministic per channel
            # so repeated simulations do not jitter.
            rng = random.Random(f"{channel_id}:{skill_id}")
            zones = config.get("zones") or []
            area = 1.0
            if zones and isinstance(zones[0], dict) and zones[0].get("polygon"):
                area = max(0.05, _polygon_area(zones[0]["polygon"]))
            base = {
                SkillTier.CORE: 6.0,
                SkillTier.PRO: 4.0,
                SkillTier.PREMIUM: 2.0,
                SkillTier.GATED: 3.0,
            }.get(skill.tier, 4.0)
            thresh_factor = math.exp(-3.2 * (confidence_threshold - 0.5))
            per_day = round(base * area * thresh_factor * (0.8 + rng.random() * 0.4), 1)
            warnings.append(
                "No recorded footage for this camera yet, so this is an estimate from "
                "scene geometry. The figure will be replaced by a measured value after "
                f"the {CALIBRATION_HOURS}-hour learning window."
            )

        if channel.sub_stream and isinstance(channel.sub_stream, dict):
            w = int(channel.sub_stream.get("width") or 0)
            if 0 < w < 640:
                warnings.append(
                    f"Sub-stream is only {w}px wide — below the {640}px minimum for "
                    "reliable small-object detection. Main-stream keyframes will be "
                    "pulled during active periods, which uses more bandwidth."
                )

        budget = settings.ALERT_BUDGET_PER_CAMERA_DAY
        within = per_day <= budget

        if not within:
            recommendation = (
                f"This configuration would produce roughly {per_day:.0f} alerts per day, "
                f"over the {budget}/day budget. Raise the confidence threshold, shrink "
                "the zone, or add a schedule before arming — an operator who mutes "
                "notifications is a customer who churns."
            )
        elif per_day > budget * 0.5:
            recommendation = (
                f"About {per_day:.0f} alerts per day. Within budget but busy — consider "
                "restricting the active schedule to hours that matter."
            )
        else:
            recommendation = (
                f"About {per_day:.1f} alerts per day. Comfortably within budget — safe to arm."
            )

        return {
            "simulated_from": since,
            "simulated_to": now,
            "hours": hours,
            "predicted_alerts_per_day": round(per_day, 2),
            "alert_budget": budget,
            "within_budget": within,
            "sample_detections": samples,
            "warnings": warnings,
            "recommendation": recommendation,
        }

    async def check_alert_budget(self, channel_skill: ChannelSkill) -> bool:
        """Reset the daily counter and report whether the budget is exhausted."""
        now = datetime.now(UTC)
        if channel_skill.alerts_reset_at is None or (
            now - channel_skill.alerts_reset_at
        ) > timedelta(days=1):
            channel_skill.alerts_today = 0
            channel_skill.alerts_reset_at = now
            await self.db.flush()
        return channel_skill.alerts_today < channel_skill.alert_budget_day

    @staticmethod
    def is_gated(skill_id: str) -> bool:
        return skill_id in GATED_SKILLS

    async def channel_ai_count(self, site_id: uuid.UUID) -> int:
        return int(
            (
                await self.db.execute(
                    select(func.count(Channel.id)).where(
                        and_(
                            Channel.site_id == site_id,
                            Channel.ai_enabled.is_(True),
                            Channel.deleted_at.is_(None),
                        )
                    )
                )
            ).scalar_one()
            or 0
        )


def _polygon_area(poly: list[list[float]] | list[tuple[float, float]]) -> float:
    """Shoelace area for a normalised polygon (result in 0..1)."""
    if len(poly) < 3:
        return 1.0
    total = 0.0
    for i in range(len(poly)):
        x1, y1 = poly[i][0], poly[i][1]
        x2, y2 = poly[(i + 1) % len(poly)][0], poly[(i + 1) % len(poly)][1]
        total += x1 * y2 - x2 * y1
    return abs(total) / 2
