"""Minimal async RTSP/RTP server for KodaxHA.

This module implements a self-contained asyncio RTSP server that bridges the
Kodak VLVL P2P UDP stream into a standard RTSP connection that Home Assistant's
stream integration (and other RTSP-capable clients) can consume.

Architecture:
  ┌──────────────┐  UDP VLVL  ┌──────────────────┐  TCP RTSP  ┌────────────┐
  │ Kodak camera │──────────►│  VLVLFrameReceiver│◄──────────►│  HA stream │
  └──────────────┘            └──────────────────┘            └────────────┘

The server listens on an OS-assigned TCP port (loopback only). One VLVL
session feeds every connected client, and it only runs while someone is
watching: it starts on the first PLAY and stops _IDLE_STOP_S after the last
client leaves (the camera is battery powered, and streaming costs power and
Wi-Fi airtime).

Protocol notes:
  • RTSP is implemented as a subset: OPTIONS / DESCRIBE / SETUP / PLAY / TEARDOWN
  • Video is delivered as RTP H264 RFC 6184 over TCP (interleaved, RFC 2326 §10.12)
  • NALUs larger than _RTP_MAX_PAYLOAD_BYTES are fragmented with FU-A (RFC 6184 §5.8)
  • RTP timestamps come from the camera's capture times, so players can smooth
    out the bursts the camera's Wi-Fi delivers frames in
  • Audio is passed through as G.722 (RTP payload type 9), not transcoded
  • Pan/tilt commands share the camera's one VLVL session with the stream
"""
from __future__ import annotations

import asyncio
import logging
import random
import re
import socket
import struct
import time
from typing import Any, Callable

from .vlvl import (
    CODEC_EXTRADATA,
    PPS_B64,
    PROFILE_LEVEL_ID,
    SPS_B64,
    VLVLFrameReceiver,
    get_camera_mac,
    is_keyframe,
    get_local_ip_for,
)

_LOGGER = logging.getLogger(__name__)

_RTP_MAX_PAYLOAD_BYTES = 1400  # stay safely below typical MTU
_RTSP_SERVER_BIND_IP = "127.0.0.1"  # loopback only — HA accesses via localhost
_MAX_CLIENTS_QUEUED = 2
_IDLE_STOP_S = 30.0  # keep streaming this long after the last viewer leaves
_VIDEO, _AUDIO = 0, 1  # RTSP track ids
_NUDGE_S = 0.5  # how long one pan/tilt press runs the motor
_COMMAND_LINGER_S = 5.0  # keep a command-only session for repeat presses

# Reconnect backoff for the VLVL session.  A camera that refuses sessions
# (asleep, or its P2P stack stuck and offering only its cloud relay) must
# not be hammered: every request can leave a lingering session on the
# camera and make things worse.  The delay doubles on each failed attempt
# up to the cap and resets whenever a session actually delivered video.
_MIN_RECONNECT_DELAY_S = 2.0
_MAX_RECONNECT_DELAY_S = 60.0

# ── RTP helpers ────────────────────────────────────────────────────────────

def _build_rtp_packet(
    payload: bytes,
    ssrc: int,
    seq: int,
    timestamp: int,
    marker: bool = False,
    payload_type: int = 96,  # dynamic: H264
) -> bytes:
    """Build a single RTP packet (RFC 3550 header + payload)."""
    flags = 0b10_0_0_0000  # version=2, no padding, no extension, CC=0
    marker_pt = (0x80 if marker else 0x00) | payload_type
    header = struct.pack(
        "!BBHII",
        flags,
        marker_pt,
        seq & 0xFFFF,
        timestamp & 0xFFFFFFFF,
        ssrc & 0xFFFFFFFF,
    )
    return header + payload


def _rtp_interleave(channel: int, rtp: bytes) -> bytes:
    """Wrap an RTP packet in RTSP TCP interleaving framing (RFC 2326 §10.12)."""
    return struct.pack("!BBH", 0x24, channel, len(rtp)) + rtp


