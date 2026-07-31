"""Seed reference data and an optional demo tenant.

python -m app.seed              # plans, skills, compatibility matrix
python -m app.seed --demo       # + a fully populated demo organisation
"""

from __future__ import annotations

import argparse
import asyncio
import random
import uuid
from datetime import UTC, date, datetime, timedelta

from sqlalchemy import select

from app.core.database import SessionLocal, init_models
from app.core.logging import configure_logging, get_logger
from app.core.security import credential_cipher, hash_password
from app.models import (
    Channel,
    ChannelSkill,
    Device,
    DeviceModel,
    DeviceTelemetry,
    EdgeNode,
    Event,
    Membership,
    Organization,
    Partner,
    Plan,
    Site,
    Subscription,
    Track,
    User,
)
from app.models.enums import (
    DeviceKind,
    DeviceState,
    ERStatus,
    OrgStatus,
    PartnerTier,
    PlanCode,
    Severity,
    SubscriptionStatus,
    Transport,
)
from app.services.billing import DEFAULT_PLANS
from app.services.skills import SkillService

configure_logging()
log = get_logger("seed")


# Real models from the Indian market. ER status reflects the post-April-2026
# STQC reality: the mandate governs sale of new units, not the operation of
# equipment already installed — which is exactly the estate we serve.
COMPATIBILITY: list[dict] = [
    dict(
        manufacturer="CP Plus",
        model="CP-UNC-TA21PL3-V3",
        kind="ip_camera",
        adapter_id="cpplus",
        oem_lineage="Dahua",
        er_status=ERStatus.COMPLIANT,
        verified_caps=[
            "get_device_info",
            "enumerate_channels",
            "get_stream_uri",
            "snapshot",
            "get_storage_status",
            "reboot",
        ],
        rtsp_patterns=[
            "rtsp://{creds}{host}:554/cam/realmonitor?channel={channel}&subtype={substream}"
        ],
    ),
    dict(
        manufacturer="CP Plus",
        model="CP-UVR-0801E1-CS",
        kind="dvr",
        adapter_id="cpplus",
        oem_lineage="Dahua",
        er_status=ERStatus.COMPLIANT,
        verified_caps=[
            "get_device_info",
            "enumerate_channels",
            "get_stream_uri",
            "get_storage_status",
            "get_recording_index",
            "reboot",
        ],
    ),
    dict(
        manufacturer="Hikvision",
        model="DS-2CD1143G0-I",
        kind="ip_camera",
        adapter_id="hikvision",
        er_status=ERStatus.NON_COMPLIANT,
        verified_caps=[
            "get_device_info",
            "enumerate_channels",
            "get_stream_uri",
            "snapshot",
            "ptz_control",
            "reboot",
        ],
        notes="Widely installed pre-2026. Fully supported; ER status is advisory only.",
    ),
    dict(
        manufacturer="Hikvision",
        model="DS-7616NI-K2",
        kind="nvr",
        adapter_id="hikvision",
        er_status=ERStatus.NON_COMPLIANT,
        verified_caps=[
            "get_device_info",
            "enumerate_channels",
            "get_stream_uri",
            "get_storage_status",
            "get_recording_index",
            "reboot",
        ],
        known_quirks=["concurrent_session_limit"],
        notes="Limits concurrent RTSP sessions; the stream manager multiplexes a single pull.",
    ),
    dict(
        manufacturer="Dahua",
        model="DH-IPC-HFW1230S",
        kind="ip_camera",
        adapter_id="dahua",
        er_status=ERStatus.NON_COMPLIANT,
        verified_caps=["get_device_info", "enumerate_channels", "get_stream_uri", "snapshot"],
    ),
    dict(
        manufacturer="Prama",
        model="PT-TX-2M",
        kind="ip_camera",
        adapter_id="prama",
        oem_lineage="Hikvision",
        er_status=ERStatus.COMPLIANT,
        verified_caps=["get_device_info", "enumerate_channels", "get_stream_uri", "snapshot"],
    ),
    dict(
        manufacturer="Matrix",
        model="SATATYA-CIBR30FL40CWP",
        kind="ip_camera",
        adapter_id="matrix",
        er_status=ERStatus.COMPLIANT,
        verified_caps=[
            "get_device_info",
            "enumerate_channels",
            "get_stream_uri",
            "snapshot",
            "relay_output",
        ],
    ),
    dict(
        manufacturer="Sparsh",
        model="SIPC-2MP-DM",
        kind="ip_camera",
        adapter_id="sparsh",
        er_status=ERStatus.COMPLIANT,
        verified_caps=["get_device_info", "enumerate_channels", "get_stream_uri"],
    ),
    dict(
        manufacturer="Secureye",
        model="S-4CH-XVR",
        kind="dvr",
        adapter_id="secureye",
        oem_lineage="Xiongmai",
        er_status=ERStatus.UNKNOWN,
        verified_caps=["get_stream_uri", "enumerate_channels"],
        known_quirks=["onvif_auth_digest_only", "rtsp_requires_tcp", "subscription_renew_broken"],
        notes="Partial ONVIF. Driven through the RTSP pattern library with digest auth.",
    ),
    dict(
        manufacturer="Uniview",
        model="IPC2124LB-SF28KM-G",
        kind="ip_camera",
        adapter_id="uniview",
        er_status=ERStatus.COMPLIANT,
        verified_caps=["get_device_info", "enumerate_channels", "get_stream_uri", "snapshot"],
    ),
    dict(
        manufacturer="Godrej",
        model="STL-IP-2MP-DOME",
        kind="ip_camera",
        adapter_id="godrej",
        oem_lineage="Hikvision",
        er_status=ERStatus.COMPLIANT,
        verified_caps=["get_device_info", "enumerate_channels", "get_stream_uri"],
    ),
    dict(
        manufacturer="Trueview",
        model="TV-IP-2MP-BULLET",
        kind="ip_camera",
        adapter_id="trueview",
        oem_lineage="Xiongmai",
        er_status=ERStatus.UNKNOWN,
        verified_caps=["get_stream_uri"],
        known_quirks=["rtsp_requires_tcp"],
    ),
    dict(
        manufacturer="Hi-Focus",
        model="HF-IPC-D2400",
        kind="ip_camera",
        adapter_id="hifocus",
        er_status=ERStatus.COMPLIANT,
        verified_caps=["get_device_info", "get_stream_uri", "enumerate_channels"],
    ),
    dict(
        manufacturer="Qubo",
        model="Smart Cam 360",
        kind="ip_camera",
        adapter_id="qubo",
        er_status=ERStatus.COMPLIANT,
        verified_caps=["get_stream_uri"],
        notes="Consumer Wi-Fi. Some firmware is cloud-relay only — documented as Limited Support.",
    ),
    dict(
        manufacturer="TP-Link",
        model="VIGI C340",
        kind="ip_camera",
        adapter_id="tplink_vigi",
        er_status=ERStatus.COMPLIANT,
        verified_caps=["get_device_info", "enumerate_channels", "get_stream_uri", "snapshot"],
    ),
    dict(
        manufacturer="Axis",
        model="P3245-LV",
        kind="ip_camera",
        adapter_id="axis",
        er_status=ERStatus.COMPLIANT,
        verified_caps=[
            "get_device_info",
            "enumerate_channels",
            "get_stream_uri",
            "snapshot",
            "ptz_control",
            "two_way_audio",
            "relay_output",
        ],
    ),
    dict(
        manufacturer="Bosch",
        model="FLEXIDOME IP 5000i",
        kind="ip_camera",
        adapter_id="bosch",
        er_status=ERStatus.COMPLIANT,
        verified_caps=["get_device_info", "enumerate_channels", "get_stream_uri", "snapshot"],
    ),
    dict(
        manufacturer="Hanwha",
        model="XNV-6081Z",
        kind="ip_camera",
        adapter_id="hanwha",
        er_status=ERStatus.COMPLIANT,
        verified_caps=["get_device_info", "enumerate_channels", "get_stream_uri", "snapshot"],
    ),
    dict(
        manufacturer="Honeywell",
        model="HC30W45R3",
        kind="ip_camera",
        adapter_id="honeywell",
        er_status=ERStatus.COMPLIANT,
        verified_caps=["get_device_info", "get_stream_uri", "enumerate_channels"],
    ),
    dict(
        manufacturer="Reolink",
        model="RLC-810A",
        kind="ip_camera",
        adapter_id="reolink",
        er_status=ERStatus.UNKNOWN,
        verified_caps=["get_device_info", "get_stream_uri", "snapshot"],
    ),
]


