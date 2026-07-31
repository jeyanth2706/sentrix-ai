"""Tests for edge-node lifecycle and media access control."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from httpx import AsyncClient

pytestmark = pytest.mark.asyncio


# --------------------------------------------------------------- edge nodes
async def test_provision_returns_qr_payload(
    client: AsyncClient, registered: dict, site: dict
) -> None:
    r = await client.post(
        "/api/v1/edge/nodes",
        headers=registered["headers"],
        json={"site_id": site["id"], "name": "Server Room E2", "sku": "E2"},
    )
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["enrollment_token"].startswith("enr_")
    # Three-tap installer provisioning depends on this being scannable.
    assert body["qr_payload"].startswith("sentrix://enroll?")
    assert body["node_id"] in body["qr_payload"]


async def test_enrollment_is_single_use(client: AsyncClient, registered: dict, site: dict) -> None:
    """A leaked QR code must not let a second appliance impersonate the first."""
    enrol = (
        await client.post(
            "/api/v1/edge/nodes",
            headers=registered["headers"],
            json={"site_id": site["id"], "name": "E2", "sku": "E2"},
        )
    ).json()

    first = await client.post(
        "/api/v1/edge/enroll",
        params={
            "node_id": enrol["node_id"],
            "enrollment_token": enrol["enrollment_token"],
        },
    )
    assert first.status_code == 200, first.text
    assert first.json()["node_token"]

    replay = await client.post(
        "/api/v1/edge/enroll",
        params={
            "node_id": enrol["node_id"],
            "enrollment_token": enrol["enrollment_token"],
        },
    )
    assert replay.status_code == 409
    assert "already been enrolled" in replay.json()["detail"]


async def test_enrollment_rejects_bad_token(
    client: AsyncClient, registered: dict, site: dict
) -> None:
    enrol = (
        await client.post(
            "/api/v1/edge/nodes",
            headers=registered["headers"],
            json={"site_id": site["id"], "name": "E2", "sku": "E2"},
        )
    ).json()
    r = await client.post(
        "/api/v1/edge/enroll",
        params={"node_id": enrol["node_id"], "enrollment_token": "enr_wrong"},
    )
    assert r.status_code == 401


async def _enrolled_node(client: AsyncClient, headers: dict, site_id: str) -> str:
    enrol = (
        await client.post(
            "/api/v1/edge/nodes",
            headers=headers,
            json={"site_id": site_id, "name": "E2", "sku": "E2"},
        )
    ).json()
    token = (
        await client.post(
            "/api/v1/edge/enroll",
            params={
                "node_id": enrol["node_id"],
                "enrollment_token": enrol["enrollment_token"],
            },
        )
    ).json()["node_token"]
    return token


async def test_heartbeat_returns_backpressure_commands(
    client: AsyncClient, registered: dict, site: dict
) -> None:
    """A deep queue, over-capacity channels and heat must each produce a
    corrective command — the node cannot self-diagnose those."""
    token = await _enrolled_node(client, registered["headers"], site["id"])
    r = await client.post(
        "/api/v1/edge/heartbeat",
        headers={"Authorization": f"Bearer {token}"},
        json={
            "agent_version": "1.0.0",
            "queue_depth": 9000,
            "ai_channels_active": 40,
            "temperature_c": 82.0,
        },
    )
    assert r.status_code == 200, r.text
    commands = {c["command"] for c in r.json()["commands"]}
    assert "throttle_upload" in commands
    assert "reduce_analysis_fps" in commands
    assert "thermal_throttle" in commands


async def test_healthy_heartbeat_issues_no_commands(
    client: AsyncClient, registered: dict, site: dict
) -> None:
    token = await _enrolled_node(client, registered["headers"], site["id"])
    r = await client.post(
        "/api/v1/edge/heartbeat",
        headers={"Authorization": f"Bearer {token}"},
        json={"agent_version": "1.0.0", "queue_depth": 3, "ai_channels_active": 5},
    )
    assert r.status_code == 200
    assert r.json()["commands"] == []


async def test_node_token_cannot_reach_user_endpoints(
    client: AsyncClient, registered: dict, site: dict
) -> None:
    """Privilege separation: an appliance token must not read the estate."""
    token = await _enrolled_node(client, registered["headers"], site["id"])
    r = await client.get("/api/v1/sites", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code in (401, 403)


async def test_user_token_cannot_act_as_node(
    client: AsyncClient, registered: dict, site: dict
) -> None:
    await _enrolled_node(client, registered["headers"], site["id"])
    r = await client.post(
        "/api/v1/edge/heartbeat",
        headers=registered["headers"],
        json={"agent_version": "1.0.0"},
    )
    assert r.status_code == 401
    assert "not an edge node token" in r.json()["detail"]


async def test_edge_config_includes_privacy_masks(
    client: AsyncClient, registered: dict, site: dict
) -> None:
    """Masks are enforced at ingest, so they must reach the node."""
    token = await _enrolled_node(client, registered["headers"], site["id"])
    r = await client.get("/api/v1/edge/config", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 200
    body = r.json()
    assert "channels" in body
    assert body["upload"]["max_fraction_of_link"] == 0.30
    for ch in body["channels"]:
        assert "privacy_masks" in ch


async def test_list_and_decommission_node(
    client: AsyncClient, registered: dict, site: dict
) -> None:
    h = registered["headers"]
    enrol = (
        await client.post(
            "/api/v1/edge/nodes",
            headers=h,
            json={"site_id": site["id"], "name": "Disposable", "sku": "E1"},
        )
    ).json()

    listing = (await client.get("/api/v1/edge/nodes", headers=h)).json()
    assert any(n["id"] == enrol["node_id"] for n in listing)
    # E1 capacity comes from the certified SKU table, not user input.
    node = next(n for n in listing if n["id"] == enrol["node_id"])
    assert node["ai_channel_capacity"] == 12

    r = await client.delete(f"/api/v1/edge/nodes/{enrol['node_id']}", headers=h)
    assert r.status_code == 200


# -------------------------------------------------------------------- media
async def test_live_token_denies_unknown_channel(client: AsyncClient, registered: dict) -> None:
    r = await client.post(
        "/api/v1/media/live-token",
        headers=registered["headers"],
        json={"channel_id": str(uuid.uuid4()), "quality": "sub"},
    )
    assert r.status_code == 404


async def test_playback_rejects_inverted_range(
    client: AsyncClient, registered: dict, site: dict
) -> None:
    # Create a device so a channel exists to address.
    dev = await client.post(
        "/api/v1/devices",
        headers=registered["headers"],
        json={
            "site_id": site["id"],
            "display_name": "Cam",
            "ip_address": "192.168.9.9",
            "manufacturer": "CP Plus",
            "ownership_affirmed": True,
        },
    )
    assert dev.status_code == 201
    channels = (await client.get("/api/v1/channels", headers=registered["headers"])).json()["data"]
    if not channels:
        pytest.skip("no channel auto-created for a manually added device")

    now = datetime.now(UTC)
    r = await client.post(
        "/api/v1/media/playback",
        headers=registered["headers"],
        json={
            "channel_id": channels[0]["id"],
            "from": now.isoformat(),
            "to": (now - timedelta(hours=1)).isoformat(),
        },
    )
    assert r.status_code == 422


async def test_export_requires_a_purpose(client: AsyncClient, registered: dict) -> None:
    """Every export is audited, and an audit entry without a purpose is
    useless six months later."""
    now = datetime.now(UTC)
    r = await client.post(
        "/api/v1/media/export",
        headers=registered["headers"],
        json={
            "channel_id": str(uuid.uuid4()),
            "from": (now - timedelta(hours=1)).isoformat(),
            "to": now.isoformat(),
        },
    )
    assert r.status_code == 422


async def test_media_listing_reports_storage(client: AsyncClient, registered: dict) -> None:
    r = await client.get("/api/v1/media/objects", headers=registered["headers"])
    assert r.status_code == 200
    body = r.json()
    assert "total_gb" in body
    assert body["count"] == len(body["data"])
