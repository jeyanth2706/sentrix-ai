"""NVR/DVR channel enumeration — the under-enumeration defect and its fix.

The defect these tests pin down: ``OnvifAdapter.enumerate_channels`` read the
first ONVIF media profile and returned a single channel. A 16-channel
recorder publishes one profile *per input per stream quality*, so it was
onboarded as a one-camera device. Fifteen cameras silently missing is worse
than an outright failure, because nothing looks wrong.

The correction groups media profiles by the video source they are bound to.
Every test here drives the real ``enumerate_channels`` implementation against
recorded SOAP payloads shaped like the ones the affected firmwares return —
no adapter method is stubbed out, only the network transport.
"""

from __future__ import annotations

from xml.etree import ElementTree as ET

import pytest

from app.adapters.base import DeviceCredentials, Quirk
from app.adapters.onvif import OnvifAdapter, _group_by_source, _video_source_token

ENVELOPE = (
    '<?xml version="1.0" encoding="UTF-8"?>'
    '<s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope"'
    ' xmlns:trt="http://www.onvif.org/ver10/media/wsdl"'
    ' xmlns:tt="http://www.onvif.org/ver10/schema">'
    "<s:Body>{body}</s:Body></s:Envelope>"
)


def _profile(token: str, name: str, source: str | None, w: int, h: int, *, ptz: bool = False,
             audio: bool = False) -> str:
    """One <trt:Profiles> element as a real device returns it."""
    vsc = (
        f'<tt:VideoSourceConfiguration token="{token}_vsc">'
        f"<tt:SourceToken>{source}</tt:SourceToken>"
        "</tt:VideoSourceConfiguration>"
        if source is not None
        else ""
    )
    return (
        f'<trt:Profiles token="{token}">'
        f"<tt:Name>{name}</tt:Name>"
        f"{vsc}"
        "<tt:VideoEncoderConfiguration>"
        "<tt:Encoding>H264</tt:Encoding>"
        f"<tt:Resolution><tt:Width>{w}</tt:Width><tt:Height>{h}</tt:Height></tt:Resolution>"
        "<tt:RateControl><tt:FrameRateLimit>15</tt:FrameRateLimit></tt:RateControl>"
        "</tt:VideoEncoderConfiguration>"
        + ('<tt:PTZConfiguration token="ptz"/>' if ptz else "")
        + ('<tt:AudioEncoderConfiguration token="aud"/>' if audio else "")
        + "</trt:Profiles>"
    )


def _stream_uri_response(uri: str) -> str:
    return (
        "<trt:GetStreamUriResponse><trt:MediaUri>"
        f"<tt:Uri>{uri}</tt:Uri>"
        "</trt:MediaUri></trt:GetStreamUriResponse>"
    )


class FakeOnvif(OnvifAdapter):
    """Real adapter, fake transport.

    Only ``_soap`` — the HTTP boundary — is replaced. Profile parsing,
    grouping, stream-URI resolution and quirk detection all run for real.
    """

    def __init__(self, profiles_xml: str, *, failing_tokens: set[str] | None = None) -> None:
        super().__init__("192.0.2.10", DeviceCredentials("admin", "secret"))
        self._profiles_xml = profiles_xml
        self._failing = failing_tokens or set()
        self.soap_calls: list[str] = []

    async def _soap(self, body: str, url: str | None = None, service: str = "device") -> ET.Element:
        self.soap_calls.append(body)
        if "GetProfiles" in body:
            return ET.fromstring(ENVELOPE.format(body=self._profiles_xml))
        if "GetStreamUri" in body:
            token = body.split("<trt:ProfileToken>")[1].split("</trt:ProfileToken>")[0]
            if token in self._failing:
                raise RuntimeError(f"input {token} is not connected")
            return ET.fromstring(
                ENVELOPE.format(body=_stream_uri_response(f"rtsp://192.0.2.10:554/{token}"))
            )
        raise AssertionError(f"unexpected SOAP call: {body[:80]}")


