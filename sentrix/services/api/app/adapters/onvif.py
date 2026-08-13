"""Generic ONVIF + raw RTSP adapters.

These two are the contractual guarantee of the platform: every feature must
work through open standards alone. Vendor SDKs are enrichment, never a
dependency — a rule that protects us if SDK access is ever withdrawn.
"""

from __future__ import annotations

import asyncio
import re
from datetime import UTC, datetime
from typing import Any
from xml.etree import ElementTree as ET

import httpx

from app.adapters.base import (
    Capability,
    ChannelInfo,
    DeviceAdapter,
    DeviceIdentity,
    Quirk,
    StorageStatus,
    StreamProfile,
    registry,
)
from app.core.logging import get_logger

log = get_logger(__name__)

NS = {
    "s": "http://www.w3.org/2003/05/soap-envelope",
    "tds": "http://www.onvif.org/ver10/device/wsdl",
    "trt": "http://www.onvif.org/ver10/media/wsdl",
    "tt": "http://www.onvif.org/ver10/schema",
    "tptz": "http://www.onvif.org/ver20/ptz/wsdl",
}

_SOAP = (
    '<?xml version="1.0" encoding="UTF-8"?>'
    '<s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope">'
    "{header}<s:Body>{body}</s:Body></s:Envelope>"
)


def _wsse_header(username: str, password: str) -> str:
    """WS-Security UsernameToken with PasswordDigest."""
    import base64
    import hashlib
    import os

    nonce = os.urandom(16)
    created = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    # SHA-1 is mandated by the WS-Security UsernameToken PasswordDigest
    # profile that ONVIF requires. Not our choice, and not a password hash —
    # account passwords use Argon2-grade bcrypt in app.core.security.
    digest = base64.b64encode(
        hashlib.sha1(  # noqa: S324 - required by WS-Security UsernameToken
            nonce + created.encode() + password.encode()
        ).digest()
    ).decode()
    return (
        '<s:Header><Security s:mustUnderstand="1" '
        'xmlns="http://docs.oasis-open.org/wss/2004/01/'
        'oasis-200401-wss-wssecurity-secext-1.0.xsd">'
        f"<UsernameToken><Username>{username}</Username>"
        '<Password Type="http://docs.oasis-open.org/wss/2004/01/'
        'oasis-200401-wss-username-token-profile-1.0#PasswordDigest">'
        f"{digest}</Password>"
        '<Nonce EncodingType="http://docs.oasis-open.org/wss/2004/01/'
        'oasis-200401-wss-soap-message-security-1.0#Base64Binary">'
        f"{base64.b64encode(nonce).decode()}</Nonce>"
        f'<Created xmlns="http://docs.oasis-open.org/wss/2004/01/'
        f'oasis-200401-wss-wssecurity-utility-1.0.xsd">{created}</Created>'
        "</UsernameToken></Security></s:Header>"
    )


def _video_source_token(profile: ET.Element) -> str | None:
    """The physical input a media profile is bound to.

    ONVIF binds each media profile to a VideoSourceConfiguration, which in
    turn names a SourceToken. On a recorder that token is the channel; on a
    single-sensor camera every profile names the same one. Firmware that
    omits the binding returns ``None``, which callers must treat as "unknown
    grouping", never as "one channel confirmed".
    """
    cfg = profile.find(".//tt:VideoSourceConfiguration", NS)
    if cfg is None:
        return None
    src = cfg.find("tt:SourceToken", NS)
    if src is not None and src.text and src.text.strip():
        return src.text.strip()
    # Some firmwares carry the input identity only on the configuration
    # token itself (ch1_vsc, VideoSourceConfig_2, …).
    token = cfg.get("token")
    return token.strip() if token and token.strip() else None


