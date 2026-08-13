"""Shared, restart-durable key/value state.

Several parts of the control plane need state that outlives a single request
but must be visible to *every* API replica: discovery job progress, edge
command queues, OTP challenges, rate-limit windows. Historically these lived
in module-level dicts, which quietly breaks the moment a second replica is
scheduled — a job started on pod A is a 404 on pod B.

Redis is already part of the deployed stack (``redis:7-alpine`` in
docker-compose, ``REDIS_URL`` injected into the api and notification-worker
containers), so this module wires up *that* dependency rather than
introducing a new state technology. When Redis is not configured — local
development and the test suite — an in-process backend with identical
semantics is used instead.

Eviction is a first-class concern. The deployed Redis runs with
``maxmemory-policy allkeys-lru``, so **any** key here can vanish before its
TTL. Callers must therefore treat a missing key as "expired / not found" and
map it to their normal not-found path, never as an internal error. Nothing
that must be durable (devices, channels, audit) belongs in this module — that
data goes to Postgres.
"""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any, Protocol

from app.core.config import settings
from app.core.logging import get_logger

log = get_logger(__name__)

DEFAULT_TTL_SECONDS = 3600


class SharedStore(Protocol):
    """Minimal async KV surface shared by both backends."""

    backend: str

    async def get_json(self, key: str) -> dict[str, Any] | None: ...

    async def set_json(
        self, key: str, value: dict[str, Any], ttl_s: int = DEFAULT_TTL_SECONDS
    ) -> None: ...

    async def delete(self, key: str) -> bool: ...

    async def list_json(self, prefix: str, limit: int = 200) -> list[dict[str, Any]]: ...

    async def hit_window(self, key: str, limit: int, window_s: int) -> tuple[bool, int]: ...

    async def close(self) -> None: ...


class MemoryStore:
    """In-process backend used for tests and single-replica local dev.

    Semantics match the Redis backend exactly, including TTL expiry, so a test
    that passes here is meaningful against the deployed backend. What it
    cannot emulate is cross-replica visibility — that is the entire reason the
    Redis backend exists.
    """

    backend = "memory"

    def __init__(self) -> None:
        self._values: dict[str, tuple[float, str]] = {}
        self._windows: dict[str, list[float]] = {}
        self._lock = asyncio.Lock()

    def _live(self, key: str) -> str | None:
        entry = self._values.get(key)
        if entry is None:
            return None
        expires_at, raw = entry
        if expires_at <= time.time():
            self._values.pop(key, None)
            return None
        return raw

    async def get_json(self, key: str) -> dict[str, Any] | None:
        async with self._lock:
            raw = self._live(key)
        return json.loads(raw) if raw is not None else None

    async def set_json(
        self, key: str, value: dict[str, Any], ttl_s: int = DEFAULT_TTL_SECONDS
    ) -> None:
        raw = json.dumps(value, default=str)
        async with self._lock:
            self._values[key] = (time.time() + ttl_s, raw)

    async def delete(self, key: str) -> bool:
        async with self._lock:
            return self._values.pop(key, None) is not None

    async def list_json(self, prefix: str, limit: int = 200) -> list[dict[str, Any]]:
        raws: list[str] = []
        async with self._lock:
            for key in list(self._values):
                if not key.startswith(prefix):
                    continue
                raw = self._live(key)
                if raw is not None:
                    raws.append(raw)
                if len(raws) >= limit:
                    break
        return [json.loads(r) for r in raws]

    async def hit_window(self, key: str, limit: int, window_s: int) -> tuple[bool, int]:
        now = time.time()
        async with self._lock:
            bucket = [t for t in self._windows.get(key, []) if now - t < window_s]
            if len(bucket) >= limit:
                self._windows[key] = bucket
                return False, 0
            bucket.append(now)
            self._windows[key] = bucket
            return True, limit - len(bucket)

    async def close(self) -> None:
        self._values.clear()
        self._windows.clear()


