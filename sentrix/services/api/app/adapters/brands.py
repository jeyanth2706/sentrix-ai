"""Brand-specific adapters.

Each adapter extends the ONVIF baseline with brand knowledge — RTSP URI
patterns, known quirks, ISAPI/CGI enrichment — but **must remain functional
if only ONVIF works**. No feature is permitted to depend on a vendor SDK.

Coverage: Indian brands (CP Plus, Prama, Matrix, Secureye, Sparsh, Godrej,
Trueview, Qubo, Hi-Focus, Zicom, Videocon) and international (Hikvision,
Dahua, UNV, Bosch, Axis, Honeywell, Sony, Panasonic, Hanwha, Tiandy, TVT,
Reolink, EZVIZ, Imou, Tapo/TP-Link VIGI).
"""

from __future__ import annotations

import re
from typing import Any

import httpx

from app.adapters.base import (
    Capability,
    ChannelInfo,
    DeviceIdentity,
    Quirk,
    StorageStatus,
    StreamProfile,
    registry,
)
from app.adapters.onvif import OnvifAdapter
from app.core.logging import get_logger

log = get_logger(__name__)

_C = Capability


# ===========================================================================
# HIKVISION family (also: Prama, Godrej, EZVIZ, HiWatch, Annke)
# ===========================================================================
@registry.register
class HikvisionAdapter(OnvifAdapter):
    """Hikvision + ISAPI enrichment. ONVIF remains the fallback path."""

    adapter_id = "hikvision"
    display_name = "Hikvision (and OEM lineage)"
    version = "1.3.0"
    manufacturers = ("hikvision", "hik", "hiwatch", "annke")
    declared_capabilities = OnvifAdapter.declared_capabilities + (
        _C.GET_STORAGE_STATUS,
        _C.GET_FIRMWARE,
        _C.LIST_USERS,
        _C.SET_CREDENTIALS,
        _C.GET_NETWORK_STATS,
    )
    rtsp_patterns = (
        "rtsp://{creds}{host}:{port}/Streaming/Channels/{channel}0{stream}",
        "rtsp://{creds}{host}:{port}/Streaming/Channels/{channel}01",
        "rtsp://{creds}{host}:{port}/h264/ch{channel}/main/av_stream",
    )

    def _isapi_auth(self) -> httpx.DigestAuth | None:
        if not self.credentials:
            return None
        return httpx.DigestAuth(self.credentials.username, self.credentials.password)

    async def _isapi(self, path: str) -> str | None:
        """ISAPI is enrichment only — failures degrade, never break."""
        url = f"http://{self.host}:{self.ports.get('http', 80)}{path}"
        try:
            async with httpx.AsyncClient(timeout=self.timeout, auth=self._isapi_auth()) as c:
                r = await c.get(url)
                if r.status_code == 200:
                    return r.text
        except Exception as exc:
            log.debug("isapi_failed", host=self.host, path=path, error=str(exc)[:120])
        return None

    async def get_device_info(self) -> DeviceIdentity:
        if xml := await self._isapi("/ISAPI/System/deviceInfo"):

            def tag(t: str) -> str | None:
                m = re.search(rf"<{t}>(.*?)</{t}>", xml, re.S)
                return m.group(1).strip() if m else None

            return DeviceIdentity(
                manufacturer="Hikvision",
                model=tag("model"),
                firmware=tag("firmwareVersion"),
                serial=tag("serialNumber"),
                mac=self.normalise_mac(tag("macAddress")),
                confidence=0.98,
            )
        return await super().get_device_info()

    async def enumerate_channels(self) -> list[ChannelInfo]:
        """NVRs expose many channels; ISAPI enumerates them reliably."""
        if xml := await self._isapi("/ISAPI/ContentMgmt/InputProxy/channels"):
            chans: list[ChannelInfo] = []
            for block in re.findall(r"<InputProxyChannel>(.*?)</InputProxyChannel>", xml, re.S):
                idm = re.search(r"<id>(\d+)</id>", block)
                nm = re.search(r"<name>(.*?)</name>", block)
                if not idm:
                    continue
                idx = int(idm.group(1)) - 1
                chans.append(
                    ChannelInfo(
                        index=idx,
                        name=(nm.group(1).strip() if nm else f"Channel {idx + 1}"),
                        main_stream=await self.get_stream_uri(idx, False),
                        sub_stream=await self.get_stream_uri(idx, True),
                    )
                )
            if chans:
                return chans
        return await super().enumerate_channels()

    async def get_stream_uri(self, channel: int, substream: bool = False) -> StreamProfile:
        uri = self.build_rtsp_url(self.rtsp_patterns[0], channel, substream)
        return StreamProfile(uri=uri, is_substream=substream, transport="tcp")

    async def get_storage_status(self) -> StorageStatus:
        xml = await self._isapi("/ISAPI/ContentMgmt/Storage")
        if not xml:
            return await super().get_storage_status()
        disks: list[dict[str, Any]] = []
        total = used = 0.0
        for blk in re.findall(r"<hdd>(.*?)</hdd>", xml, re.S):

            def g(t: str, _blk: str = blk) -> str | None:
                # _blk is bound per iteration; a bare closure over `blk`
                # would read the last block for every disk.
                m = re.search(rf"<{t}>(.*?)</{t}>", _blk)
                return m.group(1).strip() if m else None

            cap = float(g("capacity") or 0) / 1024
            free = float(g("freeSpace") or 0) / 1024
            total += cap
            used += cap - free
            disks.append(
                {
                    "id": g("id"),
                    "name": g("hddName"),
                    "capacity_gb": round(cap, 1),
                    "free_gb": round(free, 1),
                    "status": g("status"),
                    "health": "ok" if (g("status") or "").lower() == "ok" else "warning",
                }
            )
        return StorageStatus(disks=disks, total_gb=round(total, 1), used_gb=round(used, 1))

    async def reboot(self) -> bool:
        url = f"http://{self.host}:{self.ports.get('http', 80)}/ISAPI/System/reboot"
        try:
            async with httpx.AsyncClient(timeout=self.timeout, auth=self._isapi_auth()) as c:
                r = await c.put(url)
                if r.status_code == 200:
                    return True
        except Exception:
            pass
        return await super().reboot()


