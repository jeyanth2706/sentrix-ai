"""Discovery, executed where the cameras actually are.

Everything here runs inside the customer's LAN. That is the whole point: the
cloud cannot route to 192.168.x.x, and the network policy on the API pods
blocks the attempt on purpose. The agent already holds an authenticated
channel to the cloud, so discovery rides that channel rather than opening a
second one.

The hard rule in this file: **an open port is not a capability.** Port 554
being reachable means something is listening, not that RTSP works, not that
the stream is decodable, and certainly not that the device is a camera. Every
claim returned to the cloud is either backed by a real UDAL probe or reported
as unknown. Overstating support here turns into an installer standing at a
site, on the phone to a customer, in front of a camera that does not work.

Ordering is deliberate:

1. **WS-Discovery multicast** — a few seconds, finds ONVIF devices including
   ones on addresses outside the subnets the installer typed in.
2. **Explicit targets** — an installer who knows the IP should never wait for
   a sweep.
3. **Subnet sweep** — bounded concurrency; cheap PoE switches fall over when
   hammered, and a discovery scan that takes down the customer's network is
   worse than no discovery at all.
4. **Fingerprint + identify** — MAC OUI, HTTP signature, ONVIF scope, then
   OEM lineage so a rebadged Prama is driven by the Hikvision adapter while
   still being reported as the Prama the customer bought.
5. **Capability probe** — only when credentials are supplied, because an
   unauthenticated probe cannot distinguish "unsupported" from "denied".
"""

from __future__ import annotations

import asyncio
import ipaddress
import time
from typing import Any

# Ceilings, not preferences. An installer who types 10.0.0.0/8 should get a
# refusal, not a scan that never finishes while they wait on site.
MAX_HOSTS = 4096
MAX_TARGETS = 512
WS_DISCOVERY_TIMEOUT_S = 5.0
OVERALL_BUDGET_S = 600


class UdalUnavailableError(RuntimeError):
    """UDAL is not present in this image; discovery cannot run honestly."""


def _expand_targets(targets: list[str]) -> list[str]:
    """Accept IPs and hostnames; reject anything that is not addressable."""
    out: list[str] = []
    for t in targets[:MAX_TARGETS]:
        t = (t or "").strip()
        if not t:
            continue
        try:
            ipaddress.ip_address(t)
            out.append(t)
        except ValueError:
            # A hostname is legitimate on a LAN with working DNS/mDNS.
            if all(c.isalnum() or c in "-._" for c in t):
                out.append(t)
    return out


def _count_hosts(subnets: list[str]) -> int:
    total = 0
    for cidr in subnets:
        try:
            total += max(ipaddress.ip_network(cidr, strict=False).num_addresses - 2, 0)
        except ValueError:
            continue
    return total