def _nalu_packets(
    nalu: bytes, ssrc: int, seq: int, ts: int, channel: int = 0
) -> list[bytes]:
    """Convert one NALU into a list of RTP packets (single-NAL or FU-A).

    Returns a list of interleaved RTSP/RTP byte strings ready to write on
    the TCP socket.
    """
    result: list[bytes] = []

    # Strip any leading Annex B start code (3-byte or 4-byte)
    if nalu[:4] == b"\x00\x00\x00\x01":
        nalu = nalu[4:]
    elif nalu[:3] == b"\x00\x00\x01":
        nalu = nalu[3:]

    if not nalu:
        return result

    max_payload = _RTP_MAX_PAYLOAD_BYTES

    if len(nalu) <= max_payload:
        # Single NAL unit packet
        pkt = _build_rtp_packet(nalu, ssrc, seq, ts, marker=True)
        result.append(_rtp_interleave(channel, pkt))
    else:
        # FU-A fragmentation
        nal_header = nalu[0]
        nal_body = nalu[1:]
        chunks = [
            nal_body[i : i + max_payload - 2]
            for i in range(0, len(nal_body), max_payload - 2)
        ]
        for i, chunk in enumerate(chunks):
            start = 0x80 if i == 0 else 0x00
            end = 0x40 if i == len(chunks) - 1 else 0x00
            fu_indicator = (nal_header & 0xE0) | 28  # FU-A indicator
            fu_header = start | end | (nal_header & 0x1F)
            payload = bytes([fu_indicator, fu_header]) + chunk
            marker = i == len(chunks) - 1
            pkt = _build_rtp_packet(payload, ssrc, seq + i, ts, marker=marker)
            result.append(_rtp_interleave(channel, pkt))

    return result


def _split_nalus(annex_b: bytes) -> list[bytes]:
    """Split Annex B H264 stream into individual NALUs (without start codes).

    Uses O(n) boundary detection and byte-slice extraction rather than
    byte-by-byte concatenation, so large IDR frames don't cause quadratic
    allocation overhead.
    """
    # Collect (position, start_code_length) for every start code
    positions: list[tuple[int, int]] = []
    i = 0
    n = len(annex_b)
    while i < n - 2:
        if annex_b[i : i + 4] == b"\x00\x00\x00\x01":
            positions.append((i, 4))
            i += 4
        elif annex_b[i : i + 3] == b"\x00\x00\x01":
            positions.append((i, 3))
            i += 3
        else:
            i += 1
    nalus: list[bytes] = []
    for j, (pos, sc_len) in enumerate(positions):
        start = pos + sc_len
        end = positions[j + 1][0] if j + 1 < len(positions) else n
        nalu = annex_b[start:end]
        if nalu:
            nalus.append(nalu)
    return nalus


# ── RTSP session handler ────────────────────────────────────────────────────

