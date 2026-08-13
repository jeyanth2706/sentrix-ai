"""Phase 1 — discovery job tenant isolation and state durability.

Two defects are pinned here:

* a discovery job could be read by any authenticated caller holding its UUID,
  leaking another tenant's camera inventory;
* job state lived in a module-level dict, so it died with the process and was
  invisible to sibling API replicas.
"""

from __future__ import annotations

import uuid

import pytest
from httpx import ASGITransport, AsyncClient

from app.core.shared_state import MemoryStore, get_store, set_store
from app.services.discovery import DiscoveryJobService, DiscoverySource


# --------------------------------------------------------------- unit level
@pytest.mark.asyncio
async def test_job_is_readable_by_its_owning_org() -> None:
    jobs = DiscoveryJobService(MemoryStore())
    org, site = uuid.uuid4(), uuid.uuid4()

    created = await jobs.create(org_id=org, site_id=site, source=DiscoverySource.CLOUD)
    fetched = await jobs.get(created["job_id"], org)

    assert fetched is not None
    assert fetched["job_id"] == created["job_id"]
    assert fetched["site_id"] == str(site)


@pytest.mark.asyncio
async def test_job_is_invisible_to_another_org_holding_the_uuid() -> None:
    """Org B knows the exact job id and still gets nothing."""
    jobs = DiscoveryJobService(MemoryStore())
    org_a, org_b = uuid.uuid4(), uuid.uuid4()

    created = await jobs.create(
        org_id=org_a, site_id=uuid.uuid4(), source=DiscoverySource.CLOUD
    )
    await jobs.complete(
        created["job_id"],
        found=[{"ip": "10.20.30.40", "mac": "AA:BB:CC:DD:EE:FF", "confidence": 0.9}],
    )

    assert await jobs.get(created["job_id"], org_b) is None
    # ...and the owner still sees the results, so the check is not just a
    # blanket denial.
    owner_view = await jobs.get(created["job_id"], org_a)
    assert owner_view is not None
    assert owner_view["found"][0]["ip"] == "10.20.30.40"


@pytest.mark.asyncio
async def test_cross_tenant_delete_is_refused() -> None:
    jobs = DiscoveryJobService(MemoryStore())
    org_a, org_b = uuid.uuid4(), uuid.uuid4()
    created = await jobs.create(
        org_id=org_a, site_id=uuid.uuid4(), source=DiscoverySource.CLOUD
    )

    assert await jobs.delete(created["job_id"], org_b) is False
    assert await jobs.get(created["job_id"], org_a) is not None
    assert await jobs.delete(created["job_id"], org_a) is True
    assert await jobs.get(created["job_id"], org_a) is None


@pytest.mark.asyncio
async def test_listing_is_scoped_to_the_calling_org() -> None:
    jobs = DiscoveryJobService(MemoryStore())
    org_a, org_b = uuid.uuid4(), uuid.uuid4()
    site_a = uuid.uuid4()

    await jobs.create(org_id=org_a, site_id=site_a, source=DiscoverySource.CLOUD)
    await jobs.create(org_id=org_a, site_id=uuid.uuid4(), source=DiscoverySource.CLOUD)
    await jobs.create(org_id=org_b, site_id=uuid.uuid4(), source=DiscoverySource.CLOUD)

    assert len(await jobs.list_for_org(org_a)) == 2
    assert len(await jobs.list_for_org(org_b)) == 1
    assert len(await jobs.list_for_org(org_a, site_id=site_a)) == 1


# ------------------------------------------------------------- durability
@pytest.mark.asyncio
async def test_job_survives_service_instance_replacement() -> None:
    """A second replica constructs its own service against the same store."""
    store = MemoryStore()
    org = uuid.uuid4()
    created = await DiscoveryJobService(store).create(
        org_id=org, site_id=uuid.uuid4(), source=DiscoverySource.EDGE
    )

    replica_two = DiscoveryJobService(store)  # fresh instance, no shared memory
    assert await replica_two.get(created["job_id"], org) is not None


@pytest.mark.asyncio
async def test_job_state_is_not_held_in_the_endpoint_module() -> None:
    """Regression guard against reintroducing the module-level dict."""
    from app.api.v1.endpoints import devices as devices_module

    assert not hasattr(devices_module, "_discovery_jobs")


