"""RTSP bridge and pan/tilt checks against a fake camera. No Home Assistant needed.

    pip install aiohttp cryptography av
    python tests/test_bridge.py
"""
import asyncio
import pathlib
import sys
import types
from fractions import Fraction

import av

# Load the two protocol modules without running the integration's __init__.
package = types.ModuleType("kodaxha")
package.__path__ = [str(pathlib.Path(__file__).parents[1] / "custom_components" / "kodaxha")]
sys.modules["kodaxha"] = package

from kodaxha import rtsp_server  # noqa: E402


def encode_video(count: int) -> list[bytes]:
    encoder = av.CodecContext.create("libx264", "w")
    encoder.width, encoder.height, encoder.pix_fmt = 320, 240, "yuv420p"
    encoder.time_base = Fraction(1, 15)
    encoder.options = {"tune": "zerolatency", "x264-params": "keyint=15:repeat-headers=1"}
    frames = []
    for i in range(count):
        frame = av.VideoFrame(320, 240, "yuv420p")
        frame.pts = i
        frames += [bytes(packet) for packet in encoder.encode(frame)]
    return frames


FRAMES = encode_video(45)
SENT: list[str] = []


class FakeCamera:
    def __init__(self, *args) -> None:
        pass

    async def open(self, http) -> bool:
        return True

    async def frame_stream(self, on_audio=None, with_timestamps=False):
        for i in range(10_000):
            ms = 1000 + i * 66
            on_audio(bytes(512), ms)
            yield FRAMES[i % len(FRAMES)], ms
            await asyncio.sleep(0.02)

    async def send_command(self, req, params, timeout=2.0):
        SENT.append(req)
        if req == "motor_up":
            raise OSError("boom")
        return f"{req}: 0"

    def close(self) -> None:
        pass


def play(url: str) -> dict[str, int]:
    """Open the stream as a real RTSP client and count decoded frames per track."""
    counts = {"video": 0, "audio": 0}
    with av.open(url, options={"rtsp_transport": "tcp"}, timeout=10) as container:
        assert [s.codec_context.name for s in container.streams] == ["h264", "g722"]
        for packet in container.demux():
            counts[packet.stream.type] += len(packet.decode())
            if counts["video"] >= 20 and counts["audio"] >= 5:
                return counts
    return counts


async def main() -> None:
    rtsp_server.VLVLFrameReceiver = FakeCamera

    async def fake_mac(ip, http):
        return "AABBCCDDEEFF"

    rtsp_server.get_camera_mac = fake_mac
    server = rtsp_server.KodaxRTSPServer("192.0.2.1", "192.0.2.2")
    assert await server.start(None)

    # pan/tilt while nobody is watching uses its own session
    await server.nudge("left")
    assert SENT == ["motor_left", "motor_stop"], SENT
    assert await server.calibrate() == "0"

    # the motor is stopped even if the move fails
    SENT.clear()
    try:
        await server.nudge("up")
    except OSError:
        pass
    assert SENT == ["motor_up", "motor_stop"], SENT

    counts = await asyncio.wait_for(asyncio.to_thread(play, server.rtsp_url), 30)
    assert counts["video"] >= 20 and counts["audio"] >= 5, counts

    # while streaming, commands share the stream's session
    assert server._command_rx is None and server._rx is not None
    await server.nudge("right")
    assert server._command_rx is None

    await server.stop()
    print("ok", counts)


asyncio.run(main())
