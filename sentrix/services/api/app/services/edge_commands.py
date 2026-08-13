"""Durable command queue for edge nodes.

The edge agent makes only outbound connections, and ``POST /edge/heartbeat``
is already the documented command channel. This service supplies the missing
half: commands that are *persisted*, *claimed*, *acknowledged* and *expired*,
rather than recomputed from telemetry on every poll and forgotten.

No second communication channel is introduced. Queued commands are merged
into the same ``commands[]`` array the heartbeat already returns; the agent
reports outcomes back through a new result endpoint authenticated with the
same node token.

Why Postgres and not the shared KV store: deployed Redis runs ``allkeys-lru``
and may evict any key. A backpressure hint can be lost harmlessly — it is
recomputed on the next heartbeat 15 seconds later. A discovery command an
installer is waiting on cannot be, and its result must remain auditable after
the scan ends.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import and_, or_, select, update

from app.core.logging import get_logger
from app.models.device import EdgeCommand, EdgeNode
from app.models.enums import EdgeCommandKind, EdgeCommandStatus

log = get_logger(__name__)

# A command the node never collected should not run after the installer has
# packed up and left the site.
DEFAULT_TTL_SECONDS = 900
# Commands claimed but never acknowledged are retried; the node may have lost
# power or connectivity mid-scan.
DISPATCH_TIMEOUT_SECONDS = 300
MAX_COMMANDS_PER_HEARTBEAT = 5


class EdgeCommandService:
    """Queue, claim, and acknowledge edge work."""

    def __init__(self, db: Any) -> None:
        self.db = db

    # ------------------------------------------------------------- enqueue
    async def enqueue(
        self,
        *,
        node: EdgeNode,
        kind: EdgeCommandKind,
        payload: dict[str, Any] | None = None,
        job_id: uuid.UUID | None = None,
        requested_by: uuid.UUID | None = None,
        ttl_s: int = DEFAULT_TTL_SECONDS,
        max_attempts: int = 3,
    ) -> EdgeCommand:
        cmd = EdgeCommand(
            org_id=node.org_id,
            site_id=node.site_id,
            node_id=node.id,
            kind=str(kind),
            status=str(EdgeCommandStatus.PENDING),
            payload=payload or {},
            job_id=job_id,
            requested_by=requested_by,
            max_attempts=max_attempts,
            expires_at=datetime.now(UTC) + timedelta(seconds=ttl_s),
        )
        self.db.add(cmd)
        await self.db.flush()
        log.info(
            "edge_command_queued",
            command_id=str(cmd.id),
            node_id=str(node.id),
            kind=str(kind),
            job_id=str(job_id) if job_id else None,
        )
        return cmd

    # --------------------------------------------------------------- claim
    async def claim_for_node(
        self, node: EdgeNode, limit: int = MAX_COMMANDS_PER_HEARTBEAT
    ) -> list[EdgeCommand]:
        """Return pending work for this node and mark it dispatched.

        Also re-arms commands that were dispatched but never acknowledged —
        an agent that lost power mid-scan should get the work again rather
        than leaving the installer polling a job that will never finish.
        """
        now = datetime.now(UTC)
        await self._expire_stale(node, now)

        stale_dispatch = now - timedelta(seconds=DISPATCH_TIMEOUT_SECONDS)
        rows = list(
            (
                await self.db.execute(
                    select(EdgeCommand)
                    .where(
                        and_(
                            EdgeCommand.node_id == node.id,
                            EdgeCommand.expires_at > now,
                            or_(
                                EdgeCommand.status == str(EdgeCommandStatus.PENDING),
                                and_(
                                    EdgeCommand.status == str(EdgeCommandStatus.DISPATCHED),
                                    EdgeCommand.dispatched_at < stale_dispatch,
                                ),
                            ),
                        )
                    )
                    .order_by(EdgeCommand.created_at)
                    .limit(limit)
                )
            )
            .scalars()
            .all()
        )

        claimed: list[EdgeCommand] = []
        for cmd in rows:
            if cmd.attempts >= cmd.max_attempts:
                cmd.status = str(EdgeCommandStatus.FAILED)
                cmd.error = f"Abandoned after {cmd.attempts} delivery attempts."
                cmd.completed_at = now
                continue
            cmd.status = str(EdgeCommandStatus.DISPATCHED)
            cmd.dispatched_at = now
            cmd.attempts += 1
            claimed.append(cmd)

        if rows:
            await self.db.flush()
        return claimed

    async def _expire_stale(self, node: EdgeNode, now: datetime) -> None:
        await self.db.execute(
            update(EdgeCommand)
            .where(
                and_(
                    EdgeCommand.node_id == node.id,
                    EdgeCommand.expires_at <= now,
                    EdgeCommand.status.in_(
                        [str(EdgeCommandStatus.PENDING), str(EdgeCommandStatus.DISPATCHED)]
                    ),
                )
            )
            .values(
                status=str(EdgeCommandStatus.EXPIRED),
                completed_at=now,
                error="Command expired before the node collected or completed it.",
            )
        )

    # ----------------------------------------------------------- acknowledge
    async def get_for_node(
        self, command_id: uuid.UUID, node: EdgeNode
    ) -> EdgeCommand | None:
        """Fetch a command, scoped to the node that owns it.

        Node-scoped rather than merely org-scoped: a compromised node at one
        site must not be able to acknowledge or read work belonging to
        another site in the same organisation.
        """
        cmd = await self.db.get(EdgeCommand, command_id)
        if cmd is None or cmd.node_id != node.id:
            return None
        return cmd

    async def complete(
        self,
        cmd: EdgeCommand,
        *,
        ok: bool,
        result: dict[str, Any] | None = None,
        error: str | None = None,
    ) -> EdgeCommand:
        cmd.status = str(EdgeCommandStatus.SUCCEEDED if ok else EdgeCommandStatus.FAILED)
        cmd.result = result or {}
        cmd.error = (error or None) if not ok else None
        cmd.completed_at = datetime.now(UTC)
        await self.db.flush()
        log.info(
            "edge_command_completed",
            command_id=str(cmd.id),
            node_id=str(cmd.node_id),
            kind=cmd.kind,
            ok=ok,
        )
        return cmd

    # --------------------------------------------------------------- queries
    async def list_for_job(self, job_id: uuid.UUID) -> list[EdgeCommand]:
        return list(
            (
                await self.db.execute(
                    select(EdgeCommand)
                    .where(EdgeCommand.job_id == job_id)
                    .order_by(EdgeCommand.created_at)
                )
            )
            .scalars()
            .all()
        )

    @staticmethod
    def to_wire(cmd: EdgeCommand) -> dict[str, Any]:
        """Serialise for the heartbeat response.

        Field name ``command`` matches what the agent's dispatcher already
        keys on, so queued commands flow through the existing handler path
        instead of needing a parallel one.

        Credential material is stripped here, not merely left encrypted. The
        heartbeat is a high-frequency, widely-logged response; shipping the
        ciphertext in it puts a tenant-encrypted password into proxy logs,
        APM traces and crash dumps for no benefit. The node learns from
        ``credentials_via: "fetch"`` that it must call the credentials
        endpoint, which is single-use, node-scoped and expiring.
        """
        from app.services.device_provisioning import DeviceProvisioningService

        return {
            "command": cmd.kind,
            "command_id": str(cmd.id),
            "job_id": str(cmd.job_id) if cmd.job_id else None,
            "issued_at": cmd.created_at.isoformat() if cmd.created_at else None,
            "expires_at": cmd.expires_at.isoformat(),
            "params": DeviceProvisioningService.redact(cmd.payload),
        }