def _group_by_source(profiles: list[dict[str, Any]]) -> list[tuple[str | None, list[dict]]]:
    """Group media profiles into one entry per physical video input.

    Order is stable and follows the source token's natural ordering where it
    embeds a number (ch1, ch2, … ch10 rather than ch1, ch10, ch2), because an
    installer matches on-screen channel numbers against the labels stuck to
    the recorder's inputs.
    """
    groups: dict[str | None, list[dict[str, Any]]] = {}
    for p in profiles:
        groups.setdefault(p.get("source"), []).append(p)

    def sort_key(token: str | None) -> tuple[int, int, str]:
        if token is None:
            return (1, 0, "")
        digits = re.findall(r"\d+", token)
        return (0, int(digits[-1]) if digits else 0, token)

    return [(tok, groups[tok]) for tok in sorted(groups, key=sort_key)]


@registry.register
class OnvifAdapter(DeviceAdapter):
    """ONVIF Profile S / G / T over SOAP. The universal fallback."""

    adapter_id = "onvif_generic"
    display_name = "Generic ONVIF"
    version = "1.2.0"
    manufacturers = ("onvif", "generic", "unknown")
    declared_capabilities = (
        Capability.GET_DEVICE_INFO,
        Capability.ENUMERATE_CHANNELS,
        Capability.GET_STREAM_URI,
        Capability.SNAPSHOT,
        Capability.PTZ_CONTROL,
        Capability.GET_TIME,
        Capability.REBOOT,
        Capability.SUBSCRIBE_EVENTS,
        Capability.GET_RECORDING_INDEX,
    )
    default_ports = {"http": 80, "rtsp": 554, "onvif": 80}

    def __init__(self, *a: Any, **kw: Any) -> None:
        super().__init__(*a, **kw)
        self._profiles: list[dict[str, Any]] = []
        self._service_url: str | None = None

    @property
    def onvif_url(self) -> str:
        port = self.ports.get("onvif", self.ports.get("http", 80))
        return f"http://{self.host}:{port}/onvif/device_service"

    async def _soap(self, body: str, url: str | None = None, service: str = "device") -> ET.Element:
        header = ""
        if self.credentials and Quirk.ONVIF_NO_WSSE not in self.quirks:
            header = _wsse_header(self.credentials.username, self.credentials.password)
        payload = _SOAP.format(header=header, body=body)
        target = url or self._service_url or self.onvif_url

        auth = None
        if self.credentials and Quirk.ONVIF_AUTH_DIGEST_ONLY in self.quirks:
            auth = httpx.DigestAuth(self.credentials.username, self.credentials.password)

        async with httpx.AsyncClient(timeout=self.timeout, auth=auth) as client:
            resp = await client.post(
                target,
                content=payload.encode(),
                headers={"Content-Type": "application/soap+xml; charset=utf-8"},
            )
            if resp.status_code == 401 and self.credentials:
                # Some firmwares reject WSSE and demand HTTP digest instead.
                self.quirks.add(Quirk.ONVIF_AUTH_DIGEST_ONLY)
                resp = await client.post(
                    target,
                    content=_SOAP.format(header="", body=body).encode(),
                    headers={"Content-Type": "application/soap+xml; charset=utf-8"},
                    auth=httpx.DigestAuth(self.credentials.username, self.credentials.password),
                )
            resp.raise_for_status()
            return ET.fromstring(resp.content)

    async def get_device_info(self) -> DeviceIdentity:
        root = await self._soap(
            '<tds:GetDeviceInformation xmlns:tds="http://www.onvif.org/ver10/device/wsdl"/>'
        )

        def _txt(tag: str) -> str | None:
            el = root.find(f".//tds:{tag}", NS)
            return el.text.strip() if el is not None and el.text else None

        ident = DeviceIdentity(
            manufacturer=_txt("Manufacturer"),
            model=_txt("Model"),
            firmware=_txt("FirmwareVersion"),
            serial=_txt("SerialNumber"),
            confidence=0.9,
        )
        ident.oem_lineage = detect_oem_lineage(ident.manufacturer, ident.model, ident.firmware)
        return ident

    async def _load_profiles(self) -> list[dict[str, Any]]:
        if self._profiles:
            return self._profiles
        root = await self._soap(
            '<trt:GetProfiles xmlns:trt="http://www.onvif.org/ver10/media/wsdl"/>'
        )
        out: list[dict[str, Any]] = []
        for p in root.findall(".//trt:Profiles", NS):
            token = p.get("token", "")
            name_el = p.find("tt:Name", NS)
            enc = p.find(".//tt:VideoEncoderConfiguration", NS)
            res = enc.find("tt:Resolution", NS) if enc is not None else None
            rate = enc.find(".//tt:FrameRateLimit", NS) if enc is not None else None
            ptz = p.find(".//tt:PTZConfiguration", NS)
            audio = p.find(".//tt:AudioEncoderConfiguration", NS)
            out.append(
                {
                    "token": token,
                    "name": (name_el.text if name_el is not None else token) or token,
                    "encoding": (
                        enc.find("tt:Encoding", NS).text
                        if enc is not None and enc.find("tt:Encoding", NS) is not None
                        else "H264"
                    ),
                    "width": int(res.find("tt:Width", NS).text) if res is not None else 0,
                    "height": int(res.find("tt:Height", NS).text) if res is not None else 0,
                    "fps": int(rate.text) if rate is not None and rate.text else 0,
                    "ptz": ptz is not None,
                    "audio": audio is not None,
                    # Which physical input this profile is bound to. On an NVR
                    # or DVR every recorded camera is a distinct source token;
                    # on a single-sensor IP camera every profile shares one.
                    "source": _video_source_token(p),
                }
            )
        # Highest resolution first → index 0 of each source is its main stream.
        out.sort(key=lambda x: x["width"] * x["height"], reverse=True)
        self._profiles = out
        return out

    async def enumerate_channels(self) -> list[ChannelInfo]:
        """Every video input on the device, not just the first one.

        An NVR or DVR publishes one ONVIF media profile per input per stream
        quality, so a 16-channel recorder answers ``GetProfiles`` with 32
        profiles that differ only by the *video source* they are bound to.
        Reading the first profile and stopping reports a 16-channel recorder
        as a one-camera device — which is exactly how an installer ends up
        onboarding one camera out of sixteen and not noticing.

        Profiles are therefore grouped by their VideoSourceConfiguration
        source token. A single-sensor IP camera has one group and still
        returns exactly one channel, so camera behaviour is unchanged.
        """
        profiles = await self._load_profiles()
        if not profiles:
            return [ChannelInfo(index=0, name="Channel 1")]

        groups = _group_by_source(profiles)
        if len(groups) == 1 and groups[0][0] is None and len(profiles) > 1:
            # Firmware that omits the source binding entirely. We cannot tell
            # a 16-channel recorder from a camera with 16 stream profiles, so
            # we do not guess — one channel, and a quirk that makes the
            # ambiguity visible instead of silently under-reporting.
            self.quirks.add(Quirk.ONVIF_NO_VIDEO_SOURCE_TOKEN)

        channels: list[ChannelInfo] = []
        for index, (_source, members) in enumerate(groups):
            main = members[0]
            sub = members[1] if len(members) > 1 else None
            try:
                main_uri = await self._stream_uri(main["token"])
            except Exception as exc:
                # One dead input on a recorder must not lose the other fifteen.
                log.debug(
                    "onvif_stream_uri_failed",
                    host=self.host,
                    profile=main["token"],
                    error=str(exc)[:120],
                )
                channels.append(
                    ChannelInfo(index=index, name=main["name"] or f"Channel {index + 1}")
                )
                continue

            ch = ChannelInfo(
                index=index,
                name=main["name"] or f"Channel {index + 1}",
                is_ptz=any(m["ptz"] for m in members),
                has_audio=any(m["audio"] for m in members),
                main_stream=StreamProfile(
                    uri=main_uri,
                    codec=main["encoding"],
                    width=main["width"],
                    height=main["height"],
                    fps=main["fps"],
                ),
            )
            if sub:
                try:
                    sub_uri = await self._stream_uri(sub["token"])
                except Exception:
                    sub_uri = ""
                if sub_uri:
                    ch.sub_stream = StreamProfile(
                        uri=sub_uri,
                        codec=sub["encoding"],
                        width=sub["width"],
                        height=sub["height"],
                        fps=sub["fps"],
                        is_substream=True,
                    )
                    if sub["width"] and sub["width"] < 640:
                        self.quirks.add(Quirk.SUBSTREAM_LOW_RES)
            channels.append(ch)

        return channels or [ChannelInfo(index=0, name="Channel 1")]

    async def _stream_uri(self, profile_token: str) -> str:
        body = (
            '<trt:GetStreamUri xmlns:trt="http://www.onvif.org/ver10/media/wsdl">'
            "<trt:StreamSetup><tt:Stream "
            'xmlns:tt="http://www.onvif.org/ver10/schema">RTP-Unicast</tt:Stream>'
            '<tt:Transport xmlns:tt="http://www.onvif.org/ver10/schema">'
            "<tt:Protocol>RTSP</tt:Protocol></tt:Transport></trt:StreamSetup>"
            f"<trt:ProfileToken>{profile_token}</trt:ProfileToken></trt:GetStreamUri>"
        )
        root = await self._soap(body)
        uri = root.find(".//tt:Uri", NS)
        return uri.text.strip() if uri is not None and uri.text else ""

    async def get_stream_uri(self, channel: int, substream: bool = False) -> StreamProfile:
        chans = await self.enumerate_channels()
        if not chans:
            raise RuntimeError("No channels available")
        ch = chans[min(channel, len(chans) - 1)]
        prof = ch.sub_stream if substream and ch.sub_stream else ch.main_stream
        if prof is None:
            raise RuntimeError("No stream profile available")
        return prof

    async def snapshot(self, channel: int) -> bytes:
        profiles = await self._load_profiles()
        if not profiles:
            raise RuntimeError("No profiles")
        body = (
            '<trt:GetSnapshotUri xmlns:trt="http://www.onvif.org/ver10/media/wsdl">'
            f"<trt:ProfileToken>{profiles[0]['token']}</trt:ProfileToken>"
            "</trt:GetSnapshotUri>"
        )
        root = await self._soap(body)
        uri_el = root.find(".//tt:Uri", NS)
        if uri_el is None or not uri_el.text:
            raise RuntimeError("No snapshot URI")
        auth = (
            httpx.DigestAuth(self.credentials.username, self.credentials.password)
            if self.credentials
            else None
        )
        async with httpx.AsyncClient(timeout=self.timeout, auth=auth) as c:
            r = await c.get(uri_el.text.strip())
            r.raise_for_status()
            return r.content

    async def get_time(self) -> datetime:
        root = await self._soap(
            '<tds:GetSystemDateAndTime xmlns:tds="http://www.onvif.org/ver10/device/wsdl"/>'
        )
        utc = root.find(".//tt:UTCDateTime", NS)
        if utc is None:
            raise RuntimeError("No time in response")
        d, t = utc.find("tt:Date", NS), utc.find("tt:Time", NS)
        if d is None or t is None:
            raise RuntimeError("Malformed time")
        return datetime(
            int(d.find("tt:Year", NS).text),
            int(d.find("tt:Month", NS).text),
            int(d.find("tt:Day", NS).text),
            int(t.find("tt:Hour", NS).text),
            int(t.find("tt:Minute", NS).text),
            int(t.find("tt:Second", NS).text),
            tzinfo=UTC,
        )

    async def ptz_control(
        self, channel: int, pan: float = 0, tilt: float = 0, zoom: float = 0
    ) -> bool:
        profiles = await self._load_profiles()
        if not profiles or not profiles[0].get("ptz"):
            raise NotImplementedError("Device has no PTZ configuration")
        body = (
            '<tptz:ContinuousMove xmlns:tptz="http://www.onvif.org/ver20/ptz/wsdl">'
            f"<tptz:ProfileToken>{profiles[0]['token']}</tptz:ProfileToken>"
            '<tptz:Velocity xmlns:tt="http://www.onvif.org/ver10/schema">'
            f'<tt:PanTilt x="{pan}" y="{tilt}"/><tt:Zoom x="{zoom}"/>'
            "</tptz:Velocity></tptz:ContinuousMove>"
        )
        await self._soap(body)
        return True

    async def reboot(self) -> bool:
        await self._soap('<tds:SystemReboot xmlns:tds="http://www.onvif.org/ver10/device/wsdl"/>')
        return True

    async def get_storage_status(self) -> StorageStatus:
        root = await self._soap(
            '<tds:GetStorageConfigurations xmlns:tds="http://www.onvif.org/ver10/device/wsdl"/>'
        )
        disks = [
            {"id": c.get("token", f"disk{i}"), "type": "onvif_storage"}
            for i, c in enumerate(root.findall(".//tds:StorageConfigurations", NS))
        ]
        return StorageStatus(disks=disks)