@registry.register
class PramaAdapter(HikvisionAdapter):
    """Prama — Hikvision's India JV. Hikvision internals, Indian brand."""

    adapter_id = "prama"
    display_name = "Prama"
    version = "1.1.0"
    manufacturers = ("prama", "prama hikvision", "prama india")


@registry.register
class GodrejAdapter(HikvisionAdapter):
    adapter_id = "godrej"
    display_name = "Godrej Security Solutions"
    version = "1.0.0"
    manufacturers = ("godrej", "godrej security", "godrej security solutions", "seethru")


@registry.register
class EzvizAdapter(HikvisionAdapter):
    """Consumer Hikvision sub-brand. Many models are cloud-only — those are
    documented as Limited Support rather than circumvented."""

    adapter_id = "ezviz"
    display_name = "EZVIZ"
    version = "1.0.0"
    manufacturers = ("ezviz",)
    rtsp_patterns = ("rtsp://{creds}{host}:{port}/h264/ch{channel}/main/av_stream",)


# ===========================================================================
# DAHUA family (also: CP Plus, Imou, Amcrest, Lechange)
# ===========================================================================
@registry.register
class DahuaAdapter(OnvifAdapter):
    """Dahua + CGI enrichment."""

    adapter_id = "dahua"
    display_name = "Dahua (and OEM lineage)"
    version = "1.3.0"
    manufacturers = ("dahua", "amcrest", "lechange")
    declared_capabilities = OnvifAdapter.declared_capabilities + (
        _C.GET_STORAGE_STATUS,
        _C.GET_FIRMWARE,
        _C.SET_CREDENTIALS,
    )
    rtsp_patterns = (
        "rtsp://{creds}{host}:{port}/cam/realmonitor?channel={channel}&subtype={substream}",
    )

    async def _cgi(self, path: str) -> str | None:
        url = f"http://{self.host}:{self.ports.get('http', 80)}{path}"
        auth = (
            httpx.DigestAuth(self.credentials.username, self.credentials.password)
            if self.credentials
            else None
        )
        try:
            async with httpx.AsyncClient(timeout=self.timeout, auth=auth) as c:
                r = await c.get(url)
                if r.status_code == 200:
                    return r.text
        except Exception as exc:
            log.debug("dahua_cgi_failed", host=self.host, path=path, error=str(exc)[:120])
        return None

    @staticmethod
    def _kv(text: str) -> dict[str, str]:
        out: dict[str, str] = {}
        for line in text.splitlines():
            if "=" in line:
                k, v = line.split("=", 1)
                out[k.strip()] = v.strip()
        return out

    async def get_device_info(self) -> DeviceIdentity:
        typ = await self._cgi("/cgi-bin/magicBox.cgi?action=getDeviceType")
        ver = await self._cgi("/cgi-bin/magicBox.cgi?action=getSoftwareVersion")
        sn = await self._cgi("/cgi-bin/magicBox.cgi?action=getSerialNo")
        if typ or ver:
            return DeviceIdentity(
                manufacturer="Dahua",
                model=self._kv(typ or "").get("type"),
                firmware=self._kv(ver or "").get("version"),
                serial=self._kv(sn or "").get("sn"),
                confidence=0.95,
            )
        return await super().get_device_info()

    async def get_stream_uri(self, channel: int, substream: bool = False) -> StreamProfile:
        return StreamProfile(
            uri=self.build_rtsp_url(self.rtsp_patterns[0], channel, substream),
            is_substream=substream,
            transport="tcp",
        )

    async def enumerate_channels(self) -> list[ChannelInfo]:
        text = await self._cgi(
            "/cgi-bin/magicBox.cgi?action=getProductDefinition&name=MaxRemoteInputChannels"
        )
        count = 1
        if text and (m := re.search(r"=\s*(\d+)", text)):
            count = max(1, min(int(m.group(1)), 128))
        if count == 1:
            return await super().enumerate_channels()
        return [
            ChannelInfo(
                index=i,
                name=f"Channel {i + 1}",
                main_stream=await self.get_stream_uri(i, False),
                sub_stream=await self.get_stream_uri(i, True),
            )
            for i in range(count)
        ]

    async def get_storage_status(self) -> StorageStatus:
        text = await self._cgi("/cgi-bin/storageDevice.cgi?action=getDeviceAllInfo")
        if not text:
            return await super().get_storage_status()
        kv = self._kv(text)
        disks: list[dict[str, Any]] = []
        total = used = 0.0
        for i in range(8):
            tk = f"list.info[{i}].Detail[0].TotalBytes"
            uk = f"list.info[{i}].Detail[0].UsedBytes"
            if tk not in kv:
                continue
            t = float(kv[tk]) / 1024**3
            u = float(kv.get(uk, 0)) / 1024**3
            total += t
            used += u
            disks.append(
                {
                    "id": f"hdd{i}",
                    "capacity_gb": round(t, 1),
                    "used_gb": round(u, 1),
                    "health": "ok",
                }
            )
        return StorageStatus(disks=disks, total_gb=round(total, 1), used_gb=round(used, 1))


