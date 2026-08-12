"""Phase 5 — device onboarding through the shared service.

Covers the commit step of the installer flow: a probed device becomes a
Device row, its channels, an audit entry and a billing quantity — or none of
those things. The tests exercise ``OnboardingService`` directly because it is
the single creation path shared by the cloud auto-configure endpoint and the
edge-mediated installer endpoint; a regression here breaks both.
"""

from __future__ import annotations

import uuid

import pytest
import pytest_asyncio
from sqlalchemy import select

from app.core.exceptions import Conflict, ValidationFailed
from app.core.security import credential_cipher
from app.models.device import Channel, Device
from app.models.enums import DeviceKind, DeviceState
from app.services.onboarding import OnboardingService


def probe_result(*, channels: int = 1, effective: list[str] | None = None) -> dict:
    """A UDAL ``auto_configure`` result, shaped exactly as the edge returns it."""
    effective = ["get_device_info", "get_stream_uri", "snapshot"] if effective is None else effective
    return {
        "manufacturer": "Hikvision",
        "adapter_id": "hikvision",
        "adapter_version": "1.0.0",
        "identity": {
            "manufacturer": "Hikvision",
            "model": "DS-2CD1043G0-I",
            "oem_lineage": None,
            "firmware": "V5.7.3",
            "serial": "DS-2CD1043G020240101",
            "mac": "44:47:CC:11:22:33",
        },
        "channels": [
            {
                "index": i,
                "name": f"Channel {i + 1}",
                "main_stream": {"uri": f"rtsp://192.168.1.64:554/Streaming/Channels/{i + 1}01"},
                "sub_stream": None,
                "is_ptz": False,
                "has_audio": False,
            }
            for i in range(channels)
        ],
        "capabilities": {
            "declared": [*effective, "ptz_control"],
            "effective": effective,
            "probed_at": "2026-08-13T09:00:00+00:00",
            "quirks": [],
            "notes": [],
            "probes": [{"capability": c, "supported": True} for c in effective]
            + [{"capability": "ptz_control", "supported": False}],
        },
        "quirks": [],
        "evidence": {"device_reported": "Hikvision"},
        "errors": [],
    }


@pytest_asyncio.fixture
async def tenant(client, registered, site, db):
    """An organisation and site created through the real registration flow."""
    return {
        "org_id": uuid.UUID(site["org_id"]),
        "site_id": uuid.UUID(site["id"]),
    }


# --------------------------------------------------------------- creation
@pytest.mark.asyncio
async def test_a_probed_camera_becomes_a_device_with_channels(db, tenant) -> None:
    svc = OnboardingService(db)

    device, channels, summary = await svc.create_from_probe(
        org_id=tenant["org_id"],
        site_id=tenant["site_id"],
        ip="192.168.1.64",
        probe=probe_result(),
        username="admin",
        password="Str0ngCamPass!",
        display_name=None,
        purchased_brand=None,
        ports={"http": 80, "rtsp": 554},
        edge_node_id=None,
        actor_id=None,
        ownership_affirmed=True,
    )

    assert device.id is not None
    assert device.ip_address == "192.168.1.64"
    assert device.kind == DeviceKind.IP_CAMERA
    assert device.state == DeviceState.ACTIVE
    assert len(channels) == 1
    assert channels[0].device_id == device.id
    assert summary["capability_matrix"]["summary"]["supported"] > 0


@pytest.mark.asyncio
async def test_a_multi_channel_unit_is_recorded_as_a_recorder(db, tenant) -> None:
    """Kind drives pricing, so a 16-channel DVR must not be billed as one camera."""
    device, channels, _ = await OnboardingService(db).create_from_probe(
        org_id=tenant["org_id"],
        site_id=tenant["site_id"],
        ip="192.168.1.70",
        probe=probe_result(channels=16),
        username="admin",
        password="Str0ngCamPass!",
        display_name="Back Office DVR",
        purchased_brand=None,
        ports=None,
        edge_node_id=None,
        actor_id=None,
        ownership_affirmed=True,
    )

    assert device.kind == DeviceKind.NVR
    assert len(channels) == 16


