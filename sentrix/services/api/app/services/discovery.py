"""Discovery job lifecycle.

Discovery used to live in a module-level dict inside the devices endpoint,
which had two defects that this service exists to remove:

1. **Cross-tenant reads.** The poll handler looked jobs up by id alone. Any
   authenticated caller holding (or guessing) a job UUID could read another
   organisation's scan results — camera IPs, MAC addresses, model strings.
   Every read here is tenant-scoped, and a foreign job is reported exactly
   like a missing one so the response cannot be used to prove a job exists.

2. **State that dies with the process.** A job started on one API replica was
   invisible to every other replica and lost on restart. Jobs now live in the
   shared store (Redis in deployment) so progress survives both.

Job records are deliberately short-lived and eviction-tolerant: the deployed
Redis runs ``allkeys-lru`` and can drop a key before its TTL. A vanished job
is reported as expired, never as an error. Anything that must outlive the scan
is written to Postgres by the onboarding path instead.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from app.core.config import settings
from app.core.logging import get_logger
from app.core.shared_state import SharedStore, get_store

log = get_logger(__name__)

KEY_PREFIX = "sentrix:discovery:job:"


class DiscoveryStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"


class DiscoverySource(StrEnum):
    """Where the scan actually executes.

    ``cloud`` is the legacy in-process path, only useful when the API can
    reach the camera network directly (lab setups). ``edge`` dispatches the
    scan to an enrolled edge node, which is the only path that works for a
    real customer site behind NAT.
    """

    CLOUD = "cloud"
    EDGE = "edge"


def _now() -> str:
    return datetime.now(UTC).isoformat()


class DiscoveryJobService:
    """Tenant-scoped CRUD over discovery job records."""

    def __init__(self, store: SharedStore | None = None) -> None:
        self._store = store or get_store()
        self._ttl = settings.DISCOVERY_JOB_TTL_SECONDS

    @staticmethod
    def key(job_id: uuid.UUID | str) -> str:
        return f"{KEY_PREFIX}{job_id}"

    async def create(
        self,
        *,
        org_id: uuid.UUID,
        site_id: uuid.UUID,
        source: DiscoverySource,
        subnets: list[str] | None = None,
        edge_node_id: uuid.UUID | None = None,
        requested_by: uuid.UUID | None = None,
    ) -> dict[str, Any]:
        job_id = uuid.uuid4()
        job: dict[str, Any] = {
            "job_id": str(job_id),
            "org_id": str(org_id),
            "site_id": str(site_id),
            "source": str(source),
            "edge_node_id": str(edge_node_id) if edge_node_id else None,
            "requested_by": str(requested_by) if requested_by else None,
            "subnets": subnets or [],
            "status": str(DiscoveryStatus.QUEUED if source is DiscoverySource.EDGE
                          else DiscoveryStatus.RUNNING),
            "started_at": _now(),
            "finished_at": None,
            "updated_at": _now(),
            "scanned_hosts": 0,
            "found": [],
            "error": None,
        }
        await self._store.set_json(self.key(job_id), job, ttl_s=self._ttl)
        return job

    async def get(self, job_id: uuid.UUID | str, org_id: uuid.UUID) -> dict[str, Any] | None:
        """Return the job only if it belongs to ``org_id``.

        A job owned by another organisation returns ``None`` — identical to a
        job that never existed — so callers cannot distinguish the two.
        """
        job = await self._store.get_json(self.key(job_id))
        if job is None:
            return None
        if job.get("org_id") != str(org_id):
            log.warning(
                "discovery_job_cross_tenant_read_blocked",
                job_id=str(job_id),
                requesting_org=str(org_id),
            )
            return None
        return job

    async def get_unscoped(self, job_id: uuid.UUID | str) -> dict[str, Any] | None:
        """Internal lookup with no tenant check.

        Only for trusted server-side callers that have already established
        which node/organisation the job belongs to (the edge result ingest
        path). Never call this from a user-facing handler.
        """
        return await self._store.get_json(self.key(job_id))

    async def save(self, job: dict[str, Any]) -> None:
        job["updated_at"] = _now()
        await self._store.set_json(self.key(job["job_id"]), job, ttl_s=self._ttl)

    async def patch(self, job_id: uuid.UUID | str, **fields: Any) -> dict[str, Any] | None:
        """Read-modify-write a job. Returns ``None`` if it expired mid-scan."""
        job = await self._store.get_json(self.key(job_id))
        if job is None:
            return None
        job.update(fields)
        await self.save(job)
        return job

    async def mark_running(self, job_id: uuid.UUID | str) -> dict[str, Any] | None:
        return await self.patch(job_id, status=str(DiscoveryStatus.RUNNING))

    async def complete(
        self,
        job_id: uuid.UUID | str,
        *,
        found: list[dict[str, Any]],
        scanned_hosts: int | None = None,
        error: str | None = None,
    ) -> dict[str, Any] | None:
        fields: dict[str, Any] = {
            "status": str(DiscoveryStatus.COMPLETED),
            "found": sorted(found, key=lambda d: -(d.get("confidence") or 0)),
            "finished_at": _now(),
        }
        if scanned_hosts is not None:
            fields["scanned_hosts"] = scanned_hosts
        if error:
            fields["error"] = error[:300]
        return await self.patch(job_id, **fields)

    async def fail(self, job_id: uuid.UUID | str, error: str) -> dict[str, Any] | None:
        return await self.patch(
            job_id,
            status=str(DiscoveryStatus.FAILED),
            error=error[:300],
            finished_at=_now(),
        )

    async def list_for_org(
        self, org_id: uuid.UUID, *, site_id: uuid.UUID | None = None, limit: int = 50
    ) -> list[dict[str, Any]]:
        jobs = await self._store.list_json(KEY_PREFIX, limit=500)
        out = [j for j in jobs if j.get("org_id") == str(org_id)]
        if site_id is not None:
            out = [j for j in out if j.get("site_id") == str(site_id)]
        out.sort(key=lambda j: j.get("started_at") or "", reverse=True)
        return out[:limit]

    async def delete(self, job_id: uuid.UUID | str, org_id: uuid.UUID) -> bool:
        job = await self.get(job_id, org_id)
        if job is None:
            return False
        return await self._store.delete(self.key(job_id))