@registry.register
class CPPlusAdapter(DahuaAdapter):
    """CP Plus — India's largest brand (~45% share post-STQC).

    Dahua-derived platform. Most STQC/ER-certified models in the market.
    """

    adapter_id = "cpplus"
    display_name = "CP Plus"
    version = "1.2.0"
    manufacturers = ("cp plus", "cpplus", "cp-plus", "aditya infotech", "cp plus world")
    rtsp_patterns = (
        "rtsp://{creds}{host}:{port}/cam/realmonitor?channel={channel}&subtype={substream}",
        "rtsp://{creds}{host}:{port}/live/ch{channel0}_{substream}",
    )


@registry.register
class ImouAdapter(DahuaAdapter):
    adapter_id = "imou"
    display_name = "Imou"
    version = "1.0.0"
    manufacturers = ("imou",)


# ===========================================================================
# UNIVIEW
# ===========================================================================
@registry.register
class UniviewAdapter(OnvifAdapter):
    adapter_id = "uniview"
    display_name = "Uniview (UNV)"
    version = "1.1.0"
    manufacturers = ("uniview", "unv")
    declared_capabilities = OnvifAdapter.declared_capabilities + (_C.GET_STORAGE_STATUS,)
    rtsp_patterns = (
        "rtsp://{creds}{host}:{port}/media/video{stream}",
        "rtsp://{creds}{host}:{port}/unicast/c{channel}/s{stream}/live",
    )

    async def get_stream_uri(self, channel: int, substream: bool = False) -> StreamProfile:
        try:
            return await super().get_stream_uri(channel, substream)
        except Exception:
            return StreamProfile(
                uri=self.build_rtsp_url(self.rtsp_patterns[0], channel, substream),
                is_substream=substream,
            )