# ------------------------------------------------------- the defect itself
@pytest.mark.asyncio
async def test_sixteen_channel_nvr_enumerates_sixteen_channels() -> None:
    """The regression that started this: 16 inputs must not collapse to one."""
    xml = "".join(
        _profile(f"profile_{i}_main", f"Camera {i}", f"VideoSource_{i}", 1920, 1080)
        + _profile(f"profile_{i}_sub", f"Camera {i}", f"VideoSource_{i}", 640, 360)
        for i in range(1, 17)
    )
    channels = await FakeOnvif(xml).enumerate_channels()

    assert len(channels) == 16, (
        f"a 16-input recorder enumerated as {len(channels)} channel(s) — this is the "
        "under-enumeration defect: profiles were read but not grouped by video source"
    )
    assert [c.index for c in channels] == list(range(16))


@pytest.mark.asyncio
async def test_nvr_channels_are_ordered_by_input_number_not_lexically() -> None:
    """ch10 must sort after ch9, or on-screen numbers stop matching the rack."""
    xml = "".join(
        _profile(f"p{i}", f"Camera {i}", f"ch{i}", 1920, 1080) for i in (1, 2, 9, 10, 11)
    )
    channels = await FakeOnvif(xml).enumerate_channels()
    assert [c.name for c in channels] == [
        "Camera 1", "Camera 2", "Camera 9", "Camera 10", "Camera 11",
    ]


@pytest.mark.asyncio
async def test_each_nvr_channel_gets_its_own_stream_uri() -> None:
    """Sixteen channels pointing at one stream would be worse than one channel."""
    xml = "".join(
        _profile(f"main_{i}", f"Camera {i}", f"VideoSource_{i}", 1920, 1080) for i in range(1, 5)
    )
    channels = await FakeOnvif(xml).enumerate_channels()
    uris = [c.main_stream.uri for c in channels if c.main_stream]
    assert len(set(uris)) == 4, "channels must not share a stream URI"


@pytest.mark.asyncio
async def test_main_and_sub_stream_are_paired_within_one_channel() -> None:
    """Two qualities of one input are one channel, not two cameras."""
    xml = (
        _profile("main", "Front Gate", "VideoSource_1", 1920, 1080)
        + _profile("sub", "Front Gate", "VideoSource_1", 640, 360)
    )
    channels = await FakeOnvif(xml).enumerate_channels()
    assert len(channels) == 1
    ch = channels[0]
    assert ch.main_stream and ch.main_stream.width == 1920
    assert ch.sub_stream and ch.sub_stream.is_substream


# ------------------------------------------------- IP camera stays unchanged
@pytest.mark.asyncio
async def test_single_sensor_camera_still_returns_exactly_one_channel() -> None:
    """The fix must not turn every camera's stream profiles into channels."""
    xml = (
        _profile("main", "MainStream", "VideoSourceToken", 2592, 1944)
        + _profile("sub", "SubStream", "VideoSourceToken", 704, 576)
        + _profile("third", "MobileStream", "VideoSourceToken", 352, 288)
    )
    channels = await FakeOnvif(xml).enumerate_channels()
    assert len(channels) == 1
    assert channels[0].index == 0


@pytest.mark.asyncio
async def test_device_with_no_profiles_still_yields_one_channel() -> None:
    """A camera that streams but refuses enumeration must remain onboardable."""
    channels = await FakeOnvif("").enumerate_channels()
    assert len(channels) == 1
    assert channels[0].name == "Channel 1"


# ------------------------------------------------------ ambiguity is flagged
@pytest.mark.asyncio
async def test_missing_source_binding_is_flagged_not_guessed() -> None:
    """No source token means we cannot count inputs — say so, do not invent."""
    xml = "".join(_profile(f"p{i}", f"Stream {i}", None, 1920, 1080) for i in range(1, 5))
    adapter = FakeOnvif(xml)
    channels = await adapter.enumerate_channels()

    assert len(channels) == 1, "unknown grouping must not be inflated into 4 cameras"
    assert Quirk.ONVIF_NO_VIDEO_SOURCE_TOKEN in adapter.quirks, (
        "the ambiguity must be recorded as a quirk so the UI can say the channel "
        "count may be incomplete, rather than presenting 1 as confirmed"
    )


@pytest.mark.asyncio
async def test_single_profile_without_source_is_not_flagged_as_ambiguous() -> None:
    """One profile and one channel is not ambiguous — do not cry wolf."""
    adapter = FakeOnvif(_profile("only", "Camera", None, 1280, 720))
    await adapter.enumerate_channels()
    assert Quirk.ONVIF_NO_VIDEO_SOURCE_TOKEN not in adapter.quirks