class EdgeDiscoveryRunner:
    """Runs one discovery command and returns a cloud-shaped result."""

    def __init__(self, emit: Any) -> None:
        self.emit = emit

    async def run(self, params: dict[str, Any]) -> dict[str, Any]:
        from agent.udal_loader import init_udal, udal_status

        if not init_udal(self.emit):
            raise UdalUnavailableError(udal_status().get("reason", "udal_unavailable"))

        from app.adapters import discovery as udal  # type: ignore[import-not-found]

        subnets = [s for s in (params.get("subnets") or []) if s]
        targets = _expand_targets(params.get("targets") or [])
        use_ws = bool(params.get("use_ws_discovery", True))
        port_scan = bool(params.get("port_scan", True))

        if subnets and (n := _count_hosts(subnets)) > MAX_HOSTS:
            raise ValueError(
                f"That scan covers {n} addresses, above the {MAX_HOSTS} limit. "
                "Scan a narrower range such as a /24."
            )

        started = time.monotonic()
        by_ip: dict[str, Any] = {}
        methods: dict[str, list[str]] = {}

        def merge(dev: Any, method: str) -> None:
            existing = by_ip.get(dev.ip)
            if existing is None:
                by_ip[dev.ip] = dev
            else:
                # Union what each method learned. WS-Discovery knows the
                # manufacturer; the port scan knows what is actually open.
                existing.open_ports = sorted(set(existing.open_ports) | set(dev.open_ports))
                existing.manufacturer_guess = (
                    existing.manufacturer_guess or dev.manufacturer_guess
                )
                existing.model_guess = existing.model_guess or dev.model_guess
                existing.onvif_url = existing.onvif_url or dev.onvif_url
                existing.mac = existing.mac or dev.mac
                existing.confidence = max(existing.confidence, dev.confidence)
            methods.setdefault(dev.ip, [])
            if method not in methods[dev.ip]:
                methods[dev.ip].append(method)

        # 1. WS-Discovery multicast.
        if use_ws:
            try:
                found = await asyncio.wait_for(
                    udal.ws_discover(timeout=WS_DISCOVERY_TIMEOUT_S),
                    timeout=WS_DISCOVERY_TIMEOUT_S + 5,
                )
                for d in found:
                    merge(d, "ws_discovery")
                self.emit("edge_ws_discovery_done", found=len(found))
            except Exception as exc:  # noqa: BLE001
                # Multicast is routinely blocked on managed switches. That is
                # a normal condition, not a scan failure.
                self.emit("edge_ws_discovery_unavailable", error=str(exc)[:160])

        # 2. Explicit targets.
        scanned = 0
        if targets:
            results = await asyncio.gather(
                *(udal.scan_host(ip) for ip in targets), return_exceptions=True
            )
            scanned += len(targets)
            for d in results:
                if d is not None and not isinstance(d, BaseException):
                    merge(d, "host_probe")

        # 3. Subnet sweep.
        if port_scan and subnets:
            for cidr in subnets:
                if time.monotonic() - started > OVERALL_BUDGET_S:
                    self.emit("edge_discovery_budget_exhausted", subnet=cidr)
                    break
                try:
                    found = await udal.scan_subnet(cidr)
                    scanned += _count_hosts([cidr])
                    for d in found:
                        merge(d, "subnet_scan")
                except Exception as exc:  # noqa: BLE001
                    self.emit("edge_subnet_scan_failed", subnet=cidr, error=str(exc)[:160])

        # 4. Identify each host. No credentials at this stage, so this is
        #    fingerprinting only — the adapter choice is a hypothesis until
        #    credentials confirm it.
        devices: list[dict[str, Any]] = []
        for ip, dev in by_ip.items():
            entry = await self._identify(udal, dev, methods.get(ip, []))
            devices.append(entry)

        devices.sort(key=lambda d: (-d["confidence"], d["ip"]))
        return {
            "devices": devices,
            "scanned_hosts": scanned,
            "duration_s": round(time.monotonic() - started, 1),
            "ws_discovery_used": use_ws,
        }

    async def _identify(self, udal: Any, dev: Any, methods: list[str]) -> dict[str, Any]:
        entry: dict[str, Any] = {
            "ip": dev.ip,
            "port": dev.port,
            "mac": dev.mac,
            "manufacturer_guess": dev.manufacturer_guess,
            "model_guess": dev.model_guess,
            "onvif_url": dev.onvif_url,
            "open_ports": list(dev.open_ports),
            "confidence": float(dev.confidence),
            "discovery_methods": methods,
            "requires_credentials": True,
            "evidence": dict(dev.raw or {}),
            # Absent until something actually probes them. The cloud renders a
            # missing capability map as "not yet investigated", never as
            # "unsupported".
            "capabilities": None,
        }

        try:
            manufacturer, adapter, evidence = await udal.identify_device(dev, None)
            entry["manufacturer_guess"] = manufacturer if manufacturer != "Unknown" else None
            entry["suggested_adapter"] = adapter.adapter_id
            entry["evidence"].update(evidence)
            if lineage := evidence.get("oem_lineage"):
                entry["oem_lineage"] = lineage
            # A resolved brand-specific adapter is worth more than a generic
            # ONVIF fallback, so reflect that in the confidence shown.
            if adapter.adapter_id not in ("onvif_generic", "rtsp_generic"):
                entry["confidence"] = min(entry["confidence"] + 0.15, 0.98)
        except Exception as exc:  # noqa: BLE001
            entry["evidence"]["identify_error"] = str(exc)[:200]
            entry["suggested_adapter"] = None

        return entry


class EdgeProbeRunner:
    """Credentialed probe of one device: identity, channels, capabilities."""

    def __init__(self, emit: Any) -> None:
        self.emit = emit

    async def run(self, params: dict[str, Any]) -> dict[str, Any]:
        from agent.udal_loader import init_udal, udal_status

        if not init_udal(self.emit):
            raise UdalUnavailableError(udal_status().get("reason", "udal_unavailable"))

        from app.adapters import DeviceCredentials  # type: ignore[import-not-found]
        from app.adapters import discovery as udal  # type: ignore[import-not-found]

        ip = params.get("ip")
        if not ip:
            raise ValueError("No device address was supplied for the probe.")

        creds = DeviceCredentials(
            username=params.get("username") or "",
            password=params.get("password") or "",
        )
        ports = params.get("ports") or None

        result = await udal.auto_configure(
            ip, creds, ports=ports, probe=bool(params.get("probe_capabilities", True))
        )
        # The command payload carried a password. It must not travel back to
        # the cloud, be logged, or be written to the agent's SQLite queue.
        result.pop("password", None)
        self.emit(
            "edge_probe_complete",
            ip=ip,
            adapter=result.get("adapter_id"),
            channels=len(result.get("channels") or []),
            errors=len(result.get("errors") or []),
        )
        return result