# ===========================================================================
# INDIAN MANUFACTURERS
# ===========================================================================
@registry.register
class MatrixAdapter(OnvifAdapter):
    """Matrix Comsec — Indian OEM, strong STQC/ER compliance posture."""

    adapter_id = "matrix"
    display_name = "Matrix Comsec"
    version = "1.1.0"
    manufacturers = ("matrix", "matrix comsec")
    declared_capabilities = OnvifAdapter.declared_capabilities + (_C.RELAY_OUTPUT,)
    rtsp_patterns = (
        "rtsp://{creds}{host}:{port}/cam/realmonitor?channel={channel}&subtype={substream}",
        "rtsp://{creds}{host}:{port}/profile{stream}",
    )


@registry.register
class SparshAdapter(OnvifAdapter):
    """Sparsh CCTV — Indian OEM focused on critical infrastructure."""

    adapter_id = "sparsh"
    display_name = "Sparsh CCTV"
    version = "1.0.0"
    manufacturers = ("sparsh", "sparsh cctv")
    rtsp_patterns = (
        "rtsp://{creds}{host}:{port}/profile{stream}",
        "rtsp://{creds}{host}:{port}/live/ch{channel0}",
    )


@registry.register
class SecureyeAdapter(OnvifAdapter):
    """Secureye — Xiongmai-derived. Notoriously partial ONVIF."""

    adapter_id = "secureye"
    display_name = "Secureye"
    version = "1.0.0"
    manufacturers = ("secureye",)
    rtsp_patterns = (
        "rtsp://{creds}{host}:{port}/user={user}&password={pwd}&channel={channel}&stream={substream}.sdp",
        "rtsp://{creds}{host}:{port}/live/ch{channel0}_{substream}",
    )

    def __init__(self, *a: Any, **kw: Any) -> None:
        super().__init__(*a, **kw)
        # Observed on real units: WSSE rejected, digest required, TCP only.
        self.quirks.update(
            {Quirk.ONVIF_AUTH_DIGEST_ONLY, Quirk.RTSP_REQUIRES_TCP, Quirk.SUBSCRIPTION_RENEW_BROKEN}
        )


@registry.register
class TrueviewAdapter(SecureyeAdapter):
    adapter_id = "trueview"
    display_name = "Trueview"
    version = "1.0.0"
    manufacturers = ("trueview", "true view")


@registry.register
class ZicomAdapter(SecureyeAdapter):
    """Zicom legacy estates — best-effort support."""

    adapter_id = "zicom"
    display_name = "Zicom (legacy)"
    version = "1.0.0"
    manufacturers = ("zicom",)


@registry.register
class VideoconAdapter(SecureyeAdapter):
    adapter_id = "videocon"
    display_name = "Videocon (legacy)"
    version = "1.0.0"
    manufacturers = ("videocon",)


@registry.register
class HiFocusAdapter(OnvifAdapter):
    adapter_id = "hifocus"
    display_name = "Hi-Focus"
    version = "1.0.0"
    manufacturers = ("hi-focus", "hifocus", "hi focus")
    rtsp_patterns = (
        "rtsp://{creds}{host}:{port}/ch{channel0}/{substream}",
        "rtsp://{creds}{host}:{port}/live/ch{channel0}_{substream}",
    )


