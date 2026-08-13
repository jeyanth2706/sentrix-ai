"""Device liveness reconciliation.

The gap this closes: a device's ``state`` only ever changed when something
actively touched it — an edge telemetry batch, a manual probe, a connectivity
test. A camera whose edge node stops reporting therefore stayed ``active``
forever, and the dashboard slowly turned into a list of assertions nobody had
checked. "Last seen 6 days ago" next to a green ACTIVE badge is worse than no
badge at all.

What this service does is narrow on purpose. It reconciles what the platform
*already knows* — last telemetry, last heartbeat of the owning edge node,
stored channel state — into an honest online/offline verdict. It does not
contact cameras. Reaching a camera requires the edge node, that path already
exists (``POST /devices/{id}/test-connectivity``), and duplicating it here
would be a second, competing device-communication channel.

Everything reported is derived from a stored observation. Where a metric was
never collected, the result says ``unknown`` and names the reason, rather
than defaulting to a comfortable zero.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import and_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.logging import get_logger
from app.models.device import Channel, Device, DeviceTelemetry, EdgeNode
from app.models.enums import DeviceState
from app.services.health import humanise_duration

log = get_logger(__name__)

# A device is considered stale once nothing has observed it for this long.
# Telemetry arrives on the edge batch cadence, so this is deliberately several
# multiples of it: flapping a device offline on one missed batch would train
# operators to ignore the state field entirely.
STALE_AFTER = timedelta(minutes=15)

# The edge node heartbeat window used elsewhere in the platform. A node quiet
# for longer than this cannot be vouching for its devices.
NODE_ONLINE_WINDOW = timedelta(seconds=90)

# States the reconciler will never touch. A decommissioned device must not be
# resurrected, and a device mid-onboarding is not yet claiming to be online.
TERMINAL_STATES = frozenset(
    {
        DeviceState.DECOMMISSIONED,
        DeviceState.DISCOVERED,
        DeviceState.CLAIMED,
        DeviceState.AUTHENTICATING,
        DeviceState.CONFIGURING,
    }
)

UNKNOWN = "unknown"


@dataclass(slots=True)
class MetricValue:
    """One health metric, with an explicit "we do not know" state.

    ``state`` is one of ``ok``, ``warn``, ``bad`` or ``unknown``. A metric the
    hardware never reported reads ``unknown`` with a reason, and the UI is
    expected to render that as "not reported by this device" — never as a
    zero, and never as a failure.
    """

    label: str
    state: str = UNKNOWN
    value: Any = None
    unit: str | None = None
    detail: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "label": self.label,
            "state": self.state,
            "value": self.value,
            "unit": self.unit,
            "detail": self.detail,
        }


@dataclass(slots=True)
class DeviceHealth:
    device_id: uuid.UUID
    display_name: str
    state: str
    online: bool | None
    last_seen_at: datetime | None
    last_seen_human: str | None
    checked_at: datetime
    source: str
    metrics: dict[str, MetricValue] = field(default_factory=dict)
    channels_total: int = 0
    channels_with_stream: int = 0
    notes: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "device_id": str(self.device_id),
            "display_name": self.display_name,
            "state": self.state,
            "online": self.online,
            "last_seen_at": self.last_seen_at.isoformat() if self.last_seen_at else None,
            "last_seen_human": self.last_seen_human,
            "checked_at": self.checked_at.isoformat(),
            "source": self.source,
            "metrics": {k: v.as_dict() for k, v in self.metrics.items()},
            "channels_total": self.channels_total,
            "channels_with_stream": self.channels_with_stream,
            "notes": list(self.notes),
        }


def _aware(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt


class DeviceHealthService:
    """Reads stored observations; never talks to a camera."""

    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    # --------------------------------------------------------------- read
    async def for_device(self, device: Device, *, now: datetime | None = None) -> DeviceHealth:
        """Current health of one device, from stored evidence only."""
        now = now or datetime.now(UTC)

        latest = (
            await self.db.execute(
                select(DeviceTelemetry)
                .where(DeviceTelemetry.device_id == device.id)
                .order_by(DeviceTelemetry.ts.desc())
                .limit(1)
            )
        ).scalar_one_or_none()

        channels = list(
            (
                await self.db.execute(
                    select(Channel).where(
                        and_(Channel.device_id == device.id, Channel.deleted_at.is_(None))
                    )
                )
            )
            .scalars()
            .all()
        )

        node = await self.db.get(EdgeNode, device.edge_node_id) if device.edge_node_id else None

        health = DeviceHealth(
            device_id=device.id,
            display_name=device.display_name,
            state=str(device.state),
            online=None,
            last_seen_at=_aware(device.last_seen_at),
            last_seen_human=None,
            checked_at=now,
            source="telemetry" if latest is not None else "device_record",
            channels_total=len(channels),
            channels_with_stream=sum(1 for c in channels if c.main_stream or c.sub_stream),
        )

        if health.last_seen_at:
            health.last_seen_human = humanise_duration(now - health.last_seen_at)

        # ---- reachability ------------------------------------------------
        if device.state == DeviceState.DECOMMISSIONED:
            health.online = False
            health.metrics["reachability"] = MetricValue(
                label="Connection", state=UNKNOWN, detail="Device has been removed from service."
            )
        elif latest is not None and latest.reachable is not None:
            reachable = bool(latest.reachable)
            age = now - _aware(latest.ts)  # type: ignore[operator]
            if age > STALE_AFTER:
                health.online = None
                health.metrics["reachability"] = MetricValue(
                    label="Connection",
                    state=UNKNOWN,
                    detail=(
                        f"No report for {humanise_duration(age)}. The last known state was "
                        f"{'online' if reachable else 'offline'}."
                    ),
                )
            else:
                health.online = reachable
                health.metrics["reachability"] = MetricValue(
                    label="Connection",
                    state="ok" if reachable else "bad",
                    value=reachable,
                    detail=(
                        f"Reported {'reachable' if reachable else 'unreachable'} "
                        f"{humanise_duration(age)} ago."
                    ),
                )
        elif health.last_seen_at and (now - health.last_seen_at) <= STALE_AFTER:
            health.online = True
            health.metrics["reachability"] = MetricValue(
                label="Connection",
                state="ok",
                value=True,
                detail=f"Last contacted {health.last_seen_human} ago.",
            )
        else:
            health.online = None
            health.metrics["reachability"] = MetricValue(
                label="Connection",
                state=UNKNOWN,
                detail=(
                    f"Nothing has reported on this device since {health.last_seen_human} ago."
                    if health.last_seen_human
                    else "This device has never reported in."
                ),
            )

        # ---- who is watching ---------------------------------------------
        if node is None:
            health.metrics["monitored_by"] = MetricValue(
                label="Monitored by",
                state=UNKNOWN,
                detail=(
                    "No edge node is assigned, so this device cannot be monitored or "
                    "tested from the site network."
                ),
            )
            health.notes.append(
                "Assign this device to the site's edge node to enable live monitoring."
            )
        else:
            seen = _aware(node.last_heartbeat_at)
            node_online = bool(seen and now - seen <= NODE_ONLINE_WINDOW)
            health.metrics["monitored_by"] = MetricValue(
                label="Monitored by",
                state="ok" if node_online else "warn",
                value=node.name,
                detail=(
                    f"{node.name} checked in {humanise_duration(now - seen)} ago."
                    if seen
                    else f"{node.name} has never checked in."
                ),
            )
            if not node_online and health.online is not False:
                # Critical distinction: the appliance being quiet says nothing
                # about the camera. Reporting the camera offline here would be
                # inventing a fault.
                health.online = None
                health.metrics["reachability"] = MetricValue(
                    label="Connection",
                    state=UNKNOWN,
                    detail=(
                        f"The edge node '{node.name}' is not checked in, so this device's "
                        "status cannot be confirmed. This says nothing about the camera itself."
                    ),
                )
                health.notes.append(
                    f"Edge node '{node.name}' is offline — device status is stale, not failed."
                )

        # ---- optional metrics: present only when actually measured -------
        health.metrics["latency"] = self._optional(
            "Network latency",
            latest.rtt_ms if latest else None,
            unit="ms",
            good=lambda v: v < 150,
            warn=lambda v: v < 400,
            missing="This device does not report round-trip latency.",
            fmt=lambda v: f"{v:.0f} ms round trip.",
        )
        health.metrics["packet_loss"] = self._optional(
            "Packet loss",
            latest.packet_loss_pct if latest else None,
            unit="%",
            good=lambda v: v < 1,
            warn=lambda v: v < 5,
            missing="This device does not report packet loss.",
            fmt=lambda v: f"{v:.1f}% of packets lost.",
        )
        health.metrics["storage"] = self._optional(
            "Storage used",
            latest.disk_used_pct if latest else None,
            unit="%",
            good=lambda v: v < 80,
            warn=lambda v: v < 92,
            missing="This device does not report storage. Most IP cameras have none.",
            fmt=lambda v: f"{v:.0f}% of recording space used.",
        )
        health.metrics["recording"] = (
            MetricValue(
                label="Recording",
                state="ok" if latest.recording_ok else "bad",
                value=bool(latest.recording_ok),
                detail=(
                    "Recording confirmed on the last report."
                    if latest.recording_ok
                    else "The last report said recording was not running."
                ),
            )
            if latest is not None and latest.recording_ok is not None
            else MetricValue(
                label="Recording",
                state=UNKNOWN,
                detail="Recording status is not reported by this device.",
            )
        )

        # ---- channels -----------------------------------------------------
        if not channels:
            health.metrics["channels"] = MetricValue(
                label="Channels",
                state=UNKNOWN,
                detail="No channels are configured on this device.",
            )
        else:
            missing = health.channels_total - health.channels_with_stream
            health.metrics["channels"] = MetricValue(
                label="Channels",
                state="ok" if missing == 0 else "warn",
                value=f"{health.channels_with_stream}/{health.channels_total}",
                detail=(
                    f"All {health.channels_total} channels have a stream address."
                    if missing == 0
                    else f"{missing} of {health.channels_total} channels have no stream address."
                ),
            )

        return health

    @staticmethod
    def _optional(
        label: str,
        value: float | None,
        *,
        unit: str,
        good: Any,
        warn: Any,
        missing: str,
        fmt: Any,
    ) -> MetricValue:
        """A metric that is only reported when the hardware measured it.

        The ``unknown`` branch is the point of this helper: an absent reading
        must never render as 0 ms of latency or 0% packet loss, both of which
        look like perfect health.
        """
        if value is None:
            return MetricValue(label=label, state=UNKNOWN, detail=missing)
        state = "ok" if good(value) else "warn" if warn(value) else "bad"
        return MetricValue(
            label=label, state=state, value=round(float(value), 1), unit=unit, detail=fmt(value)
        )

    # ------------------------------------------------------- reconciliation
    async def reconcile_device(self, device: Device, *, now: datetime | None = None) -> str | None:
        """Move a device to OFFLINE when nothing has observed it in time.

        Returns the new state when it changed, otherwise ``None``. Only the
        offline transition is made here. Bringing a device back online is left
        to a real observation — telemetry, a probe or a connectivity test —
        because "we stopped seeing failures" is not evidence of recovery.
        """
        now = now or datetime.now(UTC)

        if device.state in TERMINAL_STATES:
            return None

        node = await self.db.get(EdgeNode, device.edge_node_id) if device.edge_node_id else None
        if node is not None:
            seen = _aware(node.last_heartbeat_at)
            if not seen or now - seen > NODE_ONLINE_WINDOW:
                # The appliance is quiet. Marking its cameras offline would
                # blame the cameras for the appliance's outage, and would fire
                # a wave of false "camera down" alerts on every WAN blip.
                return None

        last_seen = _aware(device.last_seen_at)
        if last_seen is not None and now - last_seen <= STALE_AFTER:
            return None

        if device.state == DeviceState.OFFLINE:
            return None

        previous = str(device.state)
        device.state = DeviceState.OFFLINE
        device.state_changed_at = now
        log.info(
            "device_marked_offline",
            device_id=str(device.id),
            previous_state=previous,
            last_seen_at=last_seen.isoformat() if last_seen else None,
            reason="no_observation_within_stale_window",
        )
        return str(DeviceState.OFFLINE)

    async def reconcile_site(
        self, site_id: uuid.UUID, *, now: datetime | None = None
    ) -> dict[str, int]:
        """Reconcile every device at one site. Returns a small tally."""
        now = now or datetime.now(UTC)
        devices = list(
            (
                await self.db.execute(
                    select(Device).where(
                        and_(Device.site_id == site_id, Device.deleted_at.is_(None))
                    )
                )
            )
            .scalars()
            .all()
        )
        changed = 0
        for device in devices:
            if await self.reconcile_device(device, now=now):
                changed += 1
        await self.db.flush()
        return {"examined": len(devices), "marked_offline": changed}
