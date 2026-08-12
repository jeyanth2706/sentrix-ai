"""Edge-executed discovery.

The cloud API cannot reach a customer's camera VLAN. Sites are behind NAT,
and the Kubernetes network policy deliberately blocks RFC1918 egress from the
API pods — punching a hole for scanning would be a far worse idea than not
scanning at all. So discovery runs where the cameras are: on the enrolled
edge node.

Flow, end to end::

    installer app ──POST /sites/{id}/edge-discovery──▶ cloud API
                                                        │ queues EdgeCommand
                                                        │ creates discovery job
    edge agent ────POST /edge/heartbeat────────────────▶│ (existing channel)
              ◀─── commands[] incl. {"command":"discover"}
              │ runs UDAL: WS-Discovery, subnet scan, port probe,
              │ HTTP/RTSP fingerprint, capability probe
              └────POST /edge/commands/result──────────▶ ingest_results()
                                                        │ normalises + marks
                                                        │ already-managed
    installer app ──GET /discovery/{job_id}────────────▶ progress + findings

No second communication channel: the heartbeat carries the request and the
existing node-token auth carries the result.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import and_, select

from app.core.exceptions import Conflict, NotFound, ValidationFailed
from app.core.logging import get_logger
from app.models.device import Device, EdgeNode
from app.models.enums import EdgeCommandKind
from app.services.discovery import DiscoveryJobService, DiscoverySource
from app.services.edge_commands import EdgeCommandService

log = get_logger(__name__)

# A node that has not checked in for this long cannot be relied on to pick up
# a scan while the installer waits.
NODE_ONLINE_WINDOW_S = 120
DISCOVERY_COMMAND_TTL_S = 900


class EdgeDiscoveryService:
    """Dispatch discovery to an edge node and ingest what it finds."""

    def __init__(self, db: Any, jobs: DiscoveryJobService | None = None) -> None:
        self.db = db
        self.jobs = jobs or DiscoveryJobService()

    # ------------------------------------------------------------ dispatch
    async def select_node(
        self, site_id: uuid.UUID, org_id: uuid.UUID, node_id: uuid.UUID | None = None
    ) -> EdgeNode:
        """Pick the node that will run the scan.

        Explicit id wins. Otherwise the most recently seen node at the site is
        chosen — with a single node, which is the common case, the installer
        never has to know a node id exists.
        """
        if node_id is not None:
            node = await self.db.get(EdgeNode, node_id)
            if not node or node.org_id != org_id:
                raise NotFound(f"Edge node {node_id} not found in this organisation.")
            if node.site_id != site_id:
                raise ValidationFailed(
                    "That edge node belongs to a different site.",
                    hints=["Pick a node installed at the site you are scanning."],
                )
            return node

        nodes = list(
            (
                await self.db.execute(
                    select(EdgeNode)
                    .where(and_(EdgeNode.org_id == org_id, EdgeNode.site_id == site_id))
                    .order_by(EdgeNode.last_heartbeat_at.desc().nullslast())
                )
            )
            .scalars()
            .all()
        )
        if not nodes:
            raise Conflict(
                "This site has no edge node, so there is nothing on the camera "
                "network that can run a scan.",
                hints=[
                    "Install and enrol an edge node at the site first.",
                    "The cloud cannot reach a private camera network directly — "
                    "that is by design, not a limitation to work around.",
                ],
            )
        return nodes[0]

    @staticmethod
    def node_is_reachable(node: EdgeNode) -> bool:
        if not node.last_heartbeat_at:
            return False
        seen = node.last_heartbeat_at
        if seen.tzinfo is None:
            seen = seen.replace(tzinfo=UTC)
        return datetime.now(UTC) - seen <= timedelta(seconds=NODE_ONLINE_WINDOW_S)

    async def start(
        self,
        *,
        org_id: uuid.UUID,
        site_id: uuid.UUID,
        node: EdgeNode,
        subnets: list[str] | None,
        targets: list[str] | None,
        use_ws_discovery: bool,
        port_scan: bool,
        probe_capabilities: bool,
        requested_by: uuid.UUID | None,
    ) -> dict[str, Any]:
        """Create the job and queue the command. Returns the job record."""
        job = await self.jobs.create(
            org_id=org_id,
            site_id=site_id,
            source=DiscoverySource.EDGE,
            subnets=subnets,
            edge_node_id=node.id,
            requested_by=requested_by,
        )
        job_id = uuid.UUID(job["job_id"])

        cmd = await EdgeCommandService(self.db).enqueue(
            node=node,
            kind=EdgeCommandKind.DISCOVER,
            job_id=job_id,
            requested_by=requested_by,
            ttl_s=DISCOVERY_COMMAND_TTL_S,
            payload={
                "subnets": subnets or [],
                "targets": targets or [],
                "use_ws_discovery": use_ws_discovery,
                "port_scan": port_scan,
                "probe_capabilities": probe_capabilities,
            },
        )

        # Surface node reachability in the job so the installer sees "waiting
        # for the edge node" instead of a scan that appears to hang.
        online = self.node_is_reachable(node)
        job = (
            await self.jobs.patch(
                job_id,
                command_id=str(cmd.id),
                edge_node_id=str(node.id),
                edge_node_name=node.name,
                edge_node_online=online,
                note=(
                    None
                    if online
                    else (
                        f"Edge node '{node.name}' has not checked in recently. The scan "
                        "is queued and will run as soon as it reconnects."
                    )
                ),
            )
            or job
        )
        return job

    # -------------------------------------------------------------- ingest
    async def ingest_results(
        self,
        *,
        job_id: uuid.UUID,
        node: EdgeNode,
        ok: bool,
        result: dict[str, Any] | None,
        error: str | None,
    ) -> None:
        """Fold an agent's reported findings into the polled job.

        Uses the unscoped lookup deliberately: the caller is an authenticated
        edge node, not a user, and node ownership has already been verified by
        the command lookup. The job's own org is re-checked here so a node
        cannot write into another tenant's job even if a job id were guessed.
        """
        job = await self.jobs.get_unscoped(job_id)
        if job is None:
            log.info("edge_discovery_result_for_expired_job", job_id=str(job_id))
            return
        if job.get("org_id") != str(node.org_id):
            log.warning(
                "edge_discovery_result_org_mismatch",
                job_id=str(job_id),
                node_org=str(node.org_id),
            )
            return

        if not ok:
            await self.jobs.fail(job_id, error or "The edge node could not complete the scan.")
            return

        payload = result or {}
        raw = payload.get("devices") or payload.get("found") or []
        normalised = [self._normalise(d) for d in raw if isinstance(d, dict)]
        await self._mark_already_managed(normalised, node)

        await self.jobs.complete(
            job_id,
            found=normalised,
            scanned_hosts=int(payload.get("scanned_hosts") or 0),
            error=payload.get("error"),
        )
        log.info(
            "edge_discovery_ingested",
            job_id=str(job_id),
            node_id=str(node.id),
            found=len(normalised),
        )

    @staticmethod
    def _normalise(d: dict[str, Any]) -> dict[str, Any]:
        """Coerce an agent finding into the shape the API contract promises.

        The agent is a separate deployable that upgrades on its own schedule,
        so its output is treated as untrusted input: unknown keys are dropped,
        types are coerced, and absent evidence stays absent rather than being
        invented.
        """
        ports = d.get("open_ports") or []
        if not isinstance(ports, list):
            ports = []

        capabilities = d.get("capabilities")
        if not isinstance(capabilities, dict):
            capabilities = None

        return {
            "ip": str(d.get("ip") or ""),
            "port": int(d.get("port") or 80),
            "mac": d.get("mac"),
            "hostname": d.get("hostname"),
            "manufacturer_guess": d.get("manufacturer_guess") or d.get("manufacturer"),
            "model_guess": d.get("model_guess") or d.get("model"),
            "firmware": d.get("firmware"),
            "serial": d.get("serial"),
            "onvif_url": d.get("onvif_url"),
            "open_ports": [int(p) for p in ports if str(p).isdigit()],
            "confidence": float(d.get("confidence") or 0.0),
            "suggested_adapter": d.get("suggested_adapter"),
            "oem_lineage": d.get("oem_lineage"),
            "channels_found": d.get("channels_found"),
            # Present only when the node actually probed. Absent means
            # "not investigated", which is not the same as "unsupported".
            "capabilities": capabilities,
            "requires_credentials": bool(d.get("requires_credentials", True)),
            "discovery_methods": d.get("discovery_methods") or [],
            "evidence": d.get("evidence") if isinstance(d.get("evidence"), dict) else {},
            "already_managed": False,
            "device_id": None,
        }

    async def _mark_already_managed(
        self, found: list[dict[str, Any]], node: EdgeNode
    ) -> None:
        """Flag devices already onboarded at this site.

        Without this an installer re-adds cameras that are already billing,
        or wastes time entering credentials for a device the system knows.
        """
        ips = [f["ip"] for f in found if f.get("ip")]
        if not ips:
            return
        rows = list(
            (
                await self.db.execute(
                    select(Device).where(
                        and_(
                            Device.site_id == node.site_id,
                            Device.ip_address.in_(ips),
                            Device.deleted_at.is_(None),
                        )
                    )
                )
            )
            .scalars()
            .all()
        )
        by_ip = {r.ip_address: r for r in rows}
        for f in found:
            existing = by_ip.get(f["ip"])
            if existing is not None:
                f["already_managed"] = True
                f["device_id"] = str(existing.id)