@registry.register
class QuboAdapter(OnvifAdapter):
    """Qubo (Hero Electronix) — consumer Wi-Fi. Often cloud-relay only."""

    adapter_id = "qubo"
    display_name = "Qubo"
    version = "1.0.0"
    manufacturers = ("qubo", "hero electronix")
    rtsp_patterns = ("rtsp://{creds}{host}:{port}/live",)


@registry.register
class TVTAdapter(OnvifAdapter):
    adapter_id = "tvt"
    display_name = "TVT"
    version = "1.0.0"
    manufacturers = ("tvt", "tvt digital")
    rtsp_patterns = (
        "rtsp://{creds}{host}:{port}/profile{stream}",
        "rtsp://{creds}{host}:{port}/chID={channel}&streamType={substream}",
    )


# ===========================================================================
# INTERNATIONAL ENTERPRISE
# ===========================================================================
@registry.register
class AxisAdapter(OnvifAdapter):
    """Axis — reference-quality ONVIF plus VAPIX."""

    adapter_id = "axis"
    display_name = "Axis Communications"
    version = "1.1.0"
    manufacturers = ("axis", "axis communications")
    declared_capabilities = OnvifAdapter.declared_capabilities + (
        _C.GET_FIRMWARE,
        _C.LIST_USERS,
        _C.TWO_WAY_AUDIO,
        _C.RELAY_OUTPUT,
    )
    rtsp_patterns = (
        "rtsp://{creds}{host}:{port}/axis-media/media.amp?videocodec=h264&resolution={res}",
        "rtsp://{creds}{host}:{port}/axis-media/media.amp",
    )

    async def get_device_info(self) -> DeviceIdentity:
        url = (
            f"http://{self.host}:{self.ports.get('http', 80)}"
            "/axis-cgi/param.cgi?action=list&group=Brand,Properties.System"
        )
        auth = (
            httpx.DigestAuth(self.credentials.username, self.credentials.password)
            if self.credentials
            else None
        )
        try:
            async with httpx.AsyncClient(timeout=self.timeout, auth=auth) as c:
                r = await c.get(url)
                if r.status_code == 200:
                    kv = dict(ln.split("=", 1) for ln in r.text.splitlines() if "=" in ln)
                    return DeviceIdentity(
                        manufacturer="Axis",
                        model=kv.get("root.Brand.ProdNbr"),
                        firmware=kv.get("root.Properties.System.Version"),
                        serial=kv.get("root.Properties.System.SerialNumber"),
                        confidence=0.98,
                    )
        except Exception:
            pass
        return await super().get_device_info()


@registry.register
class BoschAdapter(OnvifAdapter):
    adapter_id = "bosch"
    display_name = "Bosch Security Systems"
    version = "1.0.0"
    manufacturers = ("bosch", "bosch security")
    declared_capabilities = OnvifAdapter.declared_capabilities + (
        _C.RELAY_OUTPUT,
        _C.TWO_WAY_AUDIO,
    )
    rtsp_patterns = (
        "rtsp://{creds}{host}:{port}/rtsp_tunnel?h26x=4&line={channel0}&inst={stream}",
    )


@registry.register
class HanwhaAdapter(OnvifAdapter):
    adapter_id = "hanwha"
    display_name = "Hanwha Vision (Wisenet)"
    version = "1.0.0"
    manufacturers = ("hanwha", "hanwha vision", "wisenet", "samsung techwin")
    rtsp_patterns = ("rtsp://{creds}{host}:{port}/profile{stream}/media.smp",)


@registry.register
class HoneywellAdapter(OnvifAdapter):
    adapter_id = "honeywell"
    display_name = "Honeywell Commercial Security"
    version = "1.0.0"
    manufacturers = ("honeywell", "honeywell security")
    rtsp_patterns = (
        "rtsp://{creds}{host}:{port}/ch{channel0}/{substream}",
        "rtsp://{creds}{host}:{port}/profile{stream}",
    )


