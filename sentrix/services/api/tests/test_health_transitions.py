"""Milestone 4 — device state over time, and who is allowed to change it.

``test_device_health`` covers what the health *view* reports at one instant.
This file covers the thing that instant cannot show: how state moves as the
clock advances and telemetry arrives, and the two defects found while
reviewing that path.

* Telemetry was accepted for any device in the same organisation, so a node
  compromised at one branch could write health history — including
  ``reachable: false`` — for cameras at a branch it cannot see.
* Telemetry moved *any* device to ACTIVE, so a decommissioned camera, or one
  still mid-onboarding, could be resurrected by a stale agent that had not
  caught up with the removal.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
import pytest_asyncio

from app.models.device import Device, EdgeNode
from app.models.enums import DeviceKind, DeviceState
from app.models.tenancy import Site
from app.services.device_health import (
    NODE_ONLINE_WINDOW,
    STALE_AFTER,
    DeviceHealthService,
)

NOW = datetime(2026, 8, 13, 12, 0, tzinfo=UTC)


@pytest_asyncio.fixture
async def tenant(client, registered, site, db):
    return {"org_id": uuid.UUID(site["org_id"]), "site_id": uuid.UUID(site["id"])}


async def make_node(db, tenant, *, heartbeat, name="Site Box", site_id=None) -> EdgeNode:
    node = EdgeNode(
        org_id=tenant["org_id"],
        site_id=site_id or tenant["site_id"],
        name=name,
        sku="E2",
        last_heartbeat_at=heartbeat,
        is_online=heartbeat is not None,
    )
    db.add(node)
    await db.flush()
    return node


async def make_device(
    db, tenant, *, state=DeviceState.ACTIVE, last_seen=None, node=None, site_id=None
) -> Device:
    device = Device(
        org_id=tenant["org_id"],
        site_id=site_id or tenant["site_id"],
        edge_node_id=node.id if node else None,
        display_name="Front Gate",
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


# ------------------------------------------------------ offline transition
@pytest.mark.asyncio
async def test_a_device_unseen_past_the_window_is_marked_offline(db, tenant) -> None:
    node = await make_node(db, tenant, heartbeat=NOW - timedelta(seconds=5))
    device = await make_device(
        db, tenant, node=node, last_seen=NOW - STALE_AFTER - timedelta(minutes=1)
    )

    changed = await DeviceHealthService(db).reconcile_device(device, now=NOW)

    assert changed == DeviceState.OFFLINE
    assert device.state == DeviceState.OFFLINE
    assert device.state_changed_at == NOW


@pytest.mark.asyncio
async def test_a_device_seen_within_the_window_is_left_alone(db, tenant) -> None:
    node = await make_node(db, tenant, heartbeat=NOW - timedelta(seconds=5))
    device = await make_device(
        db, tenant, node=node, last_seen=NOW - STALE_AFTER + timedelta(minutes=1)
    )

    assert await DeviceHealthService(db).reconcile_device(device, now=NOW) is None
    assert device.state == DeviceState.ACTIVE


@pytest.mark.asyncio
async def test_the_transition_happens_exactly_once(db, tenant) -> None:
    """A second sweep must not re-stamp state_changed_at and re-alert."""
    node = await make_node(db, tenant, heartbeat=NOW - timedelta(seconds=5))
    device = await make_device(
        db, tenant, node=node, last_seen=NOW - STALE_AFTER - timedelta(minutes=1)
    )
    svc = DeviceHealthService(db)

    assert await svc.reconcile_device(device, now=NOW) == DeviceState.OFFLINE
    stamped = device.state_changed_at

    later = NOW + timedelta(minutes=30)
    assert await svc.reconcile_device(device, now=later) is None
    assert device.state_changed_at == stamped


@pytest.mark.asyncio
async def test_a_quiet_edge_node_does_not_condemn_its_cameras(db, tenant) -> None:
    """A WAN blip must not fire sixteen false 'camera down' alerts."""
    node = await make_node(db, tenant, heartbeat=NOW - NODE_ONLINE_WINDOW - timedelta(minutes=5))
    device = await make_device(
        db, tenant, node=node, last_seen=NOW - STALE_AFTER - timedelta(hours=2)
    )

    assert await DeviceHealthService(db).reconcile_device(device, now=NOW) is None
    assert device.state == DeviceState.ACTIVE


@pytest.mark.asyncio
async def test_recovery_is_never_inferred_from_silence(db, tenant) -> None:
    """Ceasing to see failures is not evidence a camera came back."""
    node = await make_node(db, tenant, heartbeat=NOW - timedelta(seconds=5))
    device = await make_device(
        db,
        tenant,
        state=DeviceState.OFFLINE,
        node=node,
        last_seen=NOW - STALE_AFTER - timedelta(hours=1),
    )

    assert await DeviceHealthService(db).reconcile_device(device, now=NOW) is None
    assert device.state == DeviceState.OFFLINE


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "state",
    [
        DeviceState.DECOMMISSIONED,
        DeviceState.DISCOVERED,
        DeviceState.CLAIMED,
        DeviceState.AUTHENTICATING,
        DeviceState.CONFIGURING,
    ],
)
async def test_devices_not_yet_in_service_are_never_marked_offline(db, tenant, state) -> None:
    node = await make_node(db, tenant, heartbeat=NOW - timedelta(seconds=5))
    device = await make_device(db, tenant, state=state, node=node, last_seen=None)

    assert await DeviceHealthService(db).reconcile_device(device, now=NOW) is None
    assert device.state == state


@pytest.mark.asyncio
async def test_a_degraded_device_can_still_fall_offline(db, tenant) -> None:
    node = await make_node(db, tenant, heartbeat=NOW - timedelta(seconds=5))
    device = await make_device(
        db,
        tenant,
        state=DeviceState.DEGRADED,
        node=node,
        last_seen=NOW - STALE_AFTER - timedelta(minutes=1),
    )

    assert await DeviceHealthService(db).reconcile_device(device, now=NOW) == DeviceState.OFFLINE


@pytest.mark.asyncio
async def test_a_device_never_seen_and_never_observed_goes_offline(db, tenant) -> None:
    """An onboarded camera that never produced a single observation."""
    node = await make_node(db, tenant, heartbeat=NOW - timedelta(seconds=5))
    device = await make_device(db, tenant, node=node, last_seen=None)

    assert await DeviceHealthService(db).reconcile_device(device, now=NOW) == DeviceState.OFFLINE


# ------------------------------------------------------------ site sweep
@pytest.mark.asyncio
async def test_a_site_sweep_tallies_only_what_it_changed(db, tenant) -> None:
    node = await make_node(db, tenant, heartbeat=NOW - timedelta(seconds=5))
    await make_device(db, tenant, node=node, last_seen=NOW - timedelta(minutes=1))
    await make_device(
        db, tenant, node=node, last_seen=NOW - STALE_AFTER - timedelta(minutes=1)
    )
    await make_device(db, tenant, state=DeviceState.DECOMMISSIONED, node=node, last_seen=None)

    tally = await DeviceHealthService(db).reconcile_site(tenant["site_id"], now=NOW)

    assert tally["examined"] == 3
    assert tally["marked_offline"] == 1


@pytest.mark.asyncio
async def test_a_soft_deleted_device_is_not_examined(db, tenant) -> None:
    node = await make_node(db, tenant, heartbeat=NOW - timedelta(seconds=5))
    device = await make_device(
        db, tenant, node=node, last_seen=NOW - STALE_AFTER - timedelta(hours=1)
    )
    device.deleted_at = NOW - timedelta(days=1)
    await db.flush()

    tally = await DeviceHealthService(db).reconcile_site(tenant["site_id"], now=NOW)

    assert tally["examined"] == 0


@pytest.mark.asyncio
async def test_the_sweep_is_idempotent_across_worker_restarts(db, tenant) -> None:
    """Re-running the cycle must not keep re-transitioning the same rows."""
    node = await make_node(db, tenant, heartbeat=NOW - timedelta(seconds=5))
    await make_device(
        db, tenant, node=node, last_seen=NOW - STALE_AFTER - timedelta(minutes=1)
    )
    svc = DeviceHealthService(db)

    first = await svc.reconcile_site(tenant["site_id"], now=NOW)
    second = await svc.reconcile_site(tenant["site_id"], now=NOW + timedelta(minutes=5))

    assert first["marked_offline"] == 1
    assert second["marked_offline"] == 0


# --------------------------------------------------- telemetry ingest guard
@pytest.mark.asyncio
async def test_telemetry_cannot_be_written_for_another_sites_device(
    client, db, tenant, registered
) -> None:
    """IDOR: a node must not touch cameras outside its own site."""
    other_site = Site(
        org_id=tenant["org_id"], name="Branch Two", timezone="Asia/Kolkata", address="Salem"
    )
    db.add(other_site)
    await db.flush()

    victim = await make_device(db, tenant, site_id=other_site.id)
    attacker = await make_node(db, tenant, heartbeat=NOW, name="Branch One Box")
    await db.commit()

    token = _node_token(attacker)
    r = await client.post(
        "/api/v1/edge/telemetry",
        headers={"Authorization": f"Bearer {token}"},
        json={
            "device_id": str(victim.id),
            "points": [{"ts": NOW.isoformat(), "reachable": False}],
        },
    )

    assert r.status_code == 404, r.text
    await db.refresh(victim)
    assert victim.state == DeviceState.ACTIVE, "a foreign node must not force a camera offline"


@pytest.mark.asyncio
async def test_telemetry_cannot_resurrect_a_decommissioned_device(
    client, db, tenant, registered
) -> None:
    node = await make_node(db, tenant, heartbeat=NOW)
    device = await make_device(db, tenant, state=DeviceState.DECOMMISSIONED, node=node)
    await db.commit()

    r = await client.post(
        "/api/v1/edge/telemetry",
        headers={"Authorization": f"Bearer {_node_token(node)}"},
        json={
            "device_id": str(device.id),
            "points": [{"ts": NOW.isoformat(), "reachable": True}],
        },
    )

    assert r.status_code == 202, r.text
    await db.refresh(device)
    assert device.state == DeviceState.DECOMMISSIONED


@pytest.mark.asyncio
async def test_telemetry_without_a_reachability_verdict_does_not_move_state(
    client, db, tenant, registered
) -> None:
    """Image-quality samples say nothing about whether the camera is up.

    A healthy camera reporting only a blur score must not be declared OFFLINE
    merely because ``reachable`` was absent from the payload.
    """
    node = await make_node(db, tenant, heartbeat=NOW)
    device = await make_device(db, tenant, state=DeviceState.ACTIVE, node=node)
    await db.commit()

    r = await client.post(
        "/api/v1/edge/telemetry",
        headers={"Authorization": f"Bearer {_node_token(node)}"},
        json={
            "device_id": str(device.id),
            "points": [{"ts": NOW.isoformat(), "blur_score": 0.2}],
        },
    )

    assert r.status_code == 202, r.text
    await db.refresh(device)
    assert device.state == DeviceState.ACTIVE


@pytest.mark.asyncio
async def test_real_reachable_telemetry_still_brings_a_device_back(
    client, db, tenant, registered
) -> None:
    """The guards must not break legitimate recovery."""
    node = await make_node(db, tenant, heartbeat=NOW)
    device = await make_device(db, tenant, state=DeviceState.OFFLINE, node=node)
    await db.commit()

    r = await client.post(
        "/api/v1/edge/telemetry",
        headers={"Authorization": f"Bearer {_node_token(node)}"},
        json={
            "device_id": str(device.id),
            "points": [{"ts": NOW.isoformat(), "reachable": True, "rtt_ms": 12.0}],
        },
    )

    assert r.status_code == 202, r.text
    await db.refresh(device)
    assert device.state == DeviceState.ACTIVE


def _node_token(node: EdgeNode) -> str:
    """Mint a node token exactly the way ``POST /edge/nodes/{id}/enrol`` does."""
    from datetime import timedelta as _td

    from jose import jwt as _jwt

    from app.core.config import settings
    from app.core.security import create_token

    token = create_token(
        str(node.id),
        "access",
        org_id=str(node.org_id),
        roles=["edge_node"],
        scopes=["edge:sync"],
        expires_delta=_td(days=90),
    )
    claims = _jwt.get_unverified_claims(token)
    claims["kind"] = "edge_node"
    return _jwt.encode(claims, settings.SECRET_KEY, algorithm=settings.JWT_ALGORITHM)