@pytest.mark.asyncio
async def test_a_device_that_enumerates_nothing_still_gets_one_channel(db, tenant) -> None:
    """A camera that streams but refuses ONVIF enumeration is common; a device
    with zero channels can be neither viewed nor billed."""
    probe = probe_result()
    probe["channels"] = []

    _device, channels, _ = await OnboardingService(db).create_from_probe(
        org_id=tenant["org_id"],
        site_id=tenant["site_id"],
        ip="192.168.1.71",
        probe=probe,
        username="admin",
        password="Str0ngCamPass!",
        display_name=None,
        purchased_brand=None,
        ports=None,
        edge_node_id=None,
        actor_id=None,
        ownership_affirmed=True,
    )
    assert len(channels) == 1


@pytest.mark.asyncio
async def test_only_the_selected_channels_are_created(db, tenant) -> None:
    _device, channels, _ = await OnboardingService(db).create_from_probe(
        org_id=tenant["org_id"],
        site_id=tenant["site_id"],
        ip="192.168.1.72",
        probe=probe_result(channels=8),
        username="admin",
        password="Str0ngCamPass!",
        display_name=None,
        purchased_brand=None,
        ports=None,
        edge_node_id=None,
        actor_id=None,
        ownership_affirmed=True,
        channel_indexes=[0, 3],
    )
    assert sorted(c.channel_index for c in channels) == [0, 3]


# ------------------------------------------------------------- refusals
@pytest.mark.asyncio
async def test_onboarding_without_ownership_affirmation_is_refused(db, tenant) -> None:
    """Adopting cameras the customer has not authorised is the one mistake that
    ends a security company."""
    with pytest.raises(ValidationFailed):
        await OnboardingService(db).create_from_probe(
            org_id=tenant["org_id"],
            site_id=tenant["site_id"],
            ip="192.168.1.80",
            probe=probe_result(),
            username="admin",
            password="Str0ngCamPass!",
            display_name=None,
            purchased_brand=None,
            ports=None,
            edge_node_id=None,
            actor_id=None,
            ownership_affirmed=False,
        )

    rows = (
        (await db.execute(select(Device).where(Device.ip_address == "192.168.1.80")))
        .scalars()
        .all()
    )
    assert rows == [], "a refused onboarding must leave nothing behind"


@pytest.mark.asyncio
async def test_the_same_camera_cannot_be_onboarded_twice(db, tenant) -> None:
    svc = OnboardingService(db)
    common = dict(
        org_id=tenant["org_id"],
        site_id=tenant["site_id"],
        ip="192.168.1.90",
        probe=probe_result(),
        username="admin",
        password="Str0ngCamPass!",
        display_name=None,
        purchased_brand=None,
        ports=None,
        edge_node_id=None,
        actor_id=None,
        ownership_affirmed=True,
    )
    await svc.create_from_probe(**common)
    await db.flush()

    with pytest.raises(Conflict):
        await svc.create_from_probe(**common)


@pytest.mark.asyncio
async def test_selecting_channels_that_do_not_exist_is_rejected(db, tenant) -> None:
    with pytest.raises(ValidationFailed):
        await OnboardingService(db).create_from_probe(
            org_id=tenant["org_id"],
            site_id=tenant["site_id"],
            ip="192.168.1.91",
            probe=probe_result(channels=2),
            username="admin",
            password="Str0ngCamPass!",
            display_name=None,
            purchased_brand=None,
            ports=None,
            edge_node_id=None,
            actor_id=None,
            ownership_affirmed=True,
            channel_indexes=[42],
        )


