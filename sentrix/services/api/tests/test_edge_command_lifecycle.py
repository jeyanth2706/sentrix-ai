"""Milestone 4 — the durable command channel, end to end.

The command queue is the only path by which the cloud asks a node to touch
real hardware, and it carries device passwords. Three properties matter more
than the happy path:

* **Idempotency.** An agent that uploads a result, loses the connection
  before reading the 202, and retries must not corrupt the job.
* **Isolation.** A node token is a long-lived credential sitting in a shop's
  back office. Holding one must not grant read or write access to another
  site's commands — or to another site's camera passwords.
* **Expiry.** Work an installer queued and abandoned must not execute hours
  later against a live camera.

Everything below drives the real endpoints and the real service; nothing is
simulated except the node's HTTP client.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
import pytest_asyncio
from jose import jwt

from app.core.config import settings
from app.core.security import create_token, credential_cipher
from app.models.device import EdgeCommand, EdgeNode
from app.models.enums import EdgeCommandKind, EdgeCommandStatus
from app.models.tenancy import Site
from app.services.device_provisioning import DeviceProvisioningService
from app.services.edge_commands import (
    DISPATCH_TIMEOUT_SECONDS,
    EdgeCommandService,
)


@pytest_asyncio.fixture
async def tenant(client, registered, site, db):
    return {
        "org_id": uuid.UUID(site["org_id"]),
        "site_id": uuid.UUID(site["id"]),
        "headers": registered["headers"],
    }


def node_token(node: EdgeNode) -> str:
    token = create_token(
        str(node.id),
        "access",
        org_id=str(node.org_id),
        roles=["edge_node"],
        scopes=["edge:sync"],
        expires_delta=timedelta(days=90),
    )
    claims = jwt.get_unverified_claims(token)
    claims["kind"] = "edge_node"
    return jwt.encode(claims, settings.SECRET_KEY, algorithm=settings.JWT_ALGORITHM)


def node_headers(node: EdgeNode) -> dict[str, str]:
    return {"Authorization": f"Bearer {node_token(node)}"}


async def make_node(db, org_id, site_id, name="Site Box") -> EdgeNode:
    node = EdgeNode(
        org_id=org_id,
        site_id=site_id,
        name=name,
        sku="E2",
        last_heartbeat_at=datetime.now(UTC),
        is_online=True,
    )
    db.add(node)
    await db.flush()
    return node


HEARTBEAT = {
    "agent_version": "1.4.0",
    "model_bundle_version": "2026.07",
    "cpu_pct": 20.0,
    "mem_pct": 30.0,
    "disk_pct": 40.0,
    "temperature_c": 45.0,
    "queue_depth": 0,
    "ai_channels_active": 2,
}


# ----------------------------------------------------------------- lifecycle
@pytest.mark.asyncio
async def test_a_queued_command_reaches_the_node_through_the_heartbeat(
    client, db, tenant
) -> None:
    node = await make_node(db, tenant["org_id"], tenant["site_id"])
    cmd = await EdgeCommandService(db).enqueue(
        node=node, kind=EdgeCommandKind.DISCOVER, payload={"cidr": "192.168.1.0/24"}
    )
    await db.commit()

    r = await client.post("/api/v1/edge/heartbeat", headers=node_headers(node), json=HEARTBEAT)

    assert r.status_code == 200, r.text
    wire = [c for c in r.json()["commands"] if c.get("command_id") == str(cmd.id)]
    assert len(wire) == 1
    assert wire[0]["command"] == str(EdgeCommandKind.DISCOVER)
    assert wire[0]["params"]["cidr"] == "192.168.1.0/24"

    await db.refresh(cmd)
    assert cmd.status == str(EdgeCommandStatus.DISPATCHED)
    assert cmd.attempts == 1


@pytest.mark.asyncio
async def test_a_claimed_command_is_not_handed_out_twice(client, db, tenant) -> None:
    """Two heartbeats in flight must not run the same scan twice."""
    node = await make_node(db, tenant["org_id"], tenant["site_id"])
    cmd = await EdgeCommandService(db).enqueue(node=node, kind=EdgeCommandKind.DISCOVER)
    await db.commit()

    first = await client.post("/api/v1/edge/heartbeat", headers=node_headers(node), json=HEARTBEAT)
    second = await client.post("/api/v1/edge/heartbeat", headers=node_headers(node), json=HEARTBEAT)

    ids = lambda r: [c.get("command_id") for c in r.json()["commands"]]  # noqa: E731
    assert str(cmd.id) in ids(first)
    assert str(cmd.id) not in ids(second)


@pytest.mark.asyncio
async def test_an_unacknowledged_command_is_re_armed_after_the_dispatch_timeout(
    db, tenant
) -> None:
    """A node that lost power mid-scan must get the work back."""
    node = await make_node(db, tenant["org_id"], tenant["site_id"])
    svc = EdgeCommandService(db)
    cmd = await svc.enqueue(node=node, kind=EdgeCommandKind.DISCOVER, max_attempts=3)

    assert [c.id for c in await svc.claim_for_node(node)] == [cmd.id]
    assert await svc.claim_for_node(node) == []

    cmd.dispatched_at = datetime.now(UTC) - timedelta(seconds=DISPATCH_TIMEOUT_SECONDS + 60)
    await db.flush()

    assert [c.id for c in await svc.claim_for_node(node)] == [cmd.id]
    assert cmd.attempts == 2


@pytest.mark.asyncio
async def test_a_command_is_abandoned_rather_than_retried_forever(db, tenant) -> None:
    node = await make_node(db, tenant["org_id"], tenant["site_id"])
    svc = EdgeCommandService(db)
    cmd = await svc.enqueue(node=node, kind=EdgeCommandKind.VERIFY_CREDENTIALS, max_attempts=1)

    await svc.claim_for_node(node)
    cmd.dispatched_at = datetime.now(UTC) - timedelta(seconds=DISPATCH_TIMEOUT_SECONDS + 60)
    await db.flush()

    assert await svc.claim_for_node(node) == []
    await db.refresh(cmd)
    assert cmd.status == str(EdgeCommandStatus.FAILED)
    assert "attempts" in (cmd.error or "")


@pytest.mark.asyncio
async def test_an_expired_command_is_never_dispatched(db, tenant) -> None:
    """The installer packed up an hour ago; do not start poking cameras now."""
    node = await make_node(db, tenant["org_id"], tenant["site_id"])
    svc = EdgeCommandService(db)
    cmd = await svc.enqueue(node=node, kind=EdgeCommandKind.DISCOVER)
    cmd.expires_at = datetime.now(UTC) - timedelta(minutes=1)
    await db.flush()

    assert await svc.claim_for_node(node) == []
    await db.refresh(cmd)
    assert cmd.status == str(EdgeCommandStatus.EXPIRED)
    assert cmd.completed_at is not None


# ------------------------------------------------------- result idempotency
@pytest.mark.asyncio
async def test_a_replayed_result_is_accepted_without_changing_the_outcome(
    client, db, tenant
) -> None:
    node = await make_node(db, tenant["org_id"], tenant["site_id"])
    cmd = await EdgeCommandService(db).enqueue(node=node, kind=EdgeCommandKind.TEST_STREAM)
    await db.commit()

    body = {"command_id": str(cmd.id), "ok": True, "result": {"rtt_ms": 14}}
    first = await client.post(
        "/api/v1/edge/commands/result", headers=node_headers(node), json=body
    )
    second = await client.post(
        "/api/v1/edge/commands/result",
        headers=node_headers(node),
        json={"command_id": str(cmd.id), "ok": False, "error": "stale retry"},
    )

    assert first.status_code == 202, first.text
    assert first.json()["duplicate"] is False
    assert second.status_code == 202, second.text
    assert second.json()["duplicate"] is True

    await db.refresh(cmd)
    assert cmd.status == str(EdgeCommandStatus.SUCCEEDED), "a late retry must not undo success"
    assert cmd.error is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "terminal",
    [EdgeCommandStatus.SUCCEEDED, EdgeCommandStatus.FAILED, EdgeCommandStatus.EXPIRED],
)
async def test_a_finished_command_is_never_dispatched_again(db, tenant, terminal) -> None:
    """Terminal is terminal.

    A command that already succeeded, failed or expired must not be handed
    back to the node by a later heartbeat. Re-running a finished
    VERIFY_CREDENTIALS would replay a password against a camera that may lock
    the account; re-running a finished DISCOVER would restart a scan the
    installer has already seen the results of.
    """
    node = await make_node(db, tenant["org_id"], tenant["site_id"])
    svc = EdgeCommandService(db)
    cmd = await svc.enqueue(node=node, kind=EdgeCommandKind.VERIFY_CREDENTIALS)
    cmd.status = str(terminal)
    cmd.completed_at = datetime.now(UTC)
    await db.flush()

    assert await svc.claim_for_node(node) == []
    await db.refresh(cmd)
    assert cmd.status == str(terminal), "a finished command must not be re-armed"
    assert cmd.attempts == 0


@pytest.mark.asyncio
async def test_a_result_for_another_nodes_command_is_rejected(client, db, tenant) -> None:
    """BOLA: knowing a command UUID must not be enough to answer for it."""
    victim_node = await make_node(db, tenant["org_id"], tenant["site_id"], name="Branch One")
    other_site = Site(
        org_id=tenant["org_id"], name="Branch Two", timezone="Asia/Kolkata", address="Salem"
    )
    db.add(other_site)
    await db.flush()
    attacker = await make_node(db, tenant["org_id"], other_site.id, name="Branch Two")

    cmd = await EdgeCommandService(db).enqueue(node=victim_node, kind=EdgeCommandKind.DISCOVER)
    await db.commit()

    r = await client.post(
        "/api/v1/edge/commands/result",
        headers=node_headers(attacker),
        json={"command_id": str(cmd.id), "ok": True, "result": {"devices": []}},
    )

    assert r.status_code == 404, r.text
    await db.refresh(cmd)
    assert cmd.status == str(EdgeCommandStatus.PENDING)


@pytest.mark.asyncio
async def test_a_result_for_an_unknown_command_is_a_flat_404(client, db, tenant) -> None:
    node = await make_node(db, tenant["org_id"], tenant["site_id"])
    await db.commit()

    r = await client.post(
        "/api/v1/edge/commands/result",
        headers=node_headers(node),
        json={"command_id": str(uuid.uuid4()), "ok": True},
    )
    assert r.status_code == 404, r.text


# ---------------------------------------------------------------- credentials
@pytest.mark.asyncio
async def test_the_owning_node_can_fetch_credentials_once_the_command_is_live(
    client, db, tenant
) -> None:
    node = await make_node(db, tenant["org_id"], tenant["site_id"])
    await DeviceProvisioningService(db).queue_credentialled(
        node=node,
        kind=EdgeCommandKind.VERIFY_CREDENTIALS,
        ip="192.168.1.64",
        username="admin",
        password="Hikvision#2026",
    )
    await db.commit()

    r = await client.get(
        f"/api/v1/edge/commands/{(await _only_command(db)).id}/credentials",
        headers=node_headers(node),
    )

    assert r.status_code == 200, r.text
    assert r.json() == {"username": "admin", "password": "Hikvision#2026"}


@pytest.mark.asyncio
async def test_the_password_is_never_in_the_heartbeat_payload(client, db, tenant) -> None:
    node = await make_node(db, tenant["org_id"], tenant["site_id"])
    await DeviceProvisioningService(db).queue_credentialled(
        node=node,
        kind=EdgeCommandKind.VERIFY_CREDENTIALS,
        ip="192.168.1.64",
        username="admin",
        password="Hikvision#2026",
    )
    await db.commit()

    r = await client.post("/api/v1/edge/heartbeat", headers=node_headers(node), json=HEARTBEAT)

    assert r.status_code == 200, r.text
    assert "Hikvision#2026" not in r.text
    assert "password" not in r.text.lower()


@pytest.mark.asyncio
async def test_the_operator_command_view_never_shows_credential_material(
    client, db, tenant
) -> None:
    node = await make_node(db, tenant["org_id"], tenant["site_id"])
    await DeviceProvisioningService(db).queue_credentialled(
        node=node,
        kind=EdgeCommandKind.VERIFY_CREDENTIALS,
        ip="192.168.1.64",
        username="admin",
        password="Hikvision#2026",
    )
    await db.commit()

    r = await client.get(
        f"/api/v1/edge/nodes/{node.id}/commands", headers=tenant["headers"]
    )

    assert r.status_code == 200, r.text
    assert "Hikvision#2026" not in r.text
    assert "password_enc" not in r.text
    assert r.json()[0]["payload"]["ip"] == "192.168.1.64"


@pytest.mark.asyncio
async def test_a_foreign_node_cannot_fetch_another_sites_camera_password(
    client, db, tenant
) -> None:
    victim_node = await make_node(db, tenant["org_id"], tenant["site_id"], name="Branch One")
    other_site = Site(
        org_id=tenant["org_id"], name="Branch Two", timezone="Asia/Kolkata", address="Salem"
    )
    db.add(other_site)
    await db.flush()
    attacker = await make_node(db, tenant["org_id"], other_site.id, name="Branch Two")

    await DeviceProvisioningService(db).queue_credentialled(
        node=victim_node,
        kind=EdgeCommandKind.VERIFY_CREDENTIALS,
        ip="192.168.1.64",
        username="admin",
        password="Hikvision#2026",
    )
    await db.commit()
    cmd = await _only_command(db)

    r = await client.get(
        f"/api/v1/edge/commands/{cmd.id}/credentials", headers=node_headers(attacker)
    )

    assert r.status_code == 404, r.text
    assert "Hikvision#2026" not in r.text


@pytest.mark.asyncio
async def test_credentials_are_unreadable_after_the_command_completes(
    client, db, tenant
) -> None:
    """A node token stolen tomorrow must not replay yesterday's password."""
    node = await make_node(db, tenant["org_id"], tenant["site_id"])
    svc = EdgeCommandService(db)
    await DeviceProvisioningService(db).queue_credentialled(
        node=node,
        kind=EdgeCommandKind.VERIFY_CREDENTIALS,
        ip="192.168.1.64",
        username="admin",
        password="Hikvision#2026",
    )
    cmd = await _only_command(db)
    await svc.complete(cmd, ok=True, result={"authenticated": True})
    await db.commit()

    r = await client.get(
        f"/api/v1/edge/commands/{cmd.id}/credentials", headers=node_headers(node)
    )

    assert r.status_code == 404, r.text
    assert "Hikvision#2026" not in r.text