@registry.register
class RtspAdapter(DeviceAdapter):
    """Raw RTSP for devices with absent or broken ONVIF.

    Requires only a URI pattern. Backed by a per-model pattern library — the
    long tail of Indian-market DVRs lives here.
    """

    adapter_id = "rtsp_generic"
    display_name = "Generic RTSP"
    version = "1.1.0"
    manufacturers = ("rtsp",)
    declared_capabilities = (
        Capability.GET_STREAM_URI,
        Capability.ENUMERATE_CHANNELS,
        Capability.GET_DEVICE_INFO,
    )
    default_ports = {"rtsp": 554}
    rtsp_patterns = (
        "rtsp://{creds}{host}:{port}/Streaming/Channels/{channel}0{stream}",
        "rtsp://{creds}{host}:{port}/cam/realmonitor?channel={channel}&subtype={substream}",
        "rtsp://{creds}{host}:{port}/live/ch{channel0}_{substream}",
        "rtsp://{creds}{host}:{port}/h264/ch{channel}/{substream}/av_stream",
        "rtsp://{creds}{host}:{port}/user={user}&password={pwd}&channel={channel}&stream={substream}.sdp",
        "rtsp://{creds}{host}:{port}/stream{channel}",
        "rtsp://{creds}{host}:{port}/ch{channel0}/{substream}",
        "rtsp://{creds}{host}:{port}/live",
        "rtsp://{creds}{host}:{port}/11",
        "rtsp://{creds}{host}:{port}/profile{stream}",
    )

    def __init__(self, *a: Any, uri_pattern: str | None = None, channels: int = 1, **kw: Any):
        super().__init__(*a, **kw)
        self.uri_pattern = uri_pattern
        self.channel_count = channels

    async def get_device_info(self) -> DeviceIdentity:
        """Fingerprint from the RTSP OPTIONS server banner."""
        reader = writer = None
        try:
            reader, writer = await asyncio.wait_for(
                asyncio.open_connection(self.host, self.ports.get("rtsp", 554)),
                timeout=self.timeout,
            )
            req = (
                f"OPTIONS rtsp://{self.host}/ RTSP/1.0\r\n"
                "CSeq: 1\r\nUser-Agent: SentriX/1.0\r\n\r\n"
            )
            writer.write(req.encode())
            await writer.drain()
            data = await asyncio.wait_for(reader.read(2048), timeout=self.timeout)
            text = data.decode("utf-8", "ignore")
            server = None
            if m := re.search(r"Server:\s*(.+)", text, re.I):
                server = m.group(1).strip()
            return DeviceIdentity(
                manufacturer=_guess_from_banner(server), model=server, confidence=0.4
            )
        finally:
            if writer:
                writer.close()
                try:
                    await writer.wait_closed()
                except Exception:
                    pass

    async def enumerate_channels(self) -> list[ChannelInfo]:
        out: list[ChannelInfo] = []
        for i in range(self.channel_count):
            out.append(
                ChannelInfo(
                    index=i,
                    name=f"Channel {i + 1}",
                    main_stream=await self.get_stream_uri(i, False),
                    sub_stream=await self.get_stream_uri(i, True),
                )
            )
        return out

    async def get_stream_uri(self, channel: int, substream: bool = False) -> StreamProfile:
        pattern = self.uri_pattern or self.rtsp_patterns[0]
        uri = self.build_rtsp_url(pattern, channel, substream)
        if self.credentials:
            uri = uri.replace("{user}", self.credentials.username).replace(
                "{pwd}", self.credentials.password
            )
        return StreamProfile(uri=uri, is_substream=substream, transport="tcp")

    async def discover_pattern(self) -> str | None:
        """Brute-force the URI pattern library until a stream responds.

        This is what rescues the ₹1,500 no-name camera that ships with no
        documentation and a web UI in Simplified Chinese.
        """
        for pattern in self.rtsp_patterns:
            uri = self.build_rtsp_url(pattern, 0, False)
            if await self._describe_ok(uri):
                self.uri_pattern = pattern
                log.info("rtsp_pattern_found", host=self.host, pattern=pattern)
                return pattern
        return None

    async def _describe_ok(self, uri: str) -> bool:
        reader = writer = None
        try:
            reader, writer = await asyncio.wait_for(
                asyncio.open_connection(self.host, self.ports.get("rtsp", 554)), timeout=4.0
            )
            req = (
                f"DESCRIBE {uri} RTSP/1.0\r\nCSeq: 2\r\n"
                "Accept: application/sdp\r\nUser-Agent: SentriX/1.0\r\n\r\n"
            )
            writer.write(req.encode())
            await writer.drain()
            data = await asyncio.wait_for(reader.read(1024), timeout=4.0)
            return b"RTSP/1.0 200" in data
        except Exception:
            return False
        finally:
            if writer:
                writer.close()
                try:
                    await writer.wait_closed()
                except Exception:
                    pass