# ---------------------------------------------------------- credentials
@pytest.mark.asyncio
async def test_the_password_is_encrypted_and_never_stored_in_clear(db, tenant) -> None:
    secret = "Str0ngCamPass!"

    device, _c, _s = await OnboardingService(db).create_from_probe(
        org_id=tenant["org_id"],
        site_id=tenant["site_id"],
        ip="192.168.1.100",
        probe=probe_result(),
        username="admin",
        password=secret,
        display_name=None,
        purchased_brand=None,
        ports=None,
        edge_node_id=None,
        actor_id=None,
        ownership_affirmed=True,
    )

    assert device.cred_ciphertext
    assert secret not in device.cred_ciphertext
    # Round-trips only under the owning tenant's derived key.
    assert credential_cipher.decrypt(device.cred_ciphertext, str(tenant["org_id"])) == secret
    with pytest.raises(Exception):
        credential_cipher.decrypt(device.cred_ciphertext, str(uuid.uuid4()))


@pytest.mark.asyncio
async def test_a_factory_default_password_is_flagged(db, tenant) -> None:
    device, _c, _s = await OnboardingService(db).create_from_probe(
        org_id=tenant["org_id"],
        site_id=tenant["site_id"],
        ip="192.168.1.101",
        probe=probe_result(),
        username="admin",
        password="admin",
        display_name=None,
        purchased_brand=None,
        ports=None,
        edge_node_id=None,
        actor_id=None,
        ownership_affirmed=True,
    )
    assert device.cred_is_weak is True


@pytest.mark.asyncio
async def test_no_audit_entry_can_carry_the_password(db, tenant) -> None:
    """Audit rows are widely readable; a leaked password there is a breach."""
    from app.models.compliance import AuditLog

    secret = "Str0ngCamPass!"
    await OnboardingService(db).create_from_probe(
        org_id=tenant["org_id"],
        site_id=tenant["site_id"],
        ip="192.168.1.102",
        probe=probe_result(),
        username="admin",
        password=secret,
        display_name=None,
        purchased_brand=None,
        ports=None,
        edge_node_id=None,
        actor_id=None,
        ownership_affirmed=True,
    )
    await db.flush()

    rows = (await db.execute(select(AuditLog))).scalars().all()
    assert rows
    for row in rows:
        assert secret not in str(row.meta or {})


# -------------------------------------------------------------- identity
@pytest.mark.asyncio
async def test_the_purchased_brand_survives_onboarding(db, tenant) -> None:
    """A Godrej-branded Hikvision must stay Godrej on the device record."""
    probe = probe_result()
    probe["identity"]["oem_lineage"] = "Hikvision"

    device, _c, summary = await OnboardingService(db).create_from_probe(
        org_id=tenant["org_id"],
        site_id=tenant["site_id"],
        ip="192.168.1.110",
        probe=probe,
        username="admin",
        password="Str0ngCamPass!",
        display_name=None,
        purchased_brand="Godrej",
        ports=None,
        edge_node_id=None,
        actor_id=None,
        ownership_affirmed=True,
    )

    assert device.brand_purchased == "Godrej"
    assert device.brand_detected == "Hikvision"
    assert device.manufacturer == "Godrej"
    # The adapter still follows the real hardware.
    assert device.adapter_id == "hikvision"
    assert summary["identity"]["oem_lineage"] == "Hikvision"


@pytest.mark.asyncio
async def test_capability_matrix_is_persisted_with_the_device(db, tenant) -> None:
    device, _c, _s = await OnboardingService(db).create_from_probe(
        org_id=tenant["org_id"],
        site_id=tenant["site_id"],
        ip="192.168.1.111",
        probe=probe_result(),
        username="admin",
        password="Str0ngCamPass!",
        display_name=None,
        purchased_brand=None,
        ports=None,
        edge_node_id=None,
        actor_id=None,
        ownership_affirmed=True,
    )

    matrix = device.caps_matrix
    assert matrix and matrix["features"]["live_stream"]["state"] == "supported"
    # Never probed, so it must not be claimed either way.
    assert matrix["features"]["playback"]["state"] == "unknown"
    # PTZ covers ptz_control and ptz_preset; only the former was refused, and
    # a partially probed feature must stay unknown rather than be condemned.
    assert matrix["features"]["ptz"]["state"] == "unknown"