@registry.register
class PanasonicAdapter(OnvifAdapter):
    adapter_id = "panasonic"
    display_name = "Panasonic / i-PRO"
    version = "1.0.0"
    manufacturers = ("panasonic", "i-pro", "ipro")
    rtsp_patterns = ("rtsp://{creds}{host}:{port}/MediaInput/h264/stream_{stream}",)


@registry.register
class SonyAdapter(OnvifAdapter):
    adapter_id = "sony"
    display_name = "Sony"
    version = "1.0.0"
    manufacturers = ("sony",)
    rtsp_patterns = ("rtsp://{creds}{host}:{port}/media/video{stream}",)


@registry.register
class TiandyAdapter(OnvifAdapter):
    adapter_id = "tiandy"
    display_name = "Tiandy"
    version = "1.0.0"
    manufacturers = ("tiandy",)
    rtsp_patterns = ("rtsp://{creds}{host}:{port}/Streaming/Channels/{channel}0{stream}",)


@registry.register
class ReolinkAdapter(OnvifAdapter):
    adapter_id = "reolink"
    display_name = "Reolink"
    version = "1.0.0"
    manufacturers = ("reolink",)
    rtsp_patterns = (
        "rtsp://{creds}{host}:{port}/h264Preview_{channel:02d}_main",
        "rtsp://{creds}{host}:{port}/h264Preview_{channel:02d}_sub",
    )

    async def get_stream_uri(self, channel: int, substream: bool = False) -> StreamProfile:
        suffix = "sub" if substream else "main"
        uri = self.build_rtsp_url(
            f"rtsp://{{creds}}{{host}}:{{port}}/h264Preview_{channel + 1:02d}_{suffix}",
            channel,
            substream,
        )
        return StreamProfile(uri=uri, is_substream=substream)


@registry.register
class TPLinkVigiAdapter(OnvifAdapter):
    """TP-Link VIGI (business) and Tapo (consumer)."""

    adapter_id = "tplink_vigi"
    display_name = "TP-Link VIGI / Tapo"
    version = "1.0.0"
    manufacturers = ("tp-link", "tplink", "vigi", "tapo")
    rtsp_patterns = (
        "rtsp://{creds}{host}:{port}/stream{channel}",
        "rtsp://{creds}{host}:{port}/stream{stream}",
    )

    async def get_stream_uri(self, channel: int, substream: bool = False) -> StreamProfile:
        # Tapo convention: stream1 = main, stream2 = sub
        n = 2 if substream else 1
        uri = self.build_rtsp_url(
            f"rtsp://{{creds}}{{host}}:{{port}}/stream{n}", channel, substream
        )
        return StreamProfile(uri=uri, is_substream=substream)


@registry.register
class XiongmaiAdapter(OnvifAdapter):
    """Xiongmai / generic Chinese OEM boards behind many no-name DVRs.

    These are the ₹1,500 units that make up a large share of the Indian
    installed base. Partial ONVIF, idiosyncratic RTSP, frequently no docs.
    """

    adapter_id = "xiongmai"
    display_name = "Xiongmai / Generic OEM"
    version = "1.0.0"
    manufacturers = ("xiongmai", "xm", "generic oem", "netsurveillance")
    rtsp_patterns = (
        "rtsp://{creds}{host}:{port}/user={user}&password={pwd}&channel={channel}&stream={substream}.sdp",
        "rtsp://{creds}{host}:{port}/live/ch{channel0}_{substream}",
        "rtsp://{creds}{host}:{port}/11",
    )

    def __init__(self, *a: Any, **kw: Any) -> None:
        super().__init__(*a, **kw)
        self.quirks.update(
            {
                Quirk.RTSP_REQUIRES_TCP,
                Quirk.ONVIF_AUTH_DIGEST_ONLY,
                Quirk.CONCURRENT_SESSION_LIMIT,
                Quirk.SNAPSHOT_RETURNS_STALE,
            }
        )


def adapter_count() -> int:
    return len(registry.all())