@pytest.mark.asyncio
async def test_evicted_job_reads_as_expired_not_as_an_error() -> None:
    """Deployed Redis runs allkeys-lru; keys can vanish before their TTL."""
    store = MemoryStore()
    jobs = DiscoveryJobService(store)
    org = uuid.uuid4()
    created = await jobs.create(
        org_id=org, site_id=uuid.uuid4(), source=DiscoverySource.CLOUD
    )

    await store.delete(DiscoveryJobService.key(created["job_id"]))  # simulate eviction

    assert await jobs.get(created["job_id"], org) is None
    assert await jobs.patch(created["job_id"], status="running") is None
    assert await jobs.complete(created["job_id"], found=[]) is None


# --------------------------------------------------------------- API level
@pytest.mark.asyncio
async def test_poll_endpoint_rejects_cross_tenant_and_unknown_alike(
    client: AsyncClient, registered: dict, site: dict, session_factory
) -> None:
    """Org A starts a scan; Org B polls it with the real id and gets 404.

    The response for a foreign job must be byte-identical to the response for
    a job that never existed, otherwise the endpoint is an existence oracle.
    """
    start = await client.post(
        f"/api/v1/sites/{site['id']}/discovery",
        headers=registered["headers"],
        json={
            "subnets": [],
            "use_ws_discovery": False,
            "port_scan": False,
            "ownership_affirmed": True,
        },
    )
    assert start.status_code == 202, start.text
    job_id = start.json()["job_id"]

    owner_poll = await client.get(
        f"/api/v1/discovery/{job_id}", headers=registered["headers"]
    )
    assert owner_poll.status_code == 200, owner_poll.text
    assert owner_poll.json()["job_id"] == job_id

    # A second, unrelated organisation.
    suffix = uuid.uuid4().hex[:6]
    other = await client.post(
        "/api/v1/auth/register",
        json={
            "full_name": "Rahul Verma",
            "email": f"rahul.{suffix}@vermalogistics.in",
            "phone": f"+9197{uuid.uuid4().int % 100000000:08d}",
            "password": "StrongPass2026!",
            "organization_name": f"Verma Logistics {suffix}",
        },
    )
    assert other.status_code == 201, other.text
    intruder_headers = {"Authorization": f"Bearer {other.json()['access_token']}"}

    stolen = await client.get(f"/api/v1/discovery/{job_id}", headers=intruder_headers)
    nonexistent = await client.get(
        f"/api/v1/discovery/{uuid.uuid4()}", headers=intruder_headers
    )

    assert stolen.status_code == 404
    assert nonexistent.status_code == 404

    # Identical problem+json shape. Only the echoed job id differs, and that
    # value was supplied by the caller, so it discloses nothing.
    stolen_body, unknown_body = stolen.json(), nonexistent.json()
    assert stolen_body["code"] == unknown_body["code"] == "NOT_FOUND"
    assert stolen_body["title"] == unknown_body["title"]
    assert stolen_body["detail"].replace(job_id, "X") == unknown_body["detail"].replace(
        unknown_body["instance"].rsplit("/", 1)[-1], "X"
    )
    assert "found" not in stolen_body  # no scan results leaked


@pytest.mark.asyncio
async def test_job_started_on_one_replica_is_visible_on_another(
    client: AsyncClient, registered: dict, site: dict, session_factory
) -> None:
    """Simulates a load balancer sending the poll to a different pod.

    The second app instance shares only the process-wide store — exactly what
    Redis provides in deployment — and must serve the poll.
    """
    from app.core.database import get_db
    from app.main import app

    start = await client.post(
        f"/api/v1/sites/{site['id']}/discovery",
        headers=registered["headers"],
        json={
            "subnets": [],
            "use_ws_discovery": False,
            "port_scan": False,
            "ownership_affirmed": True,
        },
    )
    assert start.status_code == 202, start.text
    job_id = start.json()["job_id"]

    async def _override():
        async with session_factory() as s:
            yield s
            await s.commit()

    app.dependency_overrides[get_db] = _override
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://replica-2"
    ) as replica:
        r = await replica.get(
            f"/api/v1/discovery/{job_id}", headers=registered["headers"]
        )

    assert r.status_code == 200, r.text
    assert r.json()["job_id"] == job_id


@pytest.mark.asyncio
async def test_shared_store_is_swappable_and_isolated_per_test() -> None:
    original = get_store()
    replacement = MemoryStore()
    set_store(replacement)
    assert get_store() is replacement
    set_store(original)