@pytest.mark.asyncio
async def test_a_feature_refused_on_every_probe_is_marked_unsupported(db, tenant) -> None:
    probe = probe_result()
    probe["capabilities"]["probes"] += [{"capability": "ptz_preset", "supported": False}]

    device, _c, _s = await OnboardingService(db).create_from_probe(
        org_id=tenant["org_id"],
        site_id=tenant["site_id"],
        ip="192.168.1.113",
        probe=probe,
        username="admin",
        password="Str0ngCamPass!",
        display_name=None,
        purchased_brand=None,
        ports=None,
        edge_node_id=None,
        actor_id=None,
        ownership_affirmed=True,
    )
    assert device.caps_matrix["features"]["ptz"]["state"] == "unsupported"


@pytest.mark.asyncio
async def test_a_device_proving_nothing_is_onboarded_as_degraded(db, tenant) -> None:
    """Adopted, but the dashboard must not imply it is healthy."""
    device, _c, _s = await OnboardingService(db).create_from_probe(
        org_id=tenant["org_id"],
        site_id=tenant["site_id"],
        ip="192.168.1.112",
        probe=probe_result(effective=[]),
        username="admin",
        password="Str0ngCamPass!",
        display_name=None,
        purchased_brand=None,
        ports=None,
        edge_node_id=None,
        actor_id=None,
        ownership_affirmed=True,
    )
    assert device.state == DeviceState.DEGRADED


# --------------------------------------------------------------- billing
@pytest.mark.asyncio
async def test_onboarding_registers_the_channels_for_metering(db, tenant) -> None:
    """A channel that exists but is not metered is revenue lost silently."""
    device, channels, _ = await OnboardingService(db).create_from_probe(
        org_id=tenant["org_id"],
        site_id=tenant["site_id"],
        ip="192.168.1.120",
        probe=probe_result(channels=4),
        username="admin",
        password="Str0ngCamPass!",
        display_name=None,
        purchased_brand=None,
        ports=None,
        edge_node_id=None,
        actor_id=None,
        ownership_affirmed=True,
    )
    await db.flush()

    persisted = (
        (
            await db.execute(
                select(Channel).where(
                    Channel.device_id == device.id, Channel.deleted_at.is_(None)
                )
            )
        )
        .scalars()
        .all()
    )
    assert len(persisted) == len(channels) == 4
    assert all(c.site_id == tenant["site_id"] for c in persisted)


# ------------------------------------------------------------- re-probe
@pytest.mark.asyncio
async def test_a_re_probe_refreshes_capabilities_without_losing_identity(db, tenant) -> None:
    """Capabilities drift with firmware; identity must not drift with them."""
    svc = OnboardingService(db)
    device, _c, _s = await svc.create_from_probe(
        org_id=tenant["org_id"],
        site_id=tenant["site_id"],
        ip="192.168.1.130",
        probe=probe_result(),
        username="admin",
        password="Str0ngCamPass!",
        display_name=None,
        purchased_brand="Godrej",
        ports=None,
        edge_node_id=None,
        actor_id=None,
        ownership_affirmed=True,
    )
    await db.flush()

    later = probe_result(
        effective=["get_device_info", "get_stream_uri", "snapshot", "subscribe_events"]
    )
    later["identity"] = {}  # a re-probe that learned less
    await svc.record_probe(device, later)

    assert device.brand_purchased == "Godrej", "identity must survive a re-probe"
    assert "subscribe_events" in (device.caps_effective or [])
    assert device.caps_matrix["features"]["events"]["state"] == "supported"
