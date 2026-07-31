"""Network discovery and automatic brand/capability detection.

Pipeline:  scan → fingerprint → resolve adapter → probe → persist.
The user affirms ownership before any scan; that affirmation is audited.
"""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import re
import socket
from dataclasses import asdict
from typing import Any
from xml.etree import ElementTree as ET

import httpx

from app.adapters.base import (
    DeviceAdapter,
    DeviceCredentials,
    DiscoveredDevice,
    registry,
)
from app.adapters.onvif import detect_oem_lineage
from app.core.logging import get_logger

log = get_logger(__name__)

# Ports that matter on Indian CCTV estates
COMMON_PORTS: tuple[int, ...] = (80, 554, 8000, 8080, 8899, 37777, 34567, 2020, 88, 443)

WS_DISCOVERY_PROBE = (
    '<?xml version="1.0" encoding="UTF-8"?>'
    '<e:Envelope xmlns:e="http://www.w3.org/2003/05/soap-envelope" '
    'xmlns:w="http://schemas.xmlsoap.org/ws/2004/08/addressing" '
    'xmlns:d="http://schemas.xmlsoap.org/ws/2005/04/discovery" '
    'xmlns:dn="http://www.onvif.org/ver10/network/wsdl">'
    "<e:Header>"
    "<w:MessageID>uuid:{msg_id}</w:MessageID>"
    '<w:To e:mustUnderstand="1">urn:schemas-xmlsoap-org:ws:2005:04:discovery</w:To>'
    '<w:Action e:mustUnderstand="1">'
    "http://schemas.xmlsoap.org/ws/2005/04/discovery/Probe</w:Action>"
    "</e:Header><e:Body><d:Probe><d:Types>dn:NetworkVideoTransmitter</d:Types>"
    "</d:Probe></e:Body></e:Envelope>"
)

# MAC OUI → manufacturer. Trimmed to the prefixes actually seen in India.
OUI_MAP: dict[str, str] = {
    "44:47:cc": "Hikvision",
    "c0:56:e3": "Hikvision",
    "bc:ad:28": "Hikvision",
    "4c:bd:8f": "Hikvision",
    "58:03:fb": "Hikvision",
    "e0:ca:3c": "Hikvision",
    "90:02:a9": "Dahua",
    "3c:ef:8c": "Dahua",
    "e4:24:6c": "Dahua",
    "14:a7:8b": "Dahua",
    "b4:4c:3b": "Dahua",
    "48:ea:63": "Uniview",
    "6c:f1:7e": "Uniview",
    "00:40:8c": "Axis",
    "ac:cc:8e": "Axis",
    "b8:a4:4f": "Axis",
    "00:1a:9f": "Bosch",
    "00:07:5f": "Bosch",
    "00:16:6c": "Hanwha",
    "00:09:18": "Hanwha",
    "00:80:f0": "Panasonic",
    "08:00:23": "Panasonic",
    "00:0f:7c": "Honeywell",
    "ec:71:db": "Reolink",
    "b0:c5:54": "Reolink",
    "00:12:12": "Sony",
    "34:ea:34": "TP-Link",
    "50:c7:bf": "TP-Link",
    "b0:be:76": "TP-Link",
    "00:12:16": "Xiongmai",
    "00:1b:c5": "Xiongmai",
}

# Web-UI / HTTP header signatures for brands that hide behind generic ONVIF
HTTP_SIGNATURES: tuple[tuple[str, str], ...] = (
    (r"hikvision|/doc/page/login|webs\b", "Hikvision"),
    (r"dahua|dh_|/RPC2_Login|WEB SERVICE", "Dahua"),
    (r"uniview|unv\b", "Uniview"),
    (r"cp\s*plus|cpplus", "CP Plus"),
    (r"prama", "Prama"),
    (r"matrix\s*comsec|matrix", "Matrix"),
    (r"secureye", "Secureye"),
    (r"sparsh", "Sparsh"),
    (r"godrej", "Godrej"),
    (r"trueview", "Trueview"),
    (r"hi-?focus", "Hi-Focus"),
    (r"axis|vapix", "Axis"),
    (r"bosch", "Bosch"),
    (r"hanwha|wisenet", "Hanwha"),
    (r"honeywell", "Honeywell"),
    (r"panasonic|i-?pro", "Panasonic"),
    (r"reolink", "Reolink"),
    (r"tp-?link|vigi|tapo", "TP-Link"),
    (r"tiandy", "Tiandy"),
    (r"qubo", "Qubo"),
    (r"xiongmai|netsurveillance|dvrip", "Xiongmai"),
    (r"tvt|nvms", "TVT"),
    (r"ezviz", "EZVIZ"),
    (r"imou", "Imou"),
)


