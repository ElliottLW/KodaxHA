"""RTSP bridge and pan/tilt checks against a fake camera. No Home Assistant needed.

    pip install aiohttp cryptography av
    python tests/test_bridge.py
"""
import asyncio
import pathlib
import socket
import struct
import sys
import types
from fractions import Fraction

import av

# Load the two protocol modules without running the integration's __init__.
package = types.ModuleType("kodaxha")
package.__path__ = [str(pathlib.Path(__file__).parents[1] / "custom_components" / "kodaxha")]
sys.modules["kodaxha"] = package

from kodaxha import rtsp_server, vlvl  # noqa: E402


class FakeHTTP:
    def __init__(self, body: str) -> None:
        self.body = body

    def get(self, url, timeout=None):
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def text(self) -> str:
        return self.body


async def opens(port: str) -> bool:
    rx = vlvl.VLVLFrameReceiver("192.0.2.1", "192.0.2.2", "AABBCCDDEEFF")
    body = f"get_session_key: error=200,port1={port}&key={'ab' * 16}&surl=relay"
    opened = await rx.open(FakeHTTP(body))
    rx.close()
    return opened


class RefusingCamera:
    def __init__(self, *args) -> None:
        pass

    async def open(self, http) -> bool:
        return False

    def close(self) -> None:
        pass


async def check_refused_sessions() -> None:
    assert await opens("49000") and not await opens("-1")
    assert "abab" not in vlvl._log_safe_response("key=" + "ab" * 16)

    # retries slow down while the camera keeps refusing
    rtsp_server.VLVLFrameReceiver = RefusingCamera
    delays: list[float] = []
    real_sleep = asyncio.sleep

    async def fake_sleep(seconds):
        delays.append(seconds)
        if len(delays) == 7:
            raise asyncio.CancelledError
        await real_sleep(0)

    server = rtsp_server.KodaxRTSPServer("192.0.2.1", "192.0.2.2")
    asyncio.sleep = fake_sleep
    try:
        await server._stream_loop()
    except asyncio.CancelledError:
        pass
    finally:
        asyncio.sleep = real_sleep
    assert delays == [2, 4, 8, 16, 32, 60, 60], delays


async def check_loss_waits_for_keyframe() -> None:
    camera = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    camera.bind(("127.0.0.1", 0))
    rx = vlvl.VLVLFrameReceiver("127.0.0.1", "127.0.0.1", "AABBCCDDEEFF")
    rx._sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    rx._sock.bind(("127.0.0.1", 0))
    rx._sock.setblocking(False)
    rx._camera_port = camera.getsockname()[1]

    def send(seq: int, name: str, start: int | None = None, count: int = 1) -> None:
        nal = 5 if name.startswith("I") else 1
        header = struct.pack(">4sHIHII", b"VLVL", 0x0A, seq, count, seq if start is None else start, seq)
        camera.sendto(header + bytes((0, 0, 1, nal)) + name.encode(), rx._sock.getsockname())

    async def feed() -> None:
        send(0, "I0")
        send(1, "P1")
        send(3, "P3")  # frame 2 never arrives at all
        send(4, "P4")
        await asyncio.sleep(0.4)
        send(5, "P5")
        send(6, "I6")
        send(7, "P7", count=2)  # second packet never arrives
        send(9, "P9")
        await asyncio.sleep(0.4)
        send(10, "I10")
        send(12, "P12")  # 11 arrives late, but in time
        await asyncio.sleep(0.05)
        send(11, "P11")

    got: list[str] = []

    async def collect() -> None:
        async for frame in rx.frame_stream(mode=vlvl.STREAM_MODE_PREVIEW):
            got.append(frame[4:].decode())
            if got[-1] == "P12":
                return

    await asyncio.wait_for(asyncio.gather(feed(), collect()), 10)
    rx.close()
    camera.close()
    assert got == ["I0", "P1", "I6", "I10", "P11", "P12"], got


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
    await check_refused_sessions()
    await check_loss_waits_for_keyframe()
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