async def seed_reference() -> None:
    async with SessionLocal() as db:
        for spec in DEFAULT_PLANS:
            if not await db.get(Plan, spec["code"]):
                db.add(Plan(**spec))
        await db.flush()
        log.info("plans_seeded", count=len(DEFAULT_PLANS))

        created = await SkillService(db).seed_catalogue()
        log.info("skills_seeded", created=created)

        added = 0
        for entry in COMPATIBILITY:
            exists = (
                await db.execute(
                    select(DeviceModel).where(
                        DeviceModel.manufacturer == entry["manufacturer"],
                        DeviceModel.model == entry["model"],
                    )
                )
            ).scalar_one_or_none()
            if not exists:
                db.add(DeviceModel(**entry, last_tested_at=date.today()))
                added += 1
        await db.commit()
        log.info("compatibility_seeded", added=added, total=len(COMPATIBILITY))


async def seed_demo() -> None:
    """A realistic Tamil Nadu jewellery retailer: 32 cameras, 7 with AI."""
    async with SessionLocal() as db:
        existing = (
            await db.execute(select(Organization).where(Organization.slug == "demo-jewellers"))
        ).scalar_one_or_none()
        if existing:
            log.info("demo_exists", org_id=str(existing.id))
            return

        partner = Partner(
            legal_name="Sri Balaji Security Systems Pvt Ltd",
            display_name="Sri Balaji Systems",
            slug="sri-balaji",
            tier=PartnerTier.GOLD,
            gstin="33AABCS1234A1Z5",
            contact_email="ravi@sribalajisystems.in",
            contact_phone="+919876543210",
            commission_pct=25.0,
            address={"city": "Madurai", "state": "TN", "pincode": "625001"},
            onboarded_at=datetime.now(UTC) - timedelta(days=400),
        )
        db.add(partner)
        await db.flush()

        org = Organization(
            partner_id=partner.id,
            legal_name="Meenakshi Jewellers Pvt Ltd",
            display_name="Meenakshi Jewellers",
            slug="demo-jewellers",
            status=OrgStatus.ACTIVE,
            vertical="jewellery_retail",
            gstin="33AAECM5678B1Z9",
            billing_state="TN",
            billing_address={
                "line1": "142, East Chitrai Street",
                "city": "Madurai",
                "state": "TN",
                "pincode": "625001",
                "country": "IN",
            },
            primary_language="ta",
            dpo_name="Lakshmi Narayanan",
            dpo_email="privacy@meenakshijewellers.in",
            grievance_contact="privacy@meenakshijewellers.in / +91 452 234 5678",
        )
        db.add(org)
        await db.flush()

        owner = User(
            email="owner@meenakshijewellers.in",
            phone="+919443012345",
            full_name="Meena Krishnan",
            password_hash=hash_password("DemoPass2026!"),
            preferred_language="ta",
        )
        db.add(owner)
        await db.flush()
        db.add(
            Membership(
                user_id=owner.id,
                org_id=org.id,
                role_name="owner",
                accepted_at=datetime.now(UTC),
            )
        )

        site = Site(
            org_id=org.id,
            name="Meenakshi Jewellers — Madurai Main",
            code="MDU-01",
            vertical="jewellery_retail",
            deployment_mode="M2",
            address={
                "line1": "142, East Chitrai Street",
                "city": "Madurai",
                "state": "TN",
                "pincode": "625001",
                "country": "IN",
            },
            latitude=9.9195,
            longitude=78.1193,
            languages=["ta", "en"],
            commissioned_at=datetime.now(UTC) - timedelta(days=120),
        )
        db.add(site)
        await db.flush()

        edge = EdgeNode(
            org_id=org.id,
            site_id=site.id,
            name="SentriX Edge E2 — Server Room",
            sku="E2",
            hardware={"cpu": "Intel N150", "accelerator": "Hailo-8 26 TOPS", "ram_gb": 16},
            agent_version="1.0.0",
            model_bundle_version="2026.07",
            ai_channel_capacity=20,
            ai_channels_used=7,
            is_online=True,
            last_heartbeat_at=datetime.now(UTC),
            cpu_pct=42.0,
            mem_pct=58.0,
            disk_pct=61.0,
            temperature_c=52.0,
            provisioned_at=datetime.now(UTC) - timedelta(days=120),
        )
        db.add(edge)
        await db.flush()

        # A deliberately mixed-brand estate — the reality after April 2026.
        nvr = Device(
            org_id=org.id,
            site_id=site.id,
            edge_node_id=edge.id,
            display_name="Main NVR (16ch)",
            kind=DeviceKind.NVR,
            manufacturer="Hikvision",
            model="DS-7616NI-K2",
            firmware="V4.30.085",
            serial_number="DS7616NI0120240115AAWR",
            mac_address="44:47:cc:1a:2b:3c",
            ip_address="192.168.1.64",
            ports={"http": 80, "rtsp": 554},
            adapter_id="hikvision",
            adapter_version="1.3.0",
            transport=Transport.ONVIF,
            caps_declared=[
                "get_device_info",
                "enumerate_channels",
                "get_stream_uri",
                "snapshot",
                "ptz_control",
                "get_storage_status",
                "get_recording_index",
                "reboot",
            ],
            caps_effective=[
                "get_device_info",
                "enumerate_channels",
                "get_stream_uri",
                "get_storage_status",
                "get_recording_index",
                "reboot",
            ],
            caps_probed_at=datetime.now(UTC) - timedelta(hours=6),
            caps_notes=["ptz_control: device reports support but returns fault 400"],
            quirks=["concurrent_session_limit"],
            cred_username="admin",
            cred_ciphertext=credential_cipher.encrypt("Str0ngPass!", str(org.id)),
            state=DeviceState.ACTIVE,
            last_seen_at=datetime.now(UTC),
            installed_at=date.today() - timedelta(days=120),
            warranty_expires=date.today() + timedelta(days=610),
            er_status=ERStatus.NON_COMPLIANT,
        )
        db.add(nvr)

        cp_nvr = Device(
            org_id=org.id,
            site_id=site.id,
            edge_node_id=edge.id,
            display_name="CP Plus NVR (16ch)",
            kind=DeviceKind.NVR,
            manufacturer="CP Plus",
            model="CP-UNR-4K4162-V2",
            oem_lineage="Dahua",
            firmware="V4.001.13",
            ip_address="192.168.1.65",
            ports={"http": 80, "rtsp": 554},
            adapter_id="cpplus",
            adapter_version="1.2.0",
            transport=Transport.ONVIF,
            caps_declared=[
                "get_device_info",
                "enumerate_channels",
                "get_stream_uri",
                "get_storage_status",
                "reboot",
            ],
            caps_effective=[
                "get_device_info",
                "enumerate_channels",
                "get_stream_uri",
                "get_storage_status",
                "reboot",
            ],
            caps_probed_at=datetime.now(UTC) - timedelta(hours=6),
            cred_username="admin",
            cred_ciphertext=credential_cipher.encrypt("Adm1n@2026", str(org.id)),
            state=DeviceState.ACTIVE,
            last_seen_at=datetime.now(UTC),
            installed_at=date.today() - timedelta(days=45),
            er_status=ERStatus.COMPLIANT,
        )
        db.add(cp_nvr)

        offline_cam = Device(
            org_id=org.id,
            site_id=site.id,
            edge_node_id=edge.id,
            display_name="Rear Gate Camera",
            kind=DeviceKind.IP_CAMERA,
            manufacturer="Secureye",
            model="S-4CH-XVR",
            oem_lineage="Xiongmai",
            ip_address="192.168.1.92",
            adapter_id="secureye",
            adapter_version="1.0.0",
            transport=Transport.RTSP,
            caps_effective=["get_stream_uri"],
            quirks=["rtsp_requires_tcp", "onvif_auth_digest_only"],
            cred_username="admin",
            cred_ciphertext=credential_cipher.encrypt("admin", str(org.id)),
            cred_is_weak=True,  # surfaces in the compliance posture
            state=DeviceState.OFFLINE,
            last_seen_at=datetime.now(UTC) - timedelta(hours=2, minutes=41),
            state_changed_at=datetime.now(UTC) - timedelta(hours=2, minutes=41),
            er_status=ERStatus.UNKNOWN,
        )
        db.add(offline_cam)
        await db.flush()

        layout = [
            ("Entrance", True),
            ("Strong Room", True),
            ("Counter 1", True),
            ("Counter 2", True),
            ("Gold Melting Room", True),
            ("Corridor 1", False),
            ("Corridor 2", False),
            ("Staff Entry", True),
            ("Parking", True),
            ("Reception", False),
            ("Display Hall A", False),
            ("Display Hall B", False),
            ("Stairwell", False),
            ("Back Office", False),
            ("Loading Bay", False),
            ("Terrace", False),
        ]
        ai_count = 0
        channels: list[Channel] = []
        for i, (name, wants_ai) in enumerate(layout):
            ch = Channel(
                org_id=org.id,
                site_id=site.id,
                device_id=nvr.id,
                channel_index=i,
                display_name=name,
                zone_label=name,
                main_stream={
                    "codec": "H264",
                    "width": 1920,
                    "height": 1080,
                    "fps": 25,
                    "bitrate_kbps": 4096,
                },
                sub_stream={
                    "codec": "H264",
                    "width": 704,
                    "height": 576,
                    "fps": 12,
                    "bitrate_kbps": 512,
                },
                ai_enabled=wants_ai and ai_count < 7,
                analysis_fps=6 if wants_ai else 4,
                health_score=random.randint(78, 98),
                last_frame_at=datetime.now(UTC),
            )
            if ch.ai_enabled:
                ai_count += 1
                ch.ai_enabled_at = datetime.now(UTC) - timedelta(days=30)
            db.add(ch)
            channels.append(ch)

        for i in range(16):
            db.add(
                Channel(
                    org_id=org.id,
                    site_id=site.id,
                    device_id=cp_nvr.id,
                    channel_index=i,
                    display_name=f"CP Camera {i + 1}",
                    main_stream={
                        "codec": "H265",
                        "width": 2560,
                        "height": 1440,
                        "fps": 20,
                        "bitrate_kbps": 6144,
                    },
                    sub_stream={
                        "codec": "H264",
                        "width": 640,
                        "height": 360,
                        "fps": 10,
                        "bitrate_kbps": 384,
                    },
                    health_score=random.randint(82, 99),
                    last_frame_at=datetime.now(UTC),
                )
            )
        await db.flush()

        skill_map = {
            "Entrance": ["detect.human", "count.people", "camera.tamper"],
            "Strong Room": ["zone.intrusion", "camera.tamper"],
            "Counter 1": ["retail.counter", "detect.human"],
            "Counter 2": ["retail.counter"],
            "Gold Melting Room": ["zone.intrusion", "safety.fire"],
            "Staff Entry": ["count.people"],
            "Parking": ["detect.vehicle", "zone.loitering"],
        }
        for ch in channels:
            for skill_id in skill_map.get(ch.display_name, []):
                if not ch.ai_enabled:
                    continue
                db.add(
                    ChannelSkill(
                        org_id=org.id,
                        channel_id=ch.id,
                        skill_id=skill_id,
                        enabled=True,
                        config={
                            "zones": [
                                {
                                    "name": ch.display_name,
                                    "polygon": [[0.1, 0.2], [0.9, 0.2], [0.9, 0.9], [0.1, 0.9]],
                                    "classes": ["person"],
                                }
                            ]
                        }
                        if skill_id.startswith("zone.")
                        else {},
                        confidence_threshold=0.72,
                        severity=Severity.CRITICAL
                        if skill_id in ("zone.intrusion", "safety.fire")
                        else Severity.MEDIUM,
                        simulated_at=datetime.now(UTC) - timedelta(days=30),
                        sim_predicted_per_day=round(random.uniform(0.5, 3.2), 1),
                        enabled_by=owner.id,
                    )
                )

        site.channels_connected = 32
        site.channels_ai = ai_count
        site.health_score = 86
        site.health_components = {
            "availability": 92,
            "recording": 88,
            "image_quality": 79,
            "storage": 71,
            "network": 94,
            "security": 60,
        }
        site.health_updated_at = datetime.now(UTC)

        now = datetime.now(UTC)
        db.add(
            Subscription(
                org_id=org.id,
                site_id=site.id,
                plan_code=PlanCode.BUSINESS,
                status=SubscriptionStatus.ACTIVE,
                term="monthly",
                current_period_start=now.replace(day=1),
                current_period_end=now.replace(day=1) + timedelta(days=30),
                quantity_channels=32,
                quantity_ai=ai_count,
                storage_gb=120,
            )
        )

        # Telemetry with a deteriorating disk so predictive maintenance fires.
        for hours_ago in range(0, 336, 6):
            ts = now - timedelta(hours=hours_ago)
            progress = 1 - (hours_ago / 336)
            db.add(
                DeviceTelemetry(
                    ts=ts,
                    org_id=org.id,
                    site_id=site.id,
                    device_id=nvr.id,
                    reachable=True,
                    rtt_ms=random.uniform(1.5, 6.0),
                    packet_loss_pct=random.uniform(0, 1.2),
                    stream_fps=24.5,
                    stream_bitrate_kbps=4000,
                    disk_used_pct=68 + progress * 22,
                    disk_smart={
                        "reallocated_sectors": int(12 + progress * 55),
                        "pending_sectors": int(2 + progress * 9),
                        "crc_errors": 3,
                    },
                    temperature_c=random.uniform(44, 58),
                    recording_ok=True,
                    blur_score=random.uniform(0.72, 0.88),
                    brightness=random.uniform(0.4, 0.6),
                )
            )
        for hours_ago in range(0, 24, 2):
            db.add(
                DeviceTelemetry(
                    ts=now - timedelta(hours=hours_ago),
                    org_id=org.id,
                    site_id=site.id,
                    device_id=offline_cam.id,
                    reachable=hours_ago > 3,
                    rtt_ms=None if hours_ago <= 3 else 4.2,
                    recording_ok=hours_ago > 3,
                )
            )

        # Searchable tracks, including night-time records where colour is
        # unreliable — that is what makes the caveat machinery demonstrable.
        colours = ["red", "blue", "white", "black", "green"]
        for i in range(60):
            t = now - timedelta(hours=random.uniform(0, 48))
            is_night = t.astimezone().hour >= 19 or t.astimezone().hour <= 6
            ch = random.choice([c for c in channels if c.ai_enabled])
            db.add(
                Track(
                    t_start=t,
                    t_end=t + timedelta(seconds=random.randint(5, 60)),
                    org_id=org.id,
                    site_id=site.id,
                    channel_id=ch.id,
                    channel_name=ch.display_name,
                    object_class=random.choice(["person", "person", "person", "vehicle"]),
                    attributes={
                        "upper_colour": random.choice(colours),
                        "upper_colour_conf": round(random.uniform(0.7, 0.95), 2),
                        "carrying": ["bag"] if random.random() > 0.7 else [],
                    },
                    direction=random.choice(["inbound", "outbound"]),
                    dwell_seconds=random.randint(3, 180),
                    entry_zone=ch.display_name,
                    quality={
                        "colour_reliable": not is_night,
                        "lighting": "ir_night" if is_night else "daylight",
                        "resolution": "1920x1080",
                    },
                )
            )

        for i in range(12):
            t = now - timedelta(hours=random.uniform(0, 24))
            ch = random.choice([c for c in channels if c.ai_enabled])
            db.add(
                Event(
                    occurred_at=t,
                    org_id=org.id,
                    site_id=site.id,
                    channel_id=ch.id,
                    channel_name=ch.display_name,
                    skill_id="detect.human",
                    skill_version="1.0.0",
                    detected_at=t + timedelta(milliseconds=380),
                    severity=Severity.INFO,
                    confidence=round(random.uniform(0.78, 0.97), 2),
                    explanation=(
                        f"A person was detected at {ch.display_name} and remained "
                        f"for {random.randint(4, 40)} seconds during normal trading hours."
                    ),
                    object_class="person",
                    object_count=1,
                    idempotency_key=uuid.uuid4(),
                )
            )

        await db.commit()
        log.info(
            "demo_seeded",
            org=org.slug,
            site=site.name,
            channels=32,
            ai_channels=ai_count,
        )
        print("\n" + "=" * 66)
        print("  DEMO TENANT READY")
        print("=" * 66)
        print(f"  Organisation : {org.display_name} ({org.slug})")
        print(f"  Site         : {site.name}")
        print(f"  Cameras      : 32 connected, {ai_count} with AI enabled")
        print(
            f"  Partner      : {partner.display_name} ({partner.tier} — "
            f"{partner.commission_pct}% recurring)"
        )
        print()
        print("  Sign in with")
        print("    email    : owner@meenakshijewellers.in")
        print("    password : DemoPass2026!")
        print()
        print("  Seeded to demonstrate:")
        print("    • Mixed-brand estate (Hikvision + CP Plus + Secureye)")
        print("    • One offline camera with a correlated fault")
        print("    • A weak-credential device flagged in compliance posture")
        print("    • A degrading disk that triggers predictive maintenance")
        print("    • Night-time tracks where colour search is unreliable")
        print("=" * 66 + "\n")


async def main() -> None:
    ap = argparse.ArgumentParser(description="Seed SentriX AI reference data")
    ap.add_argument("--demo", action="store_true", help="also create a demo tenant")
    ap.add_argument(
        "--create-tables",
        action="store_true",
        help="create tables directly (dev only; prefer Alembic)",
    )
    args = ap.parse_args()

    if args.create_tables:
        await init_models()
        log.info("tables_created")

    await seed_reference()
    if args.demo:
        await seed_demo()


if __name__ == "__main__":
    asyncio.run(main())