async def ws_discover(timeout: float = 4.0) -> list[DiscoveredDevice]:
    """ONVIF WS-Discovery multicast probe (the fast path)."""
    import uuid as _uuid

    loop = asyncio.get_running_loop()
    found: dict[str, DiscoveredDevice] = {}

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 2)
    sock.setblocking(False)

    try:
        probe = WS_DISCOVERY_PROBE.format(msg_id=_uuid.uuid4()).encode()
        await loop.sock_sendto(sock, probe, ("239.255.255.250", 3702))

        deadline = loop.time() + timeout
        while loop.time() < deadline:
            try:
                data, addr = await asyncio.wait_for(
                    loop.sock_recvfrom(sock, 65535),
                    timeout=max(0.1, deadline - loop.time()),
                )
            except TimeoutError:
                break
            except Exception:
                break

            ip = addr[0]
            if ip in found:
                continue
            dev = DiscoveredDevice(ip=ip, confidence=0.85, raw={"source": "ws-discovery"})
            with contextlib.suppress(Exception):
                root = ET.fromstring(data)
                for el in root.iter():
                    if el.tag.endswith("XAddrs") and el.text:
                        dev.onvif_url = el.text.strip().split()[0]
                    if el.tag.endswith("Scopes") and el.text:
                        for scope in el.text.split():
                            if "name/" in scope:
                                dev.model_guess = scope.rsplit("/", 1)[-1]
                            if "hardware/" in scope:
                                dev.manufacturer_guess = scope.rsplit("/", 1)[-1]
            found[ip] = dev
    finally:
        sock.close()

    log.info("ws_discovery_complete", found=len(found))
    return list(found.values())


async def scan_port(ip: str, port: int, timeout: float = 1.2) -> bool:
    try:
        _, writer = await asyncio.wait_for(asyncio.open_connection(ip, port), timeout=timeout)
        writer.close()
        with contextlib.suppress(Exception):
            await writer.wait_closed()
        return True
    except Exception:
        return False


async def scan_host(ip: str, ports: tuple[int, ...] = COMMON_PORTS) -> DiscoveredDevice | None:
    results = await asyncio.gather(*(scan_port(ip, p) for p in ports))
    open_ports = [p for p, ok in zip(ports, results, strict=True) if ok]
    if not open_ports:
        return None
    # 554 (RTSP) or 8000/37777/34567 strongly suggest a camera or recorder.
    confidence = 0.55 if 554 in open_ports else 0.3
    if any(p in open_ports for p in (8000, 37777, 34567, 8899)):
        confidence += 0.2
    return DiscoveredDevice(
        ip=ip,
        port=open_ports[0],
        open_ports=open_ports,
        confidence=min(confidence, 0.95),
        raw={"source": "port-scan"},
    )


async def scan_subnet(
    cidr: str, *, concurrency: int = 64, ports: tuple[int, ...] = COMMON_PORTS
) -> list[DiscoveredDevice]:
    """Sweep a subnet. Bounded concurrency keeps cheap switches alive."""
    net = ipaddress.ip_network(cidr, strict=False)
    if net.num_addresses > 4096:
        raise ValueError(f"Subnet {cidr} too large ({net.num_addresses} hosts); use /20 or smaller")

    sem = asyncio.Semaphore(concurrency)

    async def _one(ip: str) -> DiscoveredDevice | None:
        async with sem:
            return await scan_host(ip, ports)

    hosts = [str(h) for h in net.hosts()]
    results = await asyncio.gather(*(_one(h) for h in hosts), return_exceptions=True)
    out = [r for r in results if isinstance(r, DiscoveredDevice)]
    log.info("subnet_scan_complete", cidr=cidr, scanned=len(hosts), found=len(out))
    return out


async def fingerprint_http(ip: str, port: int = 80, timeout: float = 4.0) -> str | None:
    """Identify a brand from HTTP headers and login-page markup."""
    scheme = "https" if port == 443 else "http"
    url = f"{scheme}://{ip}:{port}/"
    try:
        # Cameras ship self-signed certificates and are reached over the
        # customer's own LAN. We read only public banner markup here and never
        # send credentials, so certificate verification is deliberately
        # disabled for this probe alone.
        async with httpx.AsyncClient(
            timeout=timeout,
            verify=False,  # noqa: S501 - LAN fingerprinting only, no secrets sent
            follow_redirects=True,
        ) as c:
            r = await c.get(url)
            haystack = " ".join(
                [
                    r.headers.get("server", ""),
                    r.headers.get("www-authenticate", ""),
                    r.headers.get("x-frame-options", ""),
                    r.text[:8000] if r.text else "",
                ]
            ).lower()
            for pattern, brand in HTTP_SIGNATURES:
                if re.search(pattern, haystack, re.I):
                    return brand
    except Exception:
        pass
    return None


def fingerprint_mac(mac: str | None) -> str | None:
    if not mac:
        return None
    prefix = mac.lower()[:8]
    return OUI_MAP.get(prefix)