# ------------------------------------------------------- OEM fingerprinting
_OEM_SIGNATURES: dict[str, tuple[str, ...]] = {
    "Hikvision": ("hikvision", "hik", "ds-", "hiwatch", "ivms"),
    "Dahua": ("dahua", "dh-", "lechange", "amcrest", "dhi-"),
    "Uniview": ("uniview", "unv", "ipc2", "ipc3"),
    "TVT": ("tvt", "tp-", "nvms"),
    "Xiongmai": ("xiongmai", "xm", "netsurveillance", "dvrip"),
    "Hisilicon": (
        "hisilicon",
        "hi35",
    ),
}

# Indian and international brands that resell OEM hardware. Detecting the
# true manufacturer lets us apply the correct adapter while preserving the
# brand the customer actually bought.
_REBRAND_MAP: dict[str, str] = {
    "cp plus": "Dahua",
    "cpplus": "Dahua",
    "cp-plus": "Dahua",
    "prama": "Hikvision",
    "prama hikvision": "Hikvision",
    "secureye": "Xiongmai",
    "trueview": "Xiongmai",
    "zicom": "Xiongmai",
    "hi-focus": "TVT",
    "hifocus": "TVT",
    "godrej": "Hikvision",
    "godrej security": "Hikvision",
    "sparsh": "Sparsh",
    "matrix": "Matrix",
    "qubo": "Qubo",
    "videocon": "Xiongmai",
    "ezviz": "Hikvision",
    "imou": "Dahua",
    "lechange": "Dahua",
    "amcrest": "Dahua",
    "hiwatch": "Hikvision",
    "annke": "Hikvision",
}


def detect_oem_lineage(
    manufacturer: str | None, model: str | None, firmware: str | None = None
) -> str | None:
    """Identify the true hardware manufacturer behind a rebadged unit."""
    if not manufacturer:
        return None
    mfr = manufacturer.lower().strip()
    if direct := _REBRAND_MAP.get(mfr):
        return direct if direct.lower() != mfr else None

    haystack = " ".join(filter(None, [mfr, (model or "").lower(), (firmware or "").lower()]))
    for oem, sigs in _OEM_SIGNATURES.items():
        if oem.lower() == mfr:
            continue
        if any(s in haystack for s in sigs):
            return oem
    return None


def _guess_from_banner(server: str | None) -> str | None:
    if not server:
        return None
    s = server.lower()
    for oem, sigs in _OEM_SIGNATURES.items():
        if any(sig in s for sig in sigs):
            return oem
    return None
