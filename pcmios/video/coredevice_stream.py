"""CoreDevice RTP/HEVC video stream backend (iOS 27+) over USB UserspaceRsdTunnel."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from typing import Any, Optional

from PIL import Image

from pcmios.video.base import VideoBackend, VideoFrame, VideoStats

logger = logging.getLogger(__name__)

_HEVC_NAL_IDR_W_RADL = 19
_HEVC_NAL_IDR_N_LP = 20
_HEVC_NAL_CRA = 21
_HEVC_NAL_VPS = 32
_HEVC_NAL_SPS = 33
_HEVC_NAL_PPS = 34


class CoreDeviceStreamBackend(VideoBackend):
    """60 FPS HEVC stream via Apple CoreDevice DisplayService (requires iOS 27.0+)."""

    kind = "coredevice_stream"

    def __init__(self) -> None:
        super().__init__()
        self._task: Optional[asyncio.Task[None]] = None
        self._stop_event = asyncio.Event()
        self.rsd: Any = None
        self.stream_ready = False
        self._fps_times: list[float] = []

    async def start(self, udid: Optional[str] = None) -> None:
        await self.stop()
        self._stop_event.clear()
        self.stream_ready = False
        self._stats = VideoStats(
            backend=self.kind,
            state="connecting",
            message="Dang mo CoreDevice DisplayService stream (iOS 27+)...",
        )
        self._task = asyncio.create_task(self._run(udid), name="pcmios-cd-stream")
        self._task.add_done_callback(self._on_task_done)

    def _on_task_done(self, task: asyncio.Task[None]) -> None:
        if task.cancelled():
            return
        exc = task.exception()
        if exc is not None:
            logger.error("CoreDeviceStreamBackend task crashed", exc_info=exc)
            self._stats.state = "error"
            self._stats.error = f"{type(exc).__name__}: {exc}"
            self._stats.message = "Loi CoreDevice Stream"

    async def stop(self) -> None:
        self._stop_event.set()
        self.stream_ready = False
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(BaseException):
                await self._task
            self._task = None
        self.rsd = None
        self._stats.state = "disconnected"

    async def _run(self, udid: Optional[str]) -> None:
        transcoder: Any = None
        transport = None
        display_svc: Any = None
        try:
            from pymobiledevice3.remote import userspace_tunnel
            from pymobiledevice3.remote.core_device.device_info import DeviceInfoService, select_display
            from pymobiledevice3.remote.core_device.display_service import DisplayService
            from pymobiledevice3.remote.core_device.hevc_av import HevcToBgraTranscoder
            from pymobiledevice3.remote.core_device.screen_stream import depacketize_hevc, open_media_receiver
            rsd = await userspace_tunnel.establish_userspace_rsd(serial=udid)
            self.rsd = rsd
            async with DeviceInfoService(rsd) as info:
                disp = select_display(await info.get_display_info())
                display_id = int(disp.get("displayId", 1))

            display_svc = DisplayService(rsd)
            await display_svc.__aenter__()
            transport, receiver_ip = open_media_receiver(display_svc, (4 * 1024 * 1024, 1 * 1024 * 1024))
            await display_svc.start_video_stream(
                receiver_ip=receiver_ip,
                receiver_port=transport.port,
                sender_ip=rsd.service.address[0],
                display_id=display_id,
            )
            self.stream_ready = True
            self._stats.message = "Dang cho goi HEVC RTP..."

            vps: Optional[bytes] = None
            sps: Optional[bytes] = None
            pps: Optional[bytes] = None
            fu_buf = bytearray()
            au_nals: list[bytes] = []
            last_ts: Optional[int] = None

            def on_bgra(bgra: bytes) -> None:
                if transcoder is None:
                    return
                now = time.perf_counter()
                img = Image.frombytes("RGBA", (transcoder.width, transcoder.height), bgra, "raw", "BGRA")
                self._fps_times.append(now)
                self._fps_times = [t for t in self._fps_times if now - t <= 1.0]
                self._latest_frame = VideoFrame(
                    image=img,
                    width=img.width,
                    height=img.height,
                    timestamp=now,
                    source=self.kind,
                )
                self._stats.state = "streaming"
                self._stats.width = img.width
                self._stats.height = img.height
                self._stats.fps = float(len(self._fps_times))
                self._stats.frames_total += 1
                self._stats.message = f"CoreDevice HEVC {img.width}x{img.height}"
                self._stats.error = ""

            while not self._stop_event.is_set():
                pkt = await asyncio.wait_for(transport.recv(65535), timeout=1.0)
                if len(pkt) < 12:
                    continue
                rtp_ts = int.from_bytes(pkt[4:8], "big")
                csrc_cnt = pkt[0] & 0x0F
                hdr_len = 12 + csrc_cnt * 4
                if pkt[0] & 0x10 and len(pkt) >= hdr_len + 4:
                    ext_words = int.from_bytes(pkt[hdr_len + 2 : hdr_len + 4], "big")
                    hdr_len += 4 + ext_words * 4
                payload = pkt[hdr_len:]
                if not payload:
                    continue

                if last_ts is not None and rtp_ts != last_ts and au_nals:
                    if transcoder is not None:
                        annexb = b"".join(b"\x00\x00\x00\x01" + n for n in au_nals)
                        transcoder.feed(annexb)
                    au_nals.clear()
                last_ts = rtp_ts

                nals: list[bytes] = []
                depacketize_hevc(payload, fu_buf, nals)
                for nal in nals:
                    nt = (nal[0] >> 1) & 0x3F
                    if nt == _HEVC_NAL_VPS:
                        vps = nal
                    elif nt == _HEVC_NAL_SPS:
                        sps = nal
                    elif nt == _HEVC_NAL_PPS:
                        pps = nal
                    if transcoder is None and vps and sps and pps:
                        transcoder = HevcToBgraTranscoder(vps, sps, pps, on_frame=on_bgra)
                    au_nals.append(nal)

        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("CoreDeviceStreamBackend error: %s", exc)
            self._stats.state = "error"
            self._stats.error = str(exc)
            self._stats.message = "CoreDevice Stream can iOS 27+"
        finally:
            self.stream_ready = False
            if transcoder is not None:
                with contextlib.suppress(Exception):
                    transcoder.close()
            if display_svc is not None:
                with contextlib.suppress(Exception):
                    await display_svc.stop_media_stream(stop_all=True)
                with contextlib.suppress(Exception):
                    await display_svc.__aexit__(None, None, None)
            if transport is not None:
                with contextlib.suppress(Exception):
                    transport.close()