async def identify_device(
    dev: DiscoveredDevice, credentials: DeviceCredentials | None = None
) -> tuple[str, DeviceAdapter, dict[str, Any]]:
    """Resolve a discovered host to a concrete adapter instance.

    Returns (manufacturer, adapter_instance, evidence). Always succeeds —
    generic ONVIF/RTSP is the guaranteed floor.
    """
    evidence: dict[str, Any] = {}

    manufacturer = dev.manufacturer_guess
    if manufacturer:
        evidence["ws_discovery"] = manufacturer

    if not manufacturer and (m := fingerprint_mac(dev.mac)):
        manufacturer, evidence["mac_oui"] = m, m

    if not manufacturer:
        for port in (80, 8080, 443, 8000):
            if port in dev.open_ports or port == 80:
                if brand := await fingerprint_http(dev.ip, port):
                    manufacturer, evidence["http_signature"] = brand, brand
                    break

    ports = {"http": dev.port if dev.port != 554 else 80, "rtsp": 554}
    for p in dev.open_ports:
        if p == 554:
            ports["rtsp"] = p
        elif p in (80, 8080, 443, 8000):
            ports.setdefault("http", p)

    adapter_cls = registry.resolve(manufacturer)
    adapter = adapter_cls(dev.ip, credentials, ports=ports)
    evidence["adapter"] = adapter_cls.adapter_id

    # Verify the guess against the device itself where credentials allow.
    if credentials:
        try:
            ident = await adapter.get_device_info()
            if ident.manufacturer:
                confirmed = ident.manufacturer
                evidence["device_reported"] = confirmed
                if lineage := detect_oem_lineage(confirmed, ident.model, ident.firmware):
                    evidence["oem_lineage"] = lineage
                    # Rebadged unit: drive it with the true OEM's adapter but
                    # keep the brand the customer actually bought.
                    lineage_cls = registry.resolve(lineage)
                    if lineage_cls is not adapter_cls:
                        adapter = lineage_cls(dev.ip, credentials, ports=ports)
                        evidence["adapter"] = lineage_cls.adapter_id
                        evidence["adapter_switched_reason"] = (
                            f"{confirmed} is manufactured by {lineage}"
                        )
                manufacturer = confirmed
        except Exception as exc:
            evidence["identify_error"] = str(exc)[:200]

    return manufacturer or "Unknown", adapter, evidence


async def auto_configure(
    ip: str,
    credentials: DeviceCredentials,
    *,
    ports: dict[str, int] | None = None,
    probe: bool = True,
) -> dict[str, Any]:
    """One-shot: identify, connect, enumerate channels, probe capabilities.

    This is what makes onboarding a 16-camera mixed-brand site take minutes
    instead of an afternoon.
    """
    dev = DiscoveredDevice(ip=ip, open_ports=list((ports or {}).values()) or [80, 554])
    manufacturer, adapter, evidence = await identify_device(dev, credentials)

    result: dict[str, Any] = {
        "ip": ip,
        "manufacturer": manufacturer,
        "adapter_id": adapter.adapter_id,
        "adapter_version": adapter.version,
        "evidence": evidence,
        "identity": None,
        "channels": [],
        "capabilities": None,
        "quirks": [],
        "errors": [],
    }

    try:
        ident = await adapter.get_device_info()
        result["identity"] = asdict(ident)
    except Exception as exc:
        result["errors"].append(f"device_info: {str(exc)[:200]}")

    try:
        channels = await adapter.enumerate_channels()
        result["channels"] = [
            {
                "index": c.index,
                "name": c.name,
                "is_ptz": c.is_ptz,
                "has_audio": c.has_audio,
                "main_stream": asdict(c.main_stream) if c.main_stream else None,
                "sub_stream": asdict(c.sub_stream) if c.sub_stream else None,
            }
            for c in channels
        ]
    except Exception as exc:
        result["errors"].append(f"enumerate_channels: {str(exc)[:200]}")
        # Last-resort: brute-force the RTSP pattern library.
        from app.adapters.onvif import RtspAdapter

        rtsp = RtspAdapter(ip, credentials, ports=ports)
        if pattern := await rtsp.discover_pattern():
            result["adapter_id"] = "rtsp_generic"
            result["fallback_pattern"] = pattern
            prof = await rtsp.get_stream_uri(0, False)
            result["channels"] = [
                {
                    "index": 0,
                    "name": "Channel 1",
                    "is_ptz": False,
                    "has_audio": False,
                    "main_stream": asdict(prof),
                    "sub_stream": None,
                }
            ]

    if probe:
        try:
            report = await adapter.probe()
            result["capabilities"] = report.as_dict()
            result["quirks"] = report.quirks
        except Exception as exc:
            result["errors"].append(f"probe: {str(exc)[:200]}")

    return result
