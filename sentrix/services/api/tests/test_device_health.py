"""Device health — honest state, and honest absence of state.

Two failure modes are being guarded against here, and they are both about
lying to an operator rather than about crashing:

1. A green ACTIVE badge next to "last seen 6 days ago", because nothing ever
   reconciled a device whose observer went quiet.
2. A metric the hardware never reported rendering as ``0`` — "0 ms latency"
   and "no latency data" look identical on a dashboard and mean the opposite
   things.

The service is exercised directly, against real rows, with no health data
invented by the test beyond what an edge node would genuinely have stored.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
import pytest_asyncio

from app.models.device import Channel, Device, DeviceTelemetry, EdgeNode
from app.models.enums import DeviceKind, DeviceState
from app.services.device_health import STALE_AFTER, DeviceHealthService

NOW = datetime(2026, 8, 13, 12, 0, tzinfo=UTC)


@pytest_asyncio.fixture
async def tenant(client, registered, site, db):
    return {"org_id": uuid.UUID(site["org_id"]), "site_id": uuid.UUID(site["id"])}


async def make_device(
    db,
    tenant,
    *,
    state: str = DeviceState.ACTIVE,
    last_seen: datetime | None = None,
    node: EdgeNode | None = None,
    name: str = "Front Gate",
) -> Device:
    device = Device(
        org_id=tenant["org_id"],
        site_id=tenant["site_id"],
        edge_node_id=node.id if node else None,
        display_name=name,
        kind=DeviceKind.IP_CAMERA,
        ip_address="192.168.1.64",
        manufacturer="Hikvision",
        adapter_id="hikvision",
        state=state,
        last_seen_at=last_seen,
    )
    db.add(device)
    await db.flush()
    return device


async def make_node(db, tenant, *, heartbeat: datetime | None, name: str = "Site NVR Box"):
    node = EdgeNode(
        org_id=tenant["org_id"],
        site_id=tenant["site_id"],
        name=name,
        sku="E2",
        last_heartbeat_at=heartbeat,
        is_online=heartbeat is not None,
    )
    db.add(node)
    await db.flush()
    return node


async def add_telemetry(db, tenant, device, *, ts, **fields):
    row = DeviceTelemetry(
        ts=ts,
        org_id=tenant["org_id"],
        site_id=tenant["site_id"],
        device_id=device.id,
        **fields,
    )
    db.add(row)
    await db.flush()
    return row


async def add_channel(db, tenant, device, index: int, *, stream: bool = True):
    ch = Channel(
        org_id=tenant["org_id"],
        site_id=tenant["site_id"],
        device_id=device.id,
        channel_index=index,
        display_name=f"Channel {index + 1}",
        main_stream={"uri": f"rtsp://192.168.1.64:554/ch{index}"} if stream else None,
    )
    db.add(ch)
    await db.flush()
    return ch


# ------------------------------------------------------------ reachability
@pytest.mark.asyncio
async def test_recent_reachable_telemetry_reports_online(db, tenant) -> None:
    node = await make_node(db, tenant, heartbeat=NOW - timedelta(seconds=10))
    device = await make_device(db, tenant, node=node, last_seen=NOW - timedelta(minutes=1))
    await add_telemetry(db, tenant, device, ts=NOW - timedelta(minutes=1), reachable=True)

    health = await DeviceHealthService(db).for_device(device, now=NOW)

    assert health.online is True
    assert health.metrics["reachability"].state == "ok"


@pytest.mark.asyncio
async def test_recent_unreachable_telemetry_reports_offline(db, tenant) -> None:
    node = await make_node(db, tenant, heartbeat=NOW - timedelta(seconds=10))
    device = await make_device(db, tenant, node=node, last_seen=NOW - timedelta(hours=2))
    await add_telemetry(db, tenant, device, ts=NOW - timedelta(minutes=1), reachable=False)

    health = await DeviceHealthService(db).for_device(device, now=NOW)

    assert health.online is False
    assert health.metrics["reachability"].state == "bad"


@pytest.mark.asyncio
async def test_stale_telemetry_is_unknown_not_offline(db, tenant) -> None:
    """Old data is not evidence of failure — it is absence of evidence."""
    node = await make_node(db, tenant, heartbeat=NOW - timedelta(seconds=10))
    device = await make_device(db, tenant, node=node, last_seen=NOW - timedelta(hours=6))
    await add_telemetry(db, tenant, device, ts=NOW - timedelta(hours=6), reachable=True)

    health = await DeviceHealthService(db).for_device(device, now=NOW)

    assert health.online is None, "stale telemetry must not be reported as a live verdict"
    assert health.metrics["reachability"].state == "unknown"


@pytest.mark.asyncio
async def test_offline_edge_node_makes_device_state_unknown_not_failed(db, tenant) -> None:
    """The appliance being quiet says nothing about the camera."""
    node = await make_node(db, tenant, heartbeat=NOW - timedelta(hours=1))
    device = await make_device(db, tenant, node=node, last_seen=NOW - timedelta(minutes=2))
    await add_telemetry(db, tenant, device, ts=NOW - timedelta(minutes=2), reachable=True)

    health = await DeviceHealthService(db).for_device(device, now=NOW)

    assert health.online is None
    assert "not checked in" in (health.metrics["reachability"].detail or "")
    assert health.metrics["monitored_by"].state == "warn"


@pytest.mark.asyncio
async def test_device_with_no_edge_node_says_it_cannot_be_monitored(db, tenant) -> None:
    device = await make_device(db, tenant, node=None, last_seen=None)

    health = await DeviceHealthService(db).for_device(device, now=NOW)

    assert health.metrics["monitored_by"].state == "unknown"
    assert any("edge node" in n for n in health.notes)


@pytest.mark.asyncio
async def test_device_never_seen_reports_unknown(db, tenant) -> None:
    node = await make_node(db, tenant, heartbeat=NOW)
    device = await make_device(db, tenant, node=node, last_seen=None)

    health = await DeviceHealthService(db).for_device(device, now=NOW)

    assert health.online is None
    assert health.last_seen_at is None


# ------------------------------------------------- unknown is never invented
@pytest.mark.asyncio
async def test_unreported_metrics_read_unknown_not_zero(db, tenant) -> None:
    """The whole point: absent readings must not look like perfect health."""
    node = await make_node(db, tenant, heartbeat=NOW)
    device = await make_device(db, tenant, node=node, last_seen=NOW)
    # A reachability-only sample, exactly like a basic IP camera produces.
    await add_telemetry(db, tenant, device, ts=NOW, reachable=True)

    health = await DeviceHealthService(db).for_device(device, now=NOW)

    for key in ("latency", "packet_loss", "storage", "recording"):
        metric = health.metrics[key]
        assert metric.state == "unknown", f"{key} was not measured and must read unknown"
        assert metric.value is None, f"{key} must not be given a fabricated value"
        assert metric.detail, f"{key} must explain why there is no reading"


@pytest.mark.asyncio
async def test_reported_metrics_are_graded_from_the_real_reading(db, tenant) -> None:
    node = await make_node(db, tenant, heartbeat=NOW)
    device = await make_device(db, tenant, node=node, last_seen=NOW)
    await add_telemetry(
        db, tenant, device, ts=NOW,
        reachable=True, rtt_ms=42.0, packet_loss_pct=0.2, disk_used_pct=95.0, recording_ok=True,
    )

    health = await DeviceHealthService(db).for_device(device, now=NOW)

    assert health.metrics["latency"].state == "ok"
    assert health.metrics["latency"].value == 42.0
    assert health.metrics["packet_loss"].state == "ok"
    assert health.metrics["storage"].state == "bad", "95% full is a real problem"
    assert health.metrics["recording"].state == "ok"


@pytest.mark.asyncio
async def test_recording_failure_is_reported_as_bad_not_unknown(db, tenant) -> None:
    node = await make_node(db, tenant, heartbeat=NOW)
    device = await make_device(db, tenant, node=node, last_seen=NOW)
    await add_telemetry(db, tenant, device, ts=NOW, reachable=True, recording_ok=False)

    health = await DeviceHealthService(db).for_device(device, now=NOW)
    assert health.metrics["recording"].state == "bad"


# ------------------------------------------------------------- channels
@pytest.mark.asyncio
async def test_channel_availability_counts_real_channels(db, tenant) -> None:
    node = await make_node(db, tenant, heartbeat=NOW)
    device = await make_device(db, tenant, node=node, last_seen=NOW)
    for i in range(4):
        await add_channel(db, tenant, device, i, stream=i < 3)

    health = await DeviceHealthService(db).for_device(device, now=NOW)

    assert health.channels_total == 4
    assert health.channels_with_stream == 3
    assert health.metrics["channels"].state == "warn"
    assert "1 of 4" in (health.metrics["channels"].detail or "")


@pytest.mark.asyncio
async def test_device_with_no_channels_is_unknown_not_healthy(db, tenant) -> None:
    node = await make_node(db, tenant, heartbeat=NOW)
    device = await make_device(db, tenant, node=node, last_seen=NOW)

    health = await DeviceHealthService(db).for_device(device, now=NOW)
    assert health.metrics["channels"].state == "unknown"


# ------------------------------------------------------------ reconciliation
@pytest.mark.asyncio
async def test_stale_device_under_a_live_node_is_marked_offline(db, tenant) -> None:
    """The gap this worker closes: nothing ever aged a device out of ACTIVE."""
    node = await make_node(db, tenant, heartbeat=NOW - timedelta(seconds=5))
    device = await make_device(
        db, tenant, node=node, state=DeviceState.ACTIVE, last_seen=NOW - timedelta(hours=3)
    )

    changed = await DeviceHealthService(db).reconcile_device(device, now=NOW)

    assert changed == DeviceState.OFFLINE
    assert device.state == DeviceState.OFFLINE
    assert device.state_changed_at == NOW


@pytest.mark.asyncio
async def test_recently_seen_device_is_left_alone(db, tenant) -> None:
    node = await make_node(db, tenant, heartbeat=NOW)
    device = await make_device(
        db, tenant, node=node, state=DeviceState.ACTIVE, last_seen=NOW - timedelta(minutes=1)
    )

    assert await DeviceHealthService(db).reconcile_device(device, now=NOW) is None
    assert device.state == DeviceState.ACTIVE


@pytest.mark.asyncio
async def test_offline_edge_node_does_not_mark_its_cameras_offline(db, tenant) -> None:
    """Otherwise one WAN blip fires a false 'camera down' for every camera."""
    node = await make_node(db, tenant, heartbeat=NOW - timedelta(hours=2))
    device = await make_device(
        db, tenant, node=node, state=DeviceState.ACTIVE, last_seen=NOW - timedelta(hours=2)
    )

    assert await DeviceHealthService(db).reconcile_device(device, now=NOW) is None
    assert device.state == DeviceState.ACTIVE


@pytest.mark.asyncio
async def test_decommissioned_device_is_never_resurrected_or_re_flagged(db, tenant) -> None:
    node = await make_node(db, tenant, heartbeat=NOW)
    device = await make_device(
        db, tenant, node=node, state=DeviceState.DECOMMISSIONED, last_seen=None
    )

    assert await DeviceHealthService(db).reconcile_device(device, now=NOW) is None
    assert device.state == DeviceState.DECOMMISSIONED


@pytest.mark.asyncio
async def test_device_still_being_onboarded_is_not_marked_offline(db, tenant) -> None:
    node = await make_node(db, tenant, heartbeat=NOW)
    device = await make_device(
        db, tenant, node=node, state=DeviceState.CONFIGURING, last_seen=None
    )

    assert await DeviceHealthService(db).reconcile_device(device, now=NOW) is None
    assert device.state == DeviceState.CONFIGURING


@pytest.mark.asyncio
async def test_reconcile_is_idempotent(db, tenant) -> None:
    node = await make_node(db, tenant, heartbeat=NOW)
    device = await make_device(
        db, tenant, node=node, state=DeviceState.ACTIVE, last_seen=NOW - timedelta(hours=3)
    )
    svc = DeviceHealthService(db)

    assert await svc.reconcile_device(device, now=NOW) == DeviceState.OFFLINE
    assert await svc.reconcile_device(device, now=NOW) is None, "must not re-flag every cycle"


@pytest.mark.asyncio
async def test_reconcile_never_brings_a_device_back_online_on_its_own(db, tenant) -> None:
    """Recovery needs a real observation, not the absence of new failures."""
    node = await make_node(db, tenant, heartbeat=NOW)
    device = await make_device(
        db, tenant, node=node, state=DeviceState.OFFLINE, last_seen=NOW - timedelta(seconds=5)
    )

    assert await DeviceHealthService(db).reconcile_device(device, now=NOW) is None
    assert device.state == DeviceState.OFFLINE


@pytest.mark.asyncio
async def test_reconcile_site_tallies_only_what_changed(db, tenant) -> None:
    node = await make_node(db, tenant, heartbeat=NOW)
    await make_device(
        db, tenant, node=node, state=DeviceState.ACTIVE,
        last_seen=NOW - timedelta(hours=3), name="Stale One",
    )
    await make_device(
        db, tenant, node=node, state=DeviceState.ACTIVE,
        last_seen=NOW - timedelta(minutes=1), name="Fresh One",
    )

    tally = await DeviceHealthService(db).reconcile_site(tenant["site_id"], now=NOW)

    assert tally == {"examined": 2, "marked_offline": 1}


@pytest.mark.asyncio
async def test_stale_window_boundary_is_not_flapping(db, tenant) -> None:
    """A device one second inside the window must stay ACTIVE."""
    node = await make_node(db, tenant, heartbeat=NOW)
    device = await make_device(
        db, tenant, node=node, state=DeviceState.ACTIVE,
        last_seen=NOW - STALE_AFTER + timedelta(seconds=1),
    )
    assert await DeviceHealthService(db).reconcile_device(device, now=NOW) is None


# ------------------------------------------------------------------- API
@pytest.mark.asyncio
async def test_health_endpoint_returns_the_matrix(client, registered, site, db) -> None:
    tenant = {"org_id": uuid.UUID(site["org_id"]), "site_id": uuid.UUID(site["id"])}
    device = await make_device(db, tenant, last_seen=None)
    await db.commit()

    r = await client.get(
        f"/api/v1/devices/{device.id}/health", headers=registered["headers"]
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["device_id"] == str(device.id)
    assert body["online"] is None, "unknown must serialise as null, never as false"
    assert body["metrics"]["latency"]["state"] == "unknown"


@pytest.mark.asyncio
async def test_health_endpoint_is_tenant_scoped(client, registered, site, db) -> None:
    """Another tenant's device must be indistinguishable from a missing one."""
    tenant = {"org_id": uuid.uuid4(), "site_id": uuid.UUID(site["id"])}
    foreign = await make_device(db, tenant, last_seen=None, name="Other Tenant Camera")
    await db.commit()

    r = await client.get(
        f"/api/v1/devices/{foreign.id}/health", headers=registered["headers"]
    )
    assert r.status_code == 404