class _RTSPClientHandler:
    """Handles a single RTSP TCP connection end-to-end."""

    def __init__(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        camera_ip: str,
        mac: str,
        local_ip: str,
        server_port: int = 0,
        subscribe: Callable[[asyncio.Queue], None] | None = None,
        unsubscribe: Callable[[asyncio.Queue], None] | None = None,
    ) -> None:
        self._reader = reader
        self._writer = writer
        self._camera_ip = camera_ip
        self._mac = mac
        self._local_ip = local_ip
        self._server_port = server_port
        self._subscribe = subscribe or (lambda q: None)
        self._unsubscribe = unsubscribe or (lambda q: None)
        self._session_id = f"{random.randint(0, 0xFFFFFFFF):08X}"
        self._ssrc = random.randint(0, 0xFFFFFFFF)
        self._rtp_seq: int = random.randint(0, 0xFFFF)
        self._rtp_ts: int = random.randint(0, 0xFFFFFFFF)
        self._audio_seq: int = random.randint(0, 0xFFFF)
        self._channels: dict[int, int] = {}  # track -> interleaved RTP channel

    # -- RTSP request dispatcher ----------------------------------------

    async def run(self, http_session: Any) -> None:  # noqa: ANN001
        """Read and respond to RTSP requests until the connection closes."""
        try:
            while True:
                line = await asyncio.wait_for(
                    self._reader.readline(), timeout=30.0
                )
                if not line:
                    break
                line = line.decode(errors="replace").strip()
                if not line:
                    continue

                parts = line.split()
                if len(parts) < 2:
                    continue
                method = parts[0]
                # Read headers until blank line
                headers: dict[str, str] = {}
                while True:
                    hline = await asyncio.wait_for(
                        self._reader.readline(), timeout=5.0
                    )
                    hline = hline.decode(errors="replace").strip()
                    if not hline:
                        break
                    if ": " in hline:
                        k, _, v = hline.partition(": ")
                        headers[k.upper()] = v.strip()

                cseq = headers.get("CSEQ", "0")
                _LOGGER.debug("RTSP %s CSeq=%s", method, cseq)

                if method == "OPTIONS":
                    await self._send_response(
                        cseq,
                        "200 OK",
                        {"Public": "OPTIONS, DESCRIBE, SETUP, PLAY, TEARDOWN"},
                    )
                elif method == "DESCRIBE":
                    await self._handle_describe(cseq)
                elif method == "SETUP":
                    await self._handle_setup(cseq, parts[1], headers)
                elif method == "PLAY":
                    await self._handle_play(cseq, http_session)
                elif method == "TEARDOWN":
                    await self._send_response(cseq, "200 OK")
                    break
                else:
                    await self._send_response(cseq, "501 Not Implemented")

        except (asyncio.TimeoutError, ConnectionResetError, BrokenPipeError):
            pass
        finally:
            self._writer.close()

    async def _handle_describe(self, cseq: str) -> None:
        base = f"rtsp://{_RTSP_SERVER_BIND_IP}:{self._server_port}/"
        sdp = (
            "v=0\r\n"
            f"o=- 0 0 IN IP4 {_RTSP_SERVER_BIND_IP}\r\n"
            "s=KodaxHA Camera\r\n"
            f"c=IN IP4 {_RTSP_SERVER_BIND_IP}\r\n"
            "t=0 0\r\n"
            "m=video 0 RTP/AVP 96\r\n"
            "a=control:trackID=0\r\n"
            "a=rtpmap:96 H264/90000\r\n"
            f"a=fmtp:96 packetization-mode=1;profile-level-id={PROFILE_LEVEL_ID};"
            f"sprop-parameter-sets={SPS_B64},{PPS_B64}\r\n"
            "m=audio 0 RTP/AVP 9\r\n"
            "a=control:trackID=1\r\n"
            "a=rtpmap:9 G722/8000\r\n"  # 8000 is G.722's RTP quirk; it is 16 kHz
        )
        body = sdp.encode()
        await self._send_response(
            cseq,
            "200 OK",
            {
                "Content-Type": "application/sdp",
                "Content-Base": base,
            },
            body,
        )

    async def _handle_setup(self, cseq: str, url: str, headers: dict[str, str]) -> None:
        track = _AUDIO if url.rstrip("/").endswith("trackID=1") else _VIDEO
        transport = headers.get("TRANSPORT", "")
        if transport and "TCP" not in transport.upper():
            await self._send_response(cseq, "461 Unsupported Transport")
            return
        match = re.search(r"interleaved=(\d+)", transport)
        channel = int(match.group(1)) if match else 2 * track
        if not 0 <= channel <= 254:
            await self._send_response(cseq, "461 Unsupported Transport")
            return
        self._channels[track] = channel
        await self._send_response(
            cseq,
            "200 OK",
            {
                "Transport": f"RTP/AVP/TCP;unicast;interleaved={channel}-{channel + 1}",
                "Session": self._session_id,
            },
        )

    async def _handle_play(self, cseq: str, http_session: Any) -> None:  # noqa: ANN001
        await self._send_response(
            cseq,
            "200 OK",
            {
                "Session": self._session_id,
                "Range": "npt=0.000-",
                "RTP-Info": f"url=rtsp://{_RTSP_SERVER_BIND_IP}:{self._server_port}/trackID=0;"
                            f"seq={self._rtp_seq};rtptime={self._rtp_ts}",
            },
        )
        # Subscribe to the server's continuous broadcaster.
        # Items are (track, data, camera capture ms); None means the stream ended.
        queue: asyncio.Queue[tuple[int, bytes, int] | None] = asyncio.Queue(maxsize=90)
        self._subscribe(queue)  # starts the camera stream if it isn't running
        start_ts = self._rtp_ts
        audio_start = audio_ts = 0  # G.722 RTP clock: 8 ticks per ms
        base_ms: int | None = None
        last_ms = 0
        try:
            while True:
                try:
                    item = await asyncio.wait_for(queue.get(), timeout=30.0)
                except asyncio.TimeoutError:
                    break
                if item is None:
                    break
                track, data, capture_ms = item
                if base_ms is None:
                    # P-frames are useless until the first keyframe
                    if track != _VIDEO or not is_keyframe(data):
                        continue
                    start_ts, base_ms, last_ms = self._rtp_ts, capture_ms, capture_ms
                elif not -5000 < capture_ms - last_ms < 5000:
                    # the camera clock jumped (new session)
                    start_ts, base_ms = (self._rtp_ts + 6000) & 0xFFFFFFFF, capture_ms
                    audio_start = audio_ts + 533  # the same 67 ms gap
                last_ms = capture_ms
                elapsed_ms = capture_ms - base_ms
                # Stamp with the camera's capture time, not arrival time: the
                # camera's Wi-Fi delivers frames in bursts, and capture times
                # let the player show them evenly.
                if track == _VIDEO:
                    self._rtp_ts = (start_ts + elapsed_ms * 90) & 0xFFFFFFFF
                    for nalu in _split_nalus(data):
                        pkts = _nalu_packets(
                            nalu, self._ssrc, self._rtp_seq, self._rtp_ts,
                            self._channels.get(_VIDEO, 0),
                        )
                        self._rtp_seq = (self._rtp_seq + len(pkts)) & 0xFFFF
                        for pkt in pkts:
                            self._writer.write(pkt)
                elif _AUDIO in self._channels:
                    audio_ts = audio_start + elapsed_ms * 8
                    rtp = _build_rtp_packet(
                        data, self._ssrc ^ 1, self._audio_seq, audio_ts, payload_type=9
                    )
                    self._audio_seq = (self._audio_seq + 1) & 0xFFFF
                    self._writer.write(_rtp_interleave(self._channels[_AUDIO], rtp))
                await self._writer.drain()
        except (ConnectionResetError, BrokenPipeError, asyncio.CancelledError):
            pass
        finally:
            self._unsubscribe(queue)

    # -- RTSP response builder ------------------------------------------

    async def _send_response(
        self,
        cseq: str,
        status: str,
        extra_headers: dict[str, str] | None = None,
        body: bytes | None = None,
    ) -> None:
        lines = [
            f"RTSP/1.0 {status}",
            f"CSeq: {cseq}",
            "Server: KodaxHA/1.0",
        ]
        if extra_headers:
            for k, v in extra_headers.items():
                lines.append(f"{k}: {v}")
        # Add Content-Length only if not already supplied in extra_headers
        if body and (
            not extra_headers or "Content-Length" not in {k.title() for k in extra_headers}
        ):
            lines.append(f"Content-Length: {len(body)}")
        lines.append("")  # blank line
        lines.append("")
        response = "\r\n".join(lines).encode()
        self._writer.write(response)
        if body:
            self._writer.write(body)
        await self._writer.drain()