class RedisStore:
    """Redis backend. Used whenever ``REDIS_ENABLED`` is set.

    Every operation degrades gracefully: if Redis is unreachable the call is
    logged and the caller sees the same result it would see for a missing key.
    A discovery poll returning "not found" during a Redis outage is a far
    better failure mode than a 500 on an installer's phone mid-survey.
    """

    backend = "redis"

    def __init__(self, url: str) -> None:
        import redis.asyncio as aioredis  # imported lazily; optional at runtime

        self._redis = aioredis.from_url(url, encoding="utf-8", decode_responses=True)

    async def get_json(self, key: str) -> dict[str, Any] | None:
        try:
            raw = await self._redis.get(key)
        except Exception:  # pragma: no cover - requires a live Redis to fail
            log.warning("shared_state_get_failed", key=key, exc_info=True)
            return None
        if raw is None:
            return None
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            log.warning("shared_state_corrupt_value", key=key)
            return None

    async def set_json(
        self, key: str, value: dict[str, Any], ttl_s: int = DEFAULT_TTL_SECONDS
    ) -> None:
        try:
            await self._redis.set(key, json.dumps(value, default=str), ex=ttl_s)
        except Exception:  # pragma: no cover - requires a live Redis to fail
            log.warning("shared_state_set_failed", key=key, exc_info=True)

    async def delete(self, key: str) -> bool:
        try:
            return bool(await self._redis.delete(key))
        except Exception:  # pragma: no cover - requires a live Redis to fail
            log.warning("shared_state_delete_failed", key=key, exc_info=True)
            return False

    async def list_json(self, prefix: str, limit: int = 200) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        try:
            async for key in self._redis.scan_iter(match=f"{prefix}*", count=100):
                value = await self.get_json(key)
                if value is not None:
                    out.append(value)
                if len(out) >= limit:
                    break
        except Exception:  # pragma: no cover - requires a live Redis to fail
            log.warning("shared_state_scan_failed", prefix=prefix, exc_info=True)
        return out

    async def hit_window(self, key: str, limit: int, window_s: int) -> tuple[bool, int]:
        """Sliding window via a sorted set of request timestamps."""
        now = time.time()
        member = f"{now:.6f}:{id(self)}"
        try:
            pipe = self._redis.pipeline()
            pipe.zremrangebyscore(key, 0, now - window_s)
            pipe.zadd(key, {member: now})
            pipe.zcard(key)
            pipe.expire(key, window_s)
            _, _, count, _ = await pipe.execute()
        except Exception:  # pragma: no cover - requires a live Redis to fail
            log.warning("shared_state_window_failed", key=key, exc_info=True)
            return True, limit  # fail open: never lock users out on a cache outage
        if count > limit:
            try:
                await self._redis.zrem(key, member)
            except Exception:  # pragma: no cover
                pass
            return False, 0
        return True, limit - int(count)

    async def close(self) -> None:
        try:
            await self._redis.aclose()
        except Exception:  # pragma: no cover
            pass


_store: SharedStore | None = None


def get_store() -> SharedStore:
    """Process-wide shared store singleton.

    Redis when ``REDIS_ENABLED`` is on and the client imports cleanly,
    in-process otherwise. The choice is logged once so an operator can tell
    from the startup log which backend a pod actually got — a silent fallback
    to memory in production would reintroduce exactly the bug this module
    exists to fix.
    """
    global _store
    if _store is not None:
        return _store
    if settings.REDIS_ENABLED:
        try:
            _store = RedisStore(settings.REDIS_URL)
            log.info("shared_state_backend", backend="redis")
            return _store
        except Exception:
            log.error("shared_state_redis_unavailable_falling_back", exc_info=True)
    _store = MemoryStore()
    log.info("shared_state_backend", backend="memory")
    return _store


def set_store(store: SharedStore | None) -> None:
    """Override the singleton. Tests use this to get a clean store per case."""
    global _store
    _store = store


async def reset_store() -> None:
    """Dispose of the active store (application shutdown, test teardown)."""
    global _store
    if _store is not None:
        await _store.close()
    _store = None
