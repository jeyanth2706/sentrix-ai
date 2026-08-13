"""The installer surface the web UI consumes, end to end over HTTP.

These tests exist because the installer screens are only as trustworthy as
the contract underneath them. Each one pins a behaviour the UI depends on and
would silently misrepresent if it changed:

* discovery jobs are tenant-scoped, so one dealer cannot enumerate another's
  camera estate by holding a job UUID;
* an unknown capability is served as ``unknown``, never as ``unsupported``;
* nothing claims a device is connected unless the edge actually said so;
* onboarding refuses duplicates, refuses unaffirmed ownership, and goes
  through the shared onboarding service rather than a second creation path;
* credentials never appear in a response body.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
import pytest_asyncio
from sqlalchemy import select

from app.models.device import Device, EdgeNode
from app.models.enums import DeviceKind, DeviceState
from app.models.tenancy import Membership
from app.services.discovery import DiscoveryJobService, DiscoverySource

PASSWORD = "Sup3rSecret!Camera"


@pytest_asyncio.fixture
async def tenant(client, registered, site):
    return {
        "headers": registered["headers"],
        "org_id": uuid.UUID(site["org_id"]),
        "site_id": uuid.UUID(site["id"]),
        "site": site,
    }


async def second_tenant(client) -> dict:
    """A completely separate organisation, created through the real flow."""
    suffix = uuid.uuid4().hex[:6]
    payload = {
        "full_name": "Rakesh Sharma",
        "email": f"rakesh.{suffix}@sharmaelectronics.in",
        "phone": f"+9199{uuid.uuid4().int % 100000000:08d}",
        "password": "AnotherStrong2026!",
        "organization_name": f"Sharma Electronics {suffix}",
        "vertical": "retail",
    }
    r = await client.post("/api/v1/auth/register", json=payload)
    assert r.status_code == 201, r.text
    tokens = r.json()
    headers = {"Authorization": f"Bearer {tokens['access_token']}"}
    sites = (await client.get("/api/v1/sites", headers=headers)).json()["data"]
    return {"headers": headers, "site": sites[0], "site_id": uuid.UUID(sites[0]["id"])}


# ------------------------------------------------------- discovery: the job
@pytest.mark.asyncio
async def test_starting_a_scan_without_an_edge_node_explains_why(client, tenant) -> None:
    """A site with no appliance cannot be scanned — and must say so clearly."""
    r = await client.post(
        f"/api/v1/sites/{tenant['site_id']}/edge-discovery",
        json={"ownership_affirmed": True},
        headers=tenant["headers"],
    )
    assert r.status_code in (400, 404, 409, 422, 503), r.text
    problem = r.json()
    # The UI renders detail + hints. An empty detail would force it back to a
    # generic "Something went wrong", which is exactly what we are avoiding.
    assert problem.get("detail"), "the API must give the installer a real reason"


@pytest.mark.asyncio
async def test_scan_requires_ownership_affirmation(client, tenant) -> None:
    r = await client.post(
        f"/api/v1/sites/{tenant['site_id']}/edge-discovery",
        json={"ownership_affirmed": False},
        headers=tenant["headers"],
    )
    assert r.status_code == 422


@pytest.mark.asyncio
async def test_discovery_job_of_another_tenant_is_not_found(client, tenant) -> None:
    """Holding a valid job UUID from another org must reveal nothing."""
    other = await second_tenant(client)
    jobs = DiscoveryJobService()
    foreign = await jobs.create(
        org_id=uuid.uuid4(),
        site_id=other["site_id"],
        source=DiscoverySource.EDGE,
    )
    await jobs.complete(
        foreign["job_id"],
        found=[{"ip": "10.1.1.5", "mac": "AA:BB:CC:00:11:22", "confidence": 0.95}],
    )

    r = await client.get(
        f"/api/v1/discovery/{foreign['job_id']}", headers=tenant["headers"]
    )
    assert r.status_code == 404
    assert "10.1.1.5" not in r.text, "another tenant's camera address leaked"


@pytest.mark.asyncio
async def test_job_listing_is_scoped_to_the_callers_site(client, tenant) -> None:
    other = await second_tenant(client)
    r = await client.get(
        f"/api/v1/sites/{other['site_id']}/discovery-jobs", headers=tenant["headers"]
    )
    assert r.status_code in (403, 404)


@pytest.mark.asyncio
async def test_a_queued_job_is_visible_to_its_owner_with_a_status(client, tenant) -> None:
    """The UI polls this shape; queued/running/completed must be reportable."""
    jobs = DiscoveryJobService()
    job = await jobs.create(
        org_id=tenant["org_id"], site_id=tenant["site_id"], source=DiscoverySource.EDGE
    )
    r = await client.get(f"/api/v1/discovery/{job['job_id']}", headers=tenant["headers"])
    assert r.status_code == 200
    body = r.json()
    assert body["status"] in {"queued", "running", "completed", "failed", "cancelled"}
    assert body["found"] == []


# --------------------------------------------------- credentials & connect
@pytest.mark.asyncio
async def test_credential_check_without_an_edge_node_is_refused_not_faked(
    client, tenant
) -> None:
    """Never report a camera as verified when nothing could reach it."""
    r = await client.post(
        "/api/v1/devices/verify-credentials",
        json={
            "site_id": str(tenant["site_id"]),
            "ip_address": "192.168.1.64",
            "credentials": {"username": "admin", "password": PASSWORD},
        },
        headers=tenant["headers"],
    )
    assert r.status_code != 200 or r.json()["verified"] is False
    assert PASSWORD not in r.text, "the password must never come back in a response"


@pytest.mark.asyncio
async def test_offline_edge_node_is_reported_as_an_edge_problem(client, tenant, db) -> None:
    """The installer must be told it is the appliance, not the camera."""
    node = EdgeNode(
        org_id=tenant["org_id"],
        site_id=tenant["site_id"],
        name="Shop Floor Box",
        sku="E1",
        last_heartbeat_at=datetime.now(UTC) - timedelta(hours=3),
        is_online=False,
    )
    db.add(node)
    await db.commit()

    r = await client.post(
        "/api/v1/devices/verify-credentials",
        json={
            "site_id": str(tenant["site_id"]),
            "ip_address": "192.168.1.64",
            "credentials": {"username": "admin", "password": PASSWORD},
        },
        headers=tenant["headers"],
    )
    assert r.status_code >= 400
    text = r.text.lower()
    assert "edge" in text or "node" in text or "box" in text
    assert PASSWORD not in r.text


@pytest.mark.asyncio
async def test_onboarding_refuses_when_ownership_is_not_affirmed(client, tenant) -> None:
    r = await client.post(
        "/api/v1/devices/onboard",
        json={
            "site_id": str(tenant["site_id"]),
            "ip_address": "192.168.1.64",
            "credentials": {"username": "admin", "password": PASSWORD},
            "ownership_affirmed": False,
        },
        headers=tenant["headers"],
    )
    assert r.status_code == 422
    assert PASSWORD not in r.text


@pytest.mark.asyncio
async def test_onboarding_a_duplicate_address_is_rejected(client, tenant, db) -> None:
    """Adding the same camera twice is the most common installer slip."""
    db.add(
        Device(
            org_id=tenant["org_id"],
            site_id=tenant["site_id"],
            display_name="Front Gate",
            kind=DeviceKind.IP_CAMERA,
            ip_address="192.168.1.64",
            manufacturer="Hikvision",
            adapter_id="hikvision",
            state=DeviceState.ACTIVE,
        )
    )
    await db.commit()

    r = await client.post(
        "/api/v1/devices/onboard",
        json={
            "site_id": str(tenant["site_id"]),
            "ip_address": "192.168.1.64",
            "credentials": {"username": "admin", "password": PASSWORD},
            "ownership_affirmed": True,
        },
        headers=tenant["headers"],
    )
    assert r.status_code == 409, r.text
    body = r.json()
    assert body["detail"], "a duplicate must explain itself, not fail generically"


# ----------------------------------------------------------- capabilities
@pytest.mark.asyncio
async def test_unprobed_device_reports_every_feature_as_unknown(client, tenant, db) -> None:
    """The core capability rule: untested is not the same as unsupported."""
    device = Device(
        org_id=tenant["org_id"],
        site_id=tenant["site_id"],
        display_name="Never Probed",
        kind=DeviceKind.IP_CAMERA,
        ip_address="192.168.1.77",
        manufacturer="Unknown",
        adapter_id="onvif_generic",
        state=DeviceState.DISCOVERED,
    )
    db.add(device)
    await db.commit()

    r = await client.get(
        f"/api/v1/devices/{device.id}/capabilities", headers=tenant["headers"]
    )
    assert r.status_code == 200, r.text
    matrix = r.json()

    assert matrix["probe_performed"] is False
    states = {f["state"] for f in matrix["features"].values()}
    assert states == {"unknown"}, f"unprobed device reported {states}"
    assert matrix["summary"]["unsupported"] == 0, (
        "a device that was never tested must not report a single unsupported feature"
    )


@pytest.mark.asyncio
async def test_capabilities_of_another_tenants_device_are_not_served(client, tenant, db) -> None:
    foreign = Device(
        org_id=uuid.uuid4(),
        site_id=tenant["site_id"],
        display_name="Other Org Camera",
        kind=DeviceKind.IP_CAMERA,
        manufacturer="Dahua",
        adapter_id="dahua",
        state=DeviceState.ACTIVE,
    )
    db.add(foreign)
    await db.commit()

    r = await client.get(
        f"/api/v1/devices/{foreign.id}/capabilities", headers=tenant["headers"]
    )
    assert r.status_code == 404


# ------------------------------------------------------------ permissions
@pytest.mark.asyncio
async def test_a_viewer_cannot_onboard_a_camera(client, tenant, db) -> None:
    """Read-only staff must not be able to add hardware or start a scan."""
    membership = (
        await db.execute(select(Membership).where(Membership.org_id == tenant["org_id"]))
    ).scalar_one()
    membership.role_name = "viewer"
    await db.commit()

    onboard = await client.post(
        "/api/v1/devices/onboard",
        json={
            "site_id": str(tenant["site_id"]),
            "ip_address": "192.168.1.90",
            "credentials": {"username": "admin", "password": PASSWORD},
            "ownership_affirmed": True,
        },
        headers=tenant["headers"],
    )
    assert onboard.status_code == 403, onboard.text

    scan = await client.post(
        f"/api/v1/sites/{tenant['site_id']}/edge-discovery",
        json={"ownership_affirmed": True},
        headers=tenant["headers"],
    )
    assert scan.status_code == 403


@pytest.mark.asyncio
async def test_an_installer_role_can_reach_the_onboarding_surface(client, tenant, db) -> None:
    """The counterpart check: the permission gate is not a blanket denial."""
    membership = (
        await db.execute(select(Membership).where(Membership.org_id == tenant["org_id"]))
    ).scalar_one()
    membership.role_name = "installer"
    await db.commit()

    r = await client.post(
        f"/api/v1/sites/{tenant['site_id']}/edge-discovery",
        json={"ownership_affirmed": True},
        headers=tenant["headers"],
    )
    assert r.status_code != 403, "an installer must be allowed to scan"


@pytest.mark.asyncio
async def test_a_viewer_cannot_delete_a_camera(client, tenant, db) -> None:
    device = Device(
        org_id=tenant["org_id"],
        site_id=tenant["site_id"],
        display_name="Loading Bay",
        kind=DeviceKind.IP_CAMERA,
        manufacturer="CP Plus",
        adapter_id="cpplus",
        state=DeviceState.ACTIVE,
    )
    db.add(device)
    membership = (
        await db.execute(select(Membership).where(Membership.org_id == tenant["org_id"]))
    ).scalar_one()
    membership.role_name = "viewer"
    await db.commit()

    r = await client.delete(f"/api/v1/devices/{device.id}", headers=tenant["headers"])
    assert r.status_code == 403


# --------------------------------------------------------------- listings
@pytest.mark.asyncio
async def test_device_list_never_includes_credential_material(client, tenant, db) -> None:
    """A stored credential must not travel in a normal listing response."""
    device = Device(
        org_id=tenant["org_id"],
        site_id=tenant["site_id"],
        display_name="Back Door",
        kind=DeviceKind.IP_CAMERA,
        ip_address="192.168.1.99",
        manufacturer="Hikvision",
        adapter_id="hikvision",
        state=DeviceState.ACTIVE,
        cred_username="admin",
        cred_ciphertext="ZmFrZS1jaXBoZXJ0ZXh0LWZvci10ZXN0",
    )
    db.add(device)
    await db.commit()

    r = await client.get("/api/v1/devices", headers=tenant["headers"])
    assert r.status_code == 200
    assert "cred_ciphertext" not in r.text
    assert "ZmFrZS1jaXBoZXJ0ZXh0" not in r.text


@pytest.mark.asyncio
async def test_devices_are_listed_per_site_for_the_site_screen(client, tenant, db) -> None:
    """`/sites/[id]/devices` filters by site_id; the API must honour it."""
    for name in ("Gate", "Till"):
        db.add(
            Device(
                org_id=tenant["org_id"],
                site_id=tenant["site_id"],
                display_name=name,
                kind=DeviceKind.IP_CAMERA,
                manufacturer="Dahua",
                adapter_id="dahua",
                state=DeviceState.ACTIVE,
            )
        )
    await db.commit()

    r = await client.get(
        f"/api/v1/devices?site_id={tenant['site_id']}", headers=tenant["headers"]
    )
    assert r.status_code == 200
    names = {d["display_name"] for d in r.json()["data"]}
    assert {"Gate", "Till"} <= names


@pytest.mark.asyncio
async def test_another_tenants_devices_never_appear_in_a_listing(client, tenant, db) -> None:
    db.add(
        Device(
            org_id=uuid.uuid4(),
            site_id=uuid.uuid4(),
            display_name="Competitor Camera",
            kind=DeviceKind.IP_CAMERA,
            manufacturer="Hikvision",
            adapter_id="hikvision",
            state=DeviceState.ACTIVE,
        )
    )
    await db.commit()

    r = await client.get("/api/v1/devices", headers=tenant["headers"])
    assert r.status_code == 200
    assert "Competitor Camera" not in r.text


# ----------------------------------------------------- connectivity test
@pytest.mark.asyncio
async def test_connectivity_test_without_an_edge_node_refuses_clearly(
    client, tenant, db
) -> None:
    """No appliance means no test — and never a fabricated success."""
    device = Device(
        org_id=tenant["org_id"],
        site_id=tenant["site_id"],
        display_name="Orphan Camera",
        kind=DeviceKind.IP_CAMERA,
        ip_address="192.168.1.120",
        manufacturer="Hikvision",
        adapter_id="hikvision",
        state=DeviceState.ACTIVE,
        edge_node_id=None,
    )
    db.add(device)
    await db.commit()

    r = await client.post(
        f"/api/v1/devices/{device.id}/test-connectivity", headers=tenant["headers"]
    )
    assert r.status_code >= 400
    body = r.json()
    assert body["detail"]
    assert body.get("hints"), "the installer needs a next action, not just a refusal"


@pytest.mark.asyncio
async def test_connectivity_test_is_tenant_scoped(client, tenant, db) -> None:
    foreign = Device(
        org_id=uuid.uuid4(),
        site_id=tenant["site_id"],
        display_name="Not Yours",
        kind=DeviceKind.IP_CAMERA,
        manufacturer="Dahua",
        adapter_id="dahua",
        state=DeviceState.ACTIVE,
    )
    db.add(foreign)
    await db.commit()

    r = await client.post(
        f"/api/v1/devices/{foreign.id}/test-connectivity", headers=tenant["headers"]
    )
    assert r.status_code == 404