# ── Public server class ────────────────────────────────────────────────────

class KodaxRTSPServer:
    """Async RTSP server bound to loopback; bridges VLVL → RTSP for one camera.

    Lifecycle:
        server = KodaxRTSPServer(camera_ip="192.168.1.100")
        await server.start(http_session)         # binds port, starts serving
        rtsp_url = server.rtsp_url               # e.g. "rtsp://127.0.0.1:PORT/"
        await server.stop()                      # shuts down cleanly
    """

    def __init__(self, camera_ip: str, local_ip: str | None = None) -> None:
        self._camera_ip = camera_ip
        self._mac: str | None = None
        self._local_ip: str = local_ip or get_local_ip_for(camera_ip)
        self._server: asyncio.AbstractServer | None = None
        self._port: int = 0
        self._http_session: Any = None
        # Fan-out broadcaster: one VLVL session feeds all connected RTSP
        # clients.  Each client owns one asyncio.Queue in _client_queues; the
        # _stream_loop task (running only while there are clients) broadcasts
        # every received frame to all of them.
        self._client_queues: list[asyncio.Queue] = []
        self._resync: set[asyncio.Queue] = set()  # slow clients waiting for a keyframe
        self._stream_task: asyncio.Task | None = None
        self._idle_timer: asyncio.TimerHandle | None = None
        # Most recent keyframe while streaming, for thumbnails without opening
        # a competing VLVL session.
        self._last_frame: bytes | None = None
        self._last_frame_at = 0.0
        # The camera allows one session: commands use the stream's, or a
        # short-lived one of their own while nobody is watching.
        self._rx: VLVLFrameReceiver | None = None
        self._command_rx: VLVLFrameReceiver | None = None
        self._command_timer: asyncio.TimerHandle | None = None
        self._command_lock = asyncio.Lock()
        # Current reconnect backoff delay (seconds); persists across _stream_loop
        # restarts so a stuck camera is not re-probed every time the HA stream
        # worker reconnects.
        self._reconnect_delay = _MIN_RECONNECT_DELAY_S

    @property
    def rtsp_url(self) -> str | None:
        """Return the RTSP URL clients should use, or None if not started."""
        if self._port:
            return f"rtsp://{_RTSP_SERVER_BIND_IP}:{self._port}/"
        return None

    @property
    def is_streaming(self) -> bool:
        """True while the camera stream is running (someone is watching)."""
        return self._stream_task is not None and not self._stream_task.done()

    def get_last_frame(self) -> bytes | None:
        """Return the latest keyframe while streaming, or None.

        Used by async_camera_image to produce JPEG thumbnails without opening
        a competing VLVL session.  Frames older than a few seconds (stream
        stalled or stopped) are not returned.
        """
        if self.is_streaming and time.monotonic() - self._last_frame_at < 5:
            return self._last_frame
        return None

    # -- on-demand streaming -------------------------------------------

    def _add_client(self, queue: asyncio.Queue) -> None:
        self._client_queues.append(queue)
        if self._idle_timer is not None:
            self._idle_timer.cancel()
            self._idle_timer = None
        if not self.is_streaming:
            _LOGGER.debug("KodaxRTSPServer: viewer connected, starting camera stream")
            self._stream_task = asyncio.ensure_future(self._stream_loop())

    def _remove_client(self, queue: asyncio.Queue) -> None:
        if queue in self._client_queues:
            self._client_queues.remove(queue)
        self._resync.discard(queue)
        if not self._client_queues and self._idle_timer is None and self.is_streaming:
            # Linger briefly: HA's stream worker often reconnects straight away.
            self._idle_timer = asyncio.get_running_loop().call_later(
                _IDLE_STOP_S, self._stop_if_idle
            )

    def _stop_if_idle(self) -> None:
        self._idle_timer = None
        if not self._client_queues and self._stream_task is not None:
            _LOGGER.debug("KodaxRTSPServer: no viewers, stopping camera stream")
            self._stream_task.cancel()
            self._stream_task = None

    # -- commands (pan/tilt only work inside a VLVL session) -----------

    async def nudge(self, direction: str) -> None:
        """Run the motor briefly in one direction, then stop it.

        shortcut: fixed short moves instead of software end-stops; add marked
        limits if repeated presses into the ends become a problem.
        """
        async with self._command_lock:
            try:
                await self._send(f"motor_{direction}", f"&time={_now_ms()}", 0.3)
                await asyncio.sleep(_NUDGE_S)
            finally:
                # longer timeout: the stop is re-sent until the camera replies
                await self._send("motor_stop", f"&time={_now_ms()}", 1.0)

    async def calibrate(self) -> str:
        """Start pan/tilt calibration; return the camera's value ("0" is success)."""
        async with self._command_lock:
            reply = await self._send("motor_calibration", "&mode=1", 2.0)
        if reply is None:
            raise ConnectionError("the camera did not reply")
        return reply.split(":", 1)[-1].strip()

    async def _send(self, req: str, params: str, timeout: float) -> str | None:
        """Send over whichever session is open. Call with _command_lock held."""
        rx = self._rx or self._command_rx
        if rx is None:
            if self.is_streaming:
                raise ConnectionError("live view is still starting, try again")
            rx = VLVLFrameReceiver(self._camera_ip, self._local_ip, self._mac)  # type: ignore[arg-type]
            if not await rx.open(self._http_session):
                raise ConnectionError("the camera is busy, try again in 30 seconds")
            self._command_rx = rx
        if rx is self._command_rx:
            if self._command_timer is not None:
                self._command_timer.cancel()
            self._command_timer = asyncio.get_running_loop().call_later(
                _COMMAND_LINGER_S, self._close_command_session
            )
        return await rx.send_command(req, params, timeout=timeout)

    def _close_command_session(self) -> None:
        if self._command_timer is not None:
            self._command_timer.cancel()
            self._command_timer = None
        if self._command_rx is not None:
            self._command_rx.close()
            self._command_rx = None

    async def start(self, http_session: Any) -> bool:  # noqa: ANN001
        """Bind the RTSP port and start accepting clients.

        Returns True if the server started successfully.
        """
        self._http_session = http_session

        # Resolve MAC address
        self._mac = await get_camera_mac(self._camera_ip, http_session)
        if not self._mac:
            _LOGGER.error(
                "KodaxRTSPServer: could not resolve MAC address for %s",
                self._camera_ip,
            )
            return False

        try:
            self._server = await asyncio.start_server(
                self._handle_client,
                _RTSP_SERVER_BIND_IP,
                0,  # OS picks a free port
                limit=64 * 1024,
                backlog=_MAX_CLIENTS_QUEUED,
            )
        except OSError as err:
            _LOGGER.error("KodaxRTSPServer: failed to bind: %s", err)
            return False

        # Retrieve the assigned port
        sockets = self._server.sockets
        if sockets:
            self._port = sockets[0].getsockname()[1]

        _LOGGER.info(
            "KodaxRTSPServer started on %s:%d for camera %s (MAC %s)",
            _RTSP_SERVER_BIND_IP,
            self._port,
            self._camera_ip,
            self._mac,
        )
        # The camera stream itself starts when the first client sends PLAY.
        return True

    async def stop(self) -> None:
        """Cancel the broadcaster task, drain client queues, and close."""
        self._reconnect_delay = _MIN_RECONNECT_DELAY_S
        if self._idle_timer is not None:
            self._idle_timer.cancel()
            self._idle_timer = None
        if self._stream_task is not None:
            self._stream_task.cancel()
            try:
                await self._stream_task
            except asyncio.CancelledError:
                pass
            self._stream_task = None
        self._close_command_session()
        # Signal any waiting RTSP clients that the stream has ended.
        for q in list(self._client_queues):
            try:
                q.put_nowait(None)
            except asyncio.QueueFull:
                pass
        self._client_queues.clear()
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
            self._server = None
            self._port = 0
            _LOGGER.debug("KodaxRTSPServer stopped for %s", self._camera_ip)

    async def _handle_client(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        """Dispatch each incoming RTSP connection to a handler coroutine."""
        peer = writer.get_extra_info("peername")
        _LOGGER.debug("RTSP client connected from %s", peer)
        handler = _RTSPClientHandler(
            reader,
            writer,
            self._camera_ip,
            self._mac,  # type: ignore[arg-type]
            self._local_ip,
            self._port,
            subscribe=self._add_client,
            unsubscribe=self._remove_client,
        )
        await handler.run(self._http_session)
        _LOGGER.debug("RTSP client disconnected from %s", peer)

    async def _stream_loop(self) -> None:
        """Receive VLVL frames and broadcast them to all subscribers.

        Opens a single VLVL session and fans every frame out to all
        per-client asyncio.Queue instances in self._client_queues.  When the
        session ends (timeout or error) it waits then reopens.  Runs
        while there are viewers; cancelled by _stop_if_idle() or stop().

        Failed attempts back off exponentially (self._reconnect_delay):
        a camera that refuses sessions must not be probed every couple of
        seconds — each request can leave a lingering session on the camera
        and worsen the situation.  The delay resets as soon as a session
        actually delivers video.
        """
        while True:
            async with self._command_lock:  # let a running move finish first
                self._close_command_session()
            rx = VLVLFrameReceiver(
                self._camera_ip,
                self._local_ip,
                self._mac,  # type: ignore[arg-type]
            )
            got_video = False
            try:
                if await rx.open(self._http_session):
                    async for frame, capture_ms in rx.frame_stream(
                        on_audio=self._broadcast_audio, with_timestamps=True
                    ):
                        got_video = True
                        self._rx = rx  # reading now, so commands can use it
                        self._broadcast_video(frame, capture_ms)
            except asyncio.CancelledError:
                return  # server shutting down
            except Exception as exc:  # noqa: BLE001
                _LOGGER.debug("VLVL broadcaster error: %s", exc)
            finally:
                self._rx = None
                rx.close()

            # A session that delivered video gets a brief cooldown; one that
            # never delivered anything backs off exponentially.
            if got_video:
                self._reconnect_delay = _MIN_RECONNECT_DELAY_S
            await asyncio.sleep(self._reconnect_delay)
            if not got_video:
                self._reconnect_delay = min(
                    self._reconnect_delay * 2, _MAX_RECONNECT_DELAY_S
                )

    def _broadcast_audio(self, data: bytes, capture_ms: int) -> None:
        for q in self._client_queues:
            if not q.full():  # audio can be dropped; video can't
                q.put_nowait((_AUDIO, data, capture_ms))

    def _broadcast_video(self, frame: bytes, capture_ms: int) -> None:
        key = is_keyframe(frame)
        if key:
            self._last_frame = frame  # thumbnails need a keyframe
            self._last_frame_at = time.monotonic()
        item = (_VIDEO, frame, capture_ms)
        for q in self._client_queues:
            if q in self._resync:
                if not key:
                    continue
                self._resync.discard(q)
            try:
                q.put_nowait(item)
            except asyncio.QueueFull:
                # A slow client can't skip a P-frame without smearing: drop its
                # backlog and restart it at the next keyframe instead.
                while not q.empty():
                    q.get_nowait()
                if key:
                    q.put_nowait(item)
                else:
                    self._resync.add(q)


def _now_ms() -> int:
    return int(time.time() * 1000)  # the camera expects a fresh timestamp