@pytest.mark.asyncio
async def test_source_falls_back_to_configuration_token() -> None:
    """Some firmwares only carry input identity on the configuration token."""
    xml = (
        '<trt:Profiles token="a"><tt:Name>Cam A</tt:Name>'
        '<tt:VideoSourceConfiguration token="ch1_vsc"/>'
        "<tt:VideoEncoderConfiguration><tt:Encoding>H264</tt:Encoding>"
        "<tt:Resolution><tt:Width>1920</tt:Width><tt:Height>1080</tt:Height></tt:Resolution>"
        "</tt:VideoEncoderConfiguration></trt:Profiles>"
        '<trt:Profiles token="b"><tt:Name>Cam B</tt:Name>'
        '<tt:VideoSourceConfiguration token="ch2_vsc"/>'
        "<tt:VideoEncoderConfiguration><tt:Encoding>H264</tt:Encoding>"
        "<tt:Resolution><tt:Width>1920</tt:Width><tt:Height>1080</tt:Height></tt:Resolution>"
        "</tt:VideoEncoderConfiguration></trt:Profiles>"
    )
    channels = await FakeOnvif(xml).enumerate_channels()
    assert len(channels) == 2


# --------------------------------------------------- partial recorder faults
@pytest.mark.asyncio
async def test_one_dead_input_does_not_lose_the_other_channels() -> None:
    """The usual NVR reality: 16 inputs licensed, 14 cameras actually wired."""
    xml = "".join(
        _profile(f"main_{i}", f"Camera {i}", f"VideoSource_{i}", 1920, 1080) for i in range(1, 5)
    )
    adapter = FakeOnvif(xml, failing_tokens={"main_2", "main_3"})
    channels = await adapter.enumerate_channels()

    assert len(channels) == 4, "a dead input must not truncate enumeration"
    with_stream = [c for c in channels if c.main_stream]
    assert len(with_stream) == 2
    # The dead inputs are present and visibly streamless — never dropped, and
    # never presented as working.
    assert [c.name for c in channels if not c.main_stream] == ["Camera 2", "Camera 3"]


@pytest.mark.asyncio
async def test_ptz_and_audio_are_taken_from_any_profile_of_the_input() -> None:
    """A PTZ dome's capability often sits only on its main profile."""
    xml = (
        _profile("main", "Dome", "VideoSource_1", 1920, 1080, ptz=True, audio=True)
        + _profile("sub", "Dome", "VideoSource_1", 640, 360)
    )
    channels = await FakeOnvif(xml).enumerate_channels()
    assert channels[0].is_ptz and channels[0].has_audio


@pytest.mark.asyncio
async def test_low_resolution_substream_still_raises_its_quirk() -> None:
    """Existing quirk detection must survive the regrouping."""
    xml = (
        _profile("main", "Cam", "VideoSource_1", 1920, 1080)
        + _profile("sub", "Cam", "VideoSource_1", 320, 240)
    )
    adapter = FakeOnvif(xml)
    await adapter.enumerate_channels()
    assert Quirk.SUBSTREAM_LOW_RES in adapter.quirks


@pytest.mark.asyncio
async def test_get_stream_uri_addresses_the_requested_nvr_channel() -> None:
    """Channel 3 of a recorder must return channel 3's stream, not channel 1's."""
    xml = "".join(
        _profile(f"main_{i}", f"Camera {i}", f"VideoSource_{i}", 1920, 1080) for i in range(1, 5)
    )
    adapter = FakeOnvif(xml)
    prof = await adapter.get_stream_uri(2)
    assert prof.uri.endswith("main_3")


# ------------------------------------------------------------- unit helpers
def test_video_source_token_returns_none_when_binding_absent() -> None:
    el = ET.fromstring(
        '<trt:Profiles xmlns:trt="http://www.onvif.org/ver10/media/wsdl" token="x"/>'
    )
    assert _video_source_token(el) is None


def test_group_by_source_keeps_unknown_sources_last() -> None:
    grouped = _group_by_source(
        [
            {"source": None, "token": "z"},
            {"source": "ch2", "token": "b"},
            {"source": "ch1", "token": "a"},
        ]
    )
    assert [g[0] for g in grouped] == ["ch1", "ch2", None]