@pytest.mark.asyncio
async def test_credentials_are_unreadable_after_the_command_expires(
    client, db, tenant
) -> None:
    node = await make_node(db, tenant["org_id"], tenant["site_id"])
    await DeviceProvisioningService(db).queue_credentialled(
        node=node,
        kind=EdgeCommandKind.VERIFY_CREDENTIALS,
        ip="192.168.1.64",
        username="admin",
        password="Hikvision#2026",
    )
    cmd = await _only_command(db)
    cmd.expires_at = datetime.now(UTC) - timedelta(seconds=1)
    await db.commit()

    r = await client.get(
        f"/api/v1/edge/commands/{cmd.id}/credentials", headers=node_headers(node)
    )
    assert r.status_code == 404, r.text


@pytest.mark.asyncio
async def test_the_stored_password_is_encrypted_at_rest_under_the_tenant_key(
    db, tenant
) -> None:
    node = await make_node(db, tenant["org_id"], tenant["site_id"])
    await DeviceProvisioningService(db).queue_credentialled(
        node=node,
        kind=EdgeCommandKind.VERIFY_CREDENTIALS,
        ip="192.168.1.64",
        username="admin",
        password="Hikvision#2026",
    )
    cmd = await _only_command(db)

    blob = cmd.payload["password_enc"]
    assert "Hikvision#2026" not in str(cmd.payload)
    assert credential_cipher.decrypt(blob, str(tenant["org_id"])) == "Hikvision#2026"

    # Another tenant's derived key must not open it, even holding the blob.
    with pytest.raises(Exception):
        credential_cipher.decrypt(blob, str(uuid.uuid4()))


@pytest.mark.asyncio
async def test_a_credentialled_command_is_tried_once_not_retried_into_a_lockout(
    db, tenant
) -> None:
    """Several brands lock the account after repeated bad passwords."""
    node = await make_node(db, tenant["org_id"], tenant["site_id"])
    await DeviceProvisioningService(db).queue_credentialled(
        node=node,
        kind=EdgeCommandKind.VERIFY_CREDENTIALS,
        ip="192.168.1.64",
        username="admin",
        password="wrong-password",
    )
    cmd = await _only_command(db)
    assert cmd.max_attempts == 1


async def _only_command(db) -> EdgeCommand:
    from sqlalchemy import select

    rows = list((await db.execute(select(EdgeCommand))).scalars().all())
    assert len(rows) == 1, f"expected exactly one command, found {len(rows)}"
    return rows[0]
