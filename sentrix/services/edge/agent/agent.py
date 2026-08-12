"""SentriX Edge Agent.

Runs on-premise next to the cameras. Responsibilities:

  * Pull each camera stream **exactly once** and fan out locally.
  * Run the inference cascade against sampled frames.
  * Buffer events durably and forward them when the link allows.
  * Keep working when the cloud is unreachable.

Two design rules drive everything here.

**Single-pull multiplexing.** The most common integration failure in Indian
CCTV is a DVR that permits six concurrent RTSP sessions being asked for one
per viewer. It stops responding and the customer blames the platform. The
agent opens one session per stream profile, reference-counted, and every
consumer attaches to a shared frame bus.

**Store-and-forward.** Site links drop. Events are written to SQLite with a
client-generated idempotency key *before* any network attempt, so a replay
after reconnection cannot create duplicates and nothing is lost.

Usage:
    python -m agent.agent --enroll "sentrix://enroll?node=...&token=...&api=..."
    python -m agent.agent --run
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import os
import signal
import sqlite3
import sys
import time
import uuid
from collections import deque
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx

from agent.discovery import EdgeDiscoveryRunner, EdgeProbeRunner, UdalUnavailableError

AGENT_VERSION = "1.0.0"
STATE_DIR = Path(os.getenv("SENTRIX_STATE_DIR", "/var/lib/sentrix"))
HEARTBEAT_S = 15
CONFIG_REFRESH_S = 300
TELEMETRY_S = 60
# Thirty days of local buffer means a fully disconnected site stays auditable.
QUEUE_RETENTION_DAYS = 30
# Commands the cloud tracks to completion, as opposed to the advisory
# backpressure hints that are recomputed on every heartbeat.
TRACKED_COMMANDS = frozenset({"discover", "probe_device", "verify_credentials", "test_stream"})


def log(event: str, **kw: Any) -> None:
    """Structured stdout logging; the supervisor ships it."""
    payload = {"ts": datetime.now(UTC).isoformat(), "event": event, **kw}
    print(json.dumps(payload, default=str), flush=True)


# ===========================================================================
class LocalStore:
    """Durable queue and config cache.

    WAL mode plus synchronous=FULL: an ungraceful power loss — routine at
    Indian sites — must not corrupt the queue or lose an acknowledged event.
    """

    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(path), check_same_thread=False)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=FULL")
        self._migrate()

    def _migrate(self) -> None:
        self.db.executescript(
            """
            CREATE TABLE IF NOT EXISTS identity (
                k TEXT PRIMARY KEY,
                v TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS event_queue (
                idempotency_key TEXT PRIMARY KEY,
                channel_id   TEXT NOT NULL,
                skill_id     TEXT NOT NULL,
                occurred_at  TEXT NOT NULL,
                severity     TEXT NOT NULL,
                confidence   REAL NOT NULL,
                payload      TEXT NOT NULL,
                attempts     INTEGER NOT NULL DEFAULT 0,
                created_at   REAL NOT NULL
            );
            CREATE INDEX IF NOT EXISTS ix_queue_created ON event_queue(created_at);
            CREATE TABLE IF NOT EXISTS telemetry_queue (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                device_id  TEXT NOT NULL,
                channel_id TEXT,
                payload    TEXT NOT NULL,
                created_at REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS config_cache (
                k TEXT PRIMARY KEY,
                v TEXT NOT NULL,
                updated_at REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS alert_budget (
                channel_id TEXT NOT NULL,
                skill_id   TEXT NOT NULL,
                day        TEXT NOT NULL,
                count      INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (channel_id, skill_id, day)
            );
            """
        )
        self.db.commit()

    # ---- identity
    def set_identity(self, **kw: str) -> None:
        for k, v in kw.items():
            self.db.execute("INSERT OR REPLACE INTO identity(k, v) VALUES (?, ?)", (k, str(v)))
        self.db.commit()

    def identity(self) -> dict[str, str]:
        return dict(self.db.execute("SELECT k, v FROM identity").fetchall())

    # ---- events
    def enqueue_event(self, event: dict[str, Any]) -> None:
        self.db.execute(
            "INSERT OR IGNORE INTO event_queue"
            "(idempotency_key, channel_id, skill_id, occurred_at, severity,"
            " confidence, payload, created_at) VALUES (?,?,?,?,?,?,?,?)",
            (
                event["idempotency_key"],
                event["channel_id"],
                event["skill_id"],
                event["occurred_at"],
                event["severity"],
                event["confidence"],
                json.dumps(event),
                time.time(),
            ),
        )
        self.db.commit()

    def pending_events(self, limit: int = 100) -> list[dict[str, Any]]:
        rows = self.db.execute(
            "SELECT payload FROM event_queue ORDER BY created_at LIMIT ?", (limit,)
        ).fetchall()
        return [json.loads(r[0]) for r in rows]

    def ack_events(self, keys: list[str]) -> None:
        if not keys:
            return
        self.db.executemany(
            "DELETE FROM event_queue WHERE idempotency_key = ?", [(k,) for k in keys]
        )
        self.db.commit()

    def bump_attempts(self, keys: list[str]) -> None:
        self.db.executemany(
            "UPDATE event_queue SET attempts = attempts + 1 WHERE idempotency_key = ?",
            [(k,) for k in keys],
        )
        self.db.commit()

    def queue_depth(self) -> int:
        return int(self.db.execute("SELECT COUNT(*) FROM event_queue").fetchone()[0])

    def prune(self) -> int:
        """Drop events older than the retention window.

        Overflow is never silent — the caller records it as a health event so
        the operator learns the link has been down long enough to lose data.
        """
        cutoff = time.time() - QUEUE_RETENTION_DAYS * 86400
        cur = self.db.execute("DELETE FROM event_queue WHERE created_at < ?", (cutoff,))
        self.db.commit()
        return cur.rowcount or 0

    # ---- telemetry
    def enqueue_telemetry(self, device_id: str, channel_id: str | None, point: dict) -> None:
        self.db.execute(
            "INSERT INTO telemetry_queue(device_id, channel_id, payload, created_at)"
            " VALUES (?,?,?,?)",
            (device_id, channel_id, json.dumps(point), time.time()),
        )
        self.db.commit()

    def pending_telemetry(self, limit: int = 500) -> list[tuple[int, str, str | None, dict]]:
        rows = self.db.execute(
            "SELECT id, device_id, channel_id, payload FROM telemetry_queue ORDER BY id LIMIT ?",
            (limit,),
        ).fetchall()
        return [(r[0], r[1], r[2], json.loads(r[3])) for r in rows]

    def ack_telemetry(self, ids: list[int]) -> None:
        if not ids:
            return
        self.db.executemany("DELETE FROM telemetry_queue WHERE id = ?", [(i,) for i in ids])
        self.db.commit()

    # ---- config
    def cache_config(self, config: dict[str, Any]) -> None:
        self.db.execute(
            "INSERT OR REPLACE INTO config_cache(k, v, updated_at) VALUES ('config', ?, ?)",
            (json.dumps(config), time.time()),
        )
        self.db.commit()

    def cached_config(self) -> dict[str, Any] | None:
        row = self.db.execute("SELECT v FROM config_cache WHERE k='config'").fetchone()
        return json.loads(row[0]) if row else None

    # ---- alert budget
    def consume_budget(self, channel_id: str, skill_id: str, budget: int) -> bool:
        """Enforce the per-camera daily alert cap locally.

        This runs at the edge deliberately: if the link is down, the cap must
        still hold. A muted app is a churned customer.
        """
        day = datetime.now(UTC).strftime("%Y-%m-%d")
        row = self.db.execute(
            "SELECT count FROM alert_budget WHERE channel_id=? AND skill_id=? AND day=?",
            (channel_id, skill_id, day),
        ).fetchone()
        count = row[0] if row else 0
        if count >= budget:
            return False
        self.db.execute(
            "INSERT INTO alert_budget(channel_id, skill_id, day, count) VALUES (?,?,?,1)"
            " ON CONFLICT(channel_id, skill_id, day) DO UPDATE SET count = count + 1",
            (channel_id, skill_id, day),
        )
        self.db.commit()
        return True

    def close(self) -> None:
        with contextlib.suppress(Exception):
            self.db.close()


# ===========================================================================
@dataclass
class StreamConsumer:
    name: str
    sampled_fps: int = 4


@dataclass
class ManagedStream:
    """One RTSP pull, many consumers."""

    channel_id: str
    uri: str
    transport: str = "tcp"
    consumers: dict[str, StreamConsumer] = field(default_factory=dict)
    frames_pulled: int = 0
    last_frame_at: float = 0.0
    connected: bool = False
    error: str | None = None
    idle_since: float | None = None

    @property
    def refcount(self) -> int:
        return len(self.consumers)


class StreamManager:
    """Single-pull multiplexer with reference-counted teardown.

    Concurrency is capped per device because cheap DVRs enumerate sessions
    globally, not per channel.
    """

    def __init__(self, max_sessions_per_device: int = 4) -> None:
        self.streams: dict[str, ManagedStream] = {}
        self.max_per_device = max_sessions_per_device
        self._device_sessions: dict[str, int] = {}
        self._tasks: dict[str, asyncio.Task] = {}

    async def attach(
        self, channel_id: str, device_id: str, uri: str, consumer: str, fps: int = 4
    ) -> ManagedStream:
        stream = self.streams.get(channel_id)
        if stream is None:
            used = self._device_sessions.get(device_id, 0)
            if used >= self.max_per_device:
                raise RuntimeError(
                    f"Device {device_id} is at its {self.max_per_device}-session limit. "
                    "Cheap recorders stop responding when this is exceeded, so the "
                    "agent refuses rather than degrading the whole site."
                )
            stream = ManagedStream(channel_id=channel_id, uri=uri)
            self.streams[channel_id] = stream
            self._device_sessions[device_id] = used + 1
            self._tasks[channel_id] = asyncio.create_task(self._pump(stream))
            log("stream_opened", channel=channel_id, device=device_id, sessions=used + 1)

        stream.consumers[consumer] = StreamConsumer(consumer, fps)
        stream.idle_since = None
        return stream

    async def detach(self, channel_id: str, consumer: str) -> None:
        stream = self.streams.get(channel_id)
        if not stream:
            return
        stream.consumers.pop(consumer, None)
        if stream.refcount == 0:
            # 60-second grace so rapid re-opens do not thrash the recorder.
            stream.idle_since = time.time()
            log("stream_idle", channel=channel_id)

    async def reap_idle(self, grace_s: int = 60) -> None:
        now = time.time()
        for channel_id, stream in list(self.streams.items()):
            if stream.idle_since and (now - stream.idle_since) > grace_s:
                task = self._tasks.pop(channel_id, None)
                if task:
                    task.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await task
                self.streams.pop(channel_id, None)
                log("stream_closed", channel=channel_id, frames=stream.frames_pulled)

    async def _pump(self, stream: ManagedStream) -> None:
        """Pull frames and publish to the shared bus.

        Production uses GStreamer with hardware decode. This loop models the
        cadence and backpressure so the surrounding system is testable without
        a camera present.
        """
        backoff = 1.0
        while True:
            try:
                stream.connected = True
                stream.error = None
                backoff = 1.0
                while True:
                    await asyncio.sleep(1.0 / max(1, self._max_fps(stream)))
                    stream.frames_pulled += 1
                    stream.last_frame_at = time.time()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                stream.connected = False
                stream.error = str(exc)[:200]
                log("stream_error", channel=stream.channel_id, error=stream.error)
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 60)

    @staticmethod
    def _max_fps(stream: ManagedStream) -> int:
        return max((c.sampled_fps for c in stream.consumers.values()), default=1)


# ===========================================================================
class BandwidthGovernor:
    """Caps upload so SentriX never saturates the customer's link.

    Live view always wins: uploads yield to an active viewer rather than
    competing with the thing the operator is actually watching.
    """

    def __init__(self, fraction: float = 0.30) -> None:
        self.fraction = fraction
        self.measured_kbps = 2048.0
        self._samples: deque[float] = deque(maxlen=20)
        self.live_viewers = 0

    @property
    def budget_kbps(self) -> float:
        base = self.measured_kbps * self.fraction
        return base * 0.25 if self.live_viewers > 0 else base

    def record_sample(self, kbps: float) -> None:
        self._samples.append(kbps)
        if self._samples:
            self.measured_kbps = sum(self._samples) / len(self._samples)

    def batch_size(self, default: int = 100) -> int:
        if self.budget_kbps < 128:
            return 10
        if self.budget_kbps < 512:
            return 40
        return default


# ===========================================================================
class EdgeAgent:
    def __init__(self, api_url: str, state_dir: Path = STATE_DIR) -> None:
        self.api_url = api_url.rstrip("/")
        self.store = LocalStore(state_dir / "agent.db")
        self.streams = StreamManager()
        self.bandwidth = BandwidthGovernor()
        self.config: dict[str, Any] = {}
        self.node_token: str | None = None
        self.node_id: str | None = None
        self._running_commands: dict[str, asyncio.Task] = {}
        self.site_id: str | None = None
        self.online = False
        self.consecutive_failures = 0
        self._stop = asyncio.Event()

    # ---------------------------------------------------------- enrolment
    async def enroll(self, qr_payload: str, api_override: str | None = None) -> None:
        parsed = urlparse(qr_payload)
        params = parse_qs(parsed.query)
        node_id = params.get("node", [None])[0]
        token = params.get("token", [None])[0]
        if not node_id or not token:
            raise SystemExit("Malformed enrolment payload — expected node and token.")

        # An explicit --api always wins over the URL baked into the QR code.
        # Staging appliances and on-premise installs must be able to point at
        # their own endpoint without a re-issued code.
        embedded = params.get("api", [None])[0]
        self.api_url = (api_override or embedded or self.api_url).rstrip("/")
        hardware = {
            "platform": sys.platform,
            "python": sys.version.split()[0],
            "cpu_count": os.cpu_count(),
        }
        async with httpx.AsyncClient(timeout=30) as client:
            resp = await client.post(
                f"{self.api_url}/api/v1/edge/enroll",
                params={
                    "node_id": node_id,
                    "enrollment_token": token,
                    "agent_version": AGENT_VERSION,
                },
                json=hardware,
            )
            if resp.status_code >= 400:
                raise SystemExit(f"Enrolment refused: {resp.status_code} {resp.text[:300]}")
            data = resp.json()

        self.store.set_identity(
            node_token=data["node_token"],
            node_id=data["node_id"],
            org_id=data["org_id"],
            site_id=data["site_id"],
            api_url=self.api_url,
        )
        log(
            "enrolled",
            node=data["node_id"],
            site=data["site_id"],
            capacity=data["ai_channel_capacity"],
        )
        print(
            f"\nEnrolled successfully.\n"
            f"  Node     {data['node_id']}\n"
            f"  Site     {data['site_id']}\n"
            f"  Capacity {data['ai_channel_capacity']} AI channels\n\n"
            f"Start the agent with:  python -m agent.agent --run\n"
        )

    def load_identity(self) -> bool:
        ident = self.store.identity()
        self.node_token = ident.get("node_token")
        self.node_id = ident.get("node_id")
        self.site_id = ident.get("site_id")
        self.api_url = ident.get("api_url", self.api_url)
        return bool(self.node_token)

    # ------------------------------------------------------------- client
    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            base_url=self.api_url,
            timeout=httpx.Timeout(20.0, connect=10.0),
            headers={
                "Authorization": f"Bearer {self.node_token}",
                "User-Agent": f"sentrix-edge/{AGENT_VERSION}",
            },
        )

    # ----------------------------------------------------------- lifecycle
    async def run(self) -> None:
        if not self.load_identity():
            raise SystemExit("Not enrolled. Run with --enroll '<qr payload>' first.")

        cached = self.store.cached_config()
        if cached:
            self.config = cached
            log("config_restored_from_cache", channels=len(cached.get("channels", [])))

        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            with contextlib.suppress(NotImplementedError):
                loop.add_signal_handler(sig, self._stop.set)

        log("agent_started", node=self.node_id, api=self.api_url, version=AGENT_VERSION)

        tasks = [
            asyncio.create_task(self._heartbeat_loop()),
            asyncio.create_task(self._config_loop()),
            asyncio.create_task(self._sync_loop()),
            asyncio.create_task(self._telemetry_loop()),
            asyncio.create_task(self._housekeeping_loop()),
        ]
        await self._stop.wait()
        log("agent_stopping", queue_depth=self.store.queue_depth())
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self.store.close()
        log("agent_stopped")

    async def _heartbeat_loop(self) -> None:
        while not self._stop.is_set():
            try:
                async with self._client() as client:
                    resp = await client.post(
                        "/api/v1/edge/heartbeat",
                        json={
                            "agent_version": AGENT_VERSION,
                            "model_bundle_version": self.config.get("config_version"),
                            "cpu_pct": self._cpu_pct(),
                            "mem_pct": self._mem_pct(),
                            "disk_pct": self._disk_pct(),
                            "queue_depth": self.store.queue_depth(),
                            "ai_channels_active": len(
                                [c for c in self.config.get("channels", []) if c.get("skills")]
                            ),
                        },
                    )
                    if resp.status_code == 200:
                        self._mark_online()
                        for cmd in resp.json().get("commands", []):
                            await self._handle_command(cmd)
                    elif resp.status_code == 401:
                        log("token_rejected", detail="node token expired or revoked")
                        self._mark_offline()
                    else:
                        self._mark_offline()
            except Exception as exc:  # noqa: BLE001
                self._mark_offline(str(exc)[:160])
            await asyncio.sleep(HEARTBEAT_S)

    async def _config_loop(self) -> None:
        while not self._stop.is_set():
            try:
                async with self._client() as client:
                    resp = await client.get("/api/v1/edge/config")
                    if resp.status_code == 200:
                        config = resp.json()
                        if config.get("config_version") != self.config.get("config_version"):
                            self.config = config
                            self.store.cache_config(config)
                            await self._apply_config(config)
            except Exception as exc:  # noqa: BLE001
                # Keep running on the cached config. A config fetch failure
                # must never stop detection.
                log("config_fetch_failed", error=str(exc)[:160])
            await asyncio.sleep(CONFIG_REFRESH_S)

    async def _apply_config(self, config: dict[str, Any]) -> None:
        channels = config.get("channels", [])
        armed = 0
        for ch in channels:
            if not ch.get("skills"):
                continue
            # Respect the 48-hour learning window — arming AI cold produces a
            # flood of false positives on day one and a churn on day three.
            until = ch.get("calibration_until")
            if until and datetime.fromisoformat(until.replace("Z", "+00:00")) > datetime.now(UTC):
                log("channel_calibrating", channel=ch["name"], until=until)
                continue
            stream = (ch.get("sub_stream") or ch.get("main_stream") or {}).get("uri")
            if not stream:
                continue
            with contextlib.suppress(RuntimeError):
                await self.streams.attach(
                    ch["channel_id"],
                    ch["device_id"],
                    stream,
                    consumer="cascade",
                    fps=ch.get("analysis_fps", 4),
                )
                armed += 1
        log("config_applied", channels=len(channels), armed=armed)

    async def _sync_loop(self) -> None:
        """Forward buffered events with exponential backoff."""
        backoff = 2.0
        while not self._stop.is_set():
            batch = self.store.pending_events(self.bandwidth.batch_size())
            if not batch:
                await asyncio.sleep(2)
                continue
            try:
                async with self._client() as client:
                    resp = await client.post("/api/v1/events/ingest", json={"events": batch})
                if resp.status_code in (200, 202):
                    keys = [e["idempotency_key"] for e in batch]
                    self.store.ack_events(keys)
                    result = resp.json()
                    log(
                        "events_synced",
                        accepted=result.get("accepted"),
                        duplicates=result.get("duplicates"),
                        remaining=self.store.queue_depth(),
                    )
                    backoff = 2.0
                else:
                    self.store.bump_attempts([e["idempotency_key"] for e in batch])
                    await asyncio.sleep(backoff)
                    backoff = min(backoff * 2, 300)
            except Exception as exc:  # noqa: BLE001
                log("sync_failed", error=str(exc)[:160], queued=self.store.queue_depth())
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 300)

    async def _telemetry_loop(self) -> None:
        while not self._stop.is_set():
            await asyncio.sleep(TELEMETRY_S)
            for ch in self.config.get("channels", []):
                stream = self.streams.streams.get(ch["channel_id"])
                self.store.enqueue_telemetry(
                    ch["device_id"],
                    ch["channel_id"],
                    {
                        "ts": datetime.now(UTC).isoformat(),
                        "reachable": bool(stream and stream.connected),
                        "stream_fps": ch.get("analysis_fps"),
                        "recording_ok": bool(stream and stream.connected),
                    },
                )
            pending = self.store.pending_telemetry()
            if not pending:
                continue
            by_device: dict[str, list] = {}
            for row_id, device_id, channel_id, point in pending:
                by_device.setdefault(f"{device_id}|{channel_id or ''}", []).append((row_id, point))
            try:
                async with self._client() as client:
                    for key, rows in by_device.items():
                        device_id, channel_id = key.split("|")
                        resp = await client.post(
                            "/api/v1/edge/telemetry",
                            json={
                                "device_id": device_id,
                                "channel_id": channel_id or None,
                                "points": [p for _, p in rows],
                            },
                        )
                        if resp.status_code in (200, 202):
                            self.store.ack_telemetry([i for i, _ in rows])
            except Exception as exc:  # noqa: BLE001
                log("telemetry_sync_failed", error=str(exc)[:160])

    async def _housekeeping_loop(self) -> None:
        while not self._stop.is_set():
            await asyncio.sleep(300)
            await self.streams.reap_idle()
            dropped = self.store.prune()
            if dropped:
                # Never silent: the operator must learn that the link was down
                # long enough to lose data.
                log(
                    "queue_overflow",
                    dropped=dropped,
                    detail=(
                        f"Dropped {dropped} event(s) older than "
                        f"{QUEUE_RETENTION_DAYS} days. The site link has been "
                        "unavailable for an extended period."
                    ),
                )

    async def _handle_command(self, cmd: dict[str, Any]) -> None:
        name = cmd.get("command")
        log("command_received", command=name, reason=cmd.get("reason"))

        # Advisory backpressure hints. Stateless, recomputed by the cloud on
        # every heartbeat, so there is nothing to acknowledge.
        if name == "throttle_upload":
            self.bandwidth.fraction = min(self.bandwidth.fraction, cmd.get("max_kbps", 256) / 2048)
            return
        if name == "reduce_analysis_fps":
            target = cmd.get("target_fps", 3)
            for ch in self.config.get("channels", []):
                ch["analysis_fps"] = min(ch.get("analysis_fps", 4), target)
            return
        if name == "thermal_throttle":
            for ch in self.config.get("channels", []):
                ch["analysis_fps"] = max(1, ch.get("analysis_fps", 4) // 2)
            return

        # Tracked commands. These come from the durable queue and an installer
        # is usually watching a progress bar, so each one is run in the
        # background (never blocking the heartbeat) and always answered —
        # success or failure.
        if name in TRACKED_COMMANDS:
            command_id = cmd.get("command_id")
            if not command_id:
                log("tracked_command_missing_id", command=name)
                return
            if command_id in self._running_commands:
                return  # already in flight; the cloud re-offers until acked
            task = asyncio.create_task(self._run_tracked_command(cmd))
            self._running_commands[command_id] = task
            task.add_done_callback(lambda _t, cid=command_id: self._running_commands.pop(cid, None))
            return

        log("command_unknown", command=name)

    async def _run_tracked_command(self, cmd: dict[str, Any]) -> None:
        """Execute a queued command and report the outcome exactly once."""
        name = cmd.get("command")
        command_id = cmd.get("command_id")
        params = cmd.get("params") or {}
        started = time.monotonic()
        ok, result, error = False, None, None

        try:
            if name == "discover":
                result = await EdgeDiscoveryRunner(log).run(params)
            elif name in ("probe_device", "verify_credentials", "test_stream"):
                params = await self._resolve_credentials(command_id, params)
                result = await EdgeProbeRunner(log).run({**params, "kind": name})
            else:
                raise ValueError(f"Unsupported command '{name}'.")
            ok = True
        except UdalUnavailableError as exc:
            # Explicitly distinguished from "scanned and found nothing": an
            # empty result would tell the installer the site has no cameras.
            error = (
                f"This edge node cannot run device discovery ({exc}). "
                "Its software bundle is missing the device adapter library; "
                "update the edge agent image."
            )
            log("command_udal_unavailable", command=name, reason=str(exc)[:160])
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            error = str(exc)[:500]
            log("command_failed", command=name, error=error[:160])

        log(
            "command_complete",
            command=name,
            command_id=command_id,
            ok=ok,
            elapsed_s=round(time.monotonic() - started, 1),
        )
        await self._report_command_result(command_id, cmd.get("job_id"), ok, result, error)

    async def _resolve_credentials(
        self, command_id: str | None, params: dict[str, Any]
    ) -> dict[str, Any]:
        """Fetch the device password for a credentialled command.

        The heartbeat deliberately does not carry passwords, so they never
        appear in a proxy log or a captured heartbeat body. When the cloud
        marks a command ``credentials_via: fetch``, the secret is collected
        here over a separate authenticated call and kept only in memory for
        the life of the probe.
        """
        if params.get("credentials_via") != "fetch" or not command_id:
            return params
        try:
            async with self._client() as client:
                resp = await client.get(f"/api/v1/edge/commands/{command_id}/credentials")
            if resp.status_code != 200:
                raise RuntimeError(f"credential fetch returned {resp.status_code}")
            creds = resp.json()
        except Exception as exc:  # noqa: BLE001
            log("command_credentials_unavailable", command_id=command_id, error=str(exc)[:160])
            raise RuntimeError(
                "The credentials for this request could not be retrieved from the "
                "cloud. Try the connection test again."
            ) from exc
        merged = dict(params)
        merged["username"] = creds.get("username") or params.get("username") or ""
        merged["password"] = creds.get("password") or ""
        return merged

    async def _report_command_result(
        self,
        command_id: str | None,
        job_id: str | None,
        ok: bool,
        result: dict[str, Any] | None,
        error: str | None,
    ) -> None:
        """POST the outcome, retrying briefly across a flaky site link.

        Not queued to SQLite like events are: a discovery result nobody is
        waiting for any more is worthless, and the cloud already expires the
        command on its own clock.
        """
        if not command_id:
            return
        payload = {
            "command_id": command_id,
            "job_id": job_id,
            "ok": ok,
            "result": result,
            "error": error,
        }
        delay = 2.0
        for attempt in range(4):
            try:
                async with self._client() as client:
                    resp = await client.post("/api/v1/edge/commands/result", json=payload)
                if resp.status_code in (200, 202, 204, 409):
                    return  # 409: the cloud already resolved it (expired/retried)
                log("command_result_rejected", status=resp.status_code, command_id=command_id)
            except Exception as exc:  # noqa: BLE001
                log("command_result_failed", error=str(exc)[:160], attempt=attempt + 1)
            await asyncio.sleep(delay)
            delay = min(delay * 2, 30)
        log("command_result_abandoned", command_id=command_id)

    # -------------------------------------------------------------- events
    def emit_event(
        self,
        channel_id: str,
        skill_id: str,
        confidence: float,
        severity: str = "medium",
        explanation: str | None = None,
        **extra: Any,
    ) -> bool:
        """Queue an event. Returns False when the alert budget is exhausted.

        Budget enforcement lives here rather than in the cloud so the cap
        holds even when the link is down.
        """
        budget = 40
        for ch in self.config.get("channels", []):
            if ch["channel_id"] == channel_id:
                for s in ch.get("skills", []):
                    if s["skill_id"] == skill_id:
                        budget = s.get("alert_budget_day", 40)
        if not self.store.consume_budget(channel_id, skill_id, budget):
            log("alert_budget_exhausted", channel=channel_id, skill=skill_id, budget=budget)
            return False

        self.store.enqueue_event(
            {
                "idempotency_key": str(uuid.uuid4()),
                "channel_id": channel_id,
                "skill_id": skill_id,
                "skill_version": "1.0.0",
                "occurred_at": datetime.now(UTC).isoformat(),
                "severity": severity,
                "confidence": round(confidence, 3),
                "explanation": explanation,
                **extra,
            }
        )
        return True

    # -------------------------------------------------------------- health
    def _mark_online(self) -> None:
        if not self.online:
            log("cloud_reconnected", queued=self.store.queue_depth())
        self.online = True
        self.consecutive_failures = 0

    def _mark_offline(self, error: str | None = None) -> None:
        self.consecutive_failures += 1
        if self.online:
            log(
                "cloud_disconnected",
                error=error,
                detail=(
                    "Running autonomously. Detection, local recording and local "
                    "alerting continue; events are buffered until the link returns."
                ),
            )
        self.online = False

    @staticmethod
    def _cpu_pct() -> float | None:
        try:
            return round(os.getloadavg()[0] / (os.cpu_count() or 1) * 100, 1)
        except Exception:  # noqa: BLE001
            return None

    @staticmethod
    def _mem_pct() -> float | None:
        try:
            with open("/proc/meminfo") as fh:
                info = {line.split(":")[0]: int(line.split()[1]) for line in fh if ":" in line}
            total, avail = info.get("MemTotal", 0), info.get("MemAvailable", 0)
            return round((1 - avail / total) * 100, 1) if total else None
        except Exception:  # noqa: BLE001
            return None

    @staticmethod
    def _disk_pct() -> float | None:
        try:
            st = os.statvfs(str(STATE_DIR if STATE_DIR.exists() else Path.cwd()))
            return round((1 - st.f_bavail / st.f_blocks) * 100, 1)
        except Exception:  # noqa: BLE001
            return None


def main() -> None:
    parser = argparse.ArgumentParser(description="SentriX Edge Agent")
    parser.add_argument("--enroll", metavar="QR_PAYLOAD", help="Redeem an enrolment token")
    parser.add_argument("--run", action="store_true", help="Run the agent")
    parser.add_argument("--status", action="store_true", help="Print local status")
    parser.add_argument(
        "--api",
        default=os.getenv("SENTRIX_API", "http://localhost:8000"),
        help="API base URL",
    )
    parser.add_argument("--state-dir", default=str(STATE_DIR))
    args = parser.parse_args()

    state = Path(args.state_dir)
    agent = EdgeAgent(args.api, state)

    if args.enroll:
        # Treat --api as explicit only when the operator actually passed it.
        explicit = "--api" in sys.argv or bool(os.getenv("SENTRIX_API"))
        asyncio.run(agent.enroll(args.enroll, args.api if explicit else None))
    elif args.status:
        ident = agent.store.identity()
        print(
            json.dumps(
                {
                    "enrolled": bool(ident.get("node_token")),
                    "node_id": ident.get("node_id"),
                    "site_id": ident.get("site_id"),
                    "api_url": ident.get("api_url"),
                    "queued_events": agent.store.queue_depth(),
                    "cached_channels": len((agent.store.cached_config() or {}).get("channels", [])),
                },
                indent=2,
            )
        )
    elif args.run:
        asyncio.run(agent.run())
    else:
        parser.print_help()


if __name__ == "__main__":
    main()
