"""CoreDevice ScreenCaptureService fallback backend (works on iOS 17-26.1+ over USB/Wi-Fi).

Uses standard Apple USB driver (usbmuxd) via UserspaceRsdTunnel without needing
Zadig driver replacement. Captures consecutive PNG frames via pipelined requests.
"""

from __future__ import annotations

import asyncio
import contextlib
import io
import logging
import time
from typing import Any, Optional

from PIL import Image

from pcmios.video.base import VideoBackend, VideoFrame, VideoStats

logger = logging.getLogger(__name__)


class CoreDeviceScreenCaptureBackend(VideoBackend):
    """Pipelined CoreDevice screenshot stream (compatible with iOS 17-26.x)."""

    kind = "screencapture_usb"

    def __init__(self, concurrency: int = 2) -> None:
        super().__init__()
        self.concurrency = max(1, min(3, concurrency))
        self._task: Optional[asyncio.Task[None]] = None
        self._stop_event = asyncio.Event()
        self.rsd: Any = None
        self._fps_times: list[float] = []
        self.paused: bool = False

    async def start(self, udid: Optional[str] = None) -> None:
        await self.stop()
        self._stop_event.clear()
        self._stats = VideoStats(
            backend=self.kind,
            state="connecting",
            message="Dang mo UserspaceRsdTunnel + ScreenCaptureService...",
        )
        self._task = asyncio.create_task(self._run(udid), name="pcmios-cd-screencap")
        self._task.add_done_callback(self._on_task_done)

    def _on_task_done(self, task: asyncio.Task[None]) -> None:
        if task.cancelled():
            return
        exc = task.exception()
        if exc is not None:
            logger.error("CoreDeviceScreenCaptureBackend task crashed", exc_info=exc)
            self._stats.state = "error"
            self._stats.error = f"{type(exc).__name__}: {exc}"
            self._stats.message = "Loi CoreDevice ScreenCapture"

    async def stop(self) -> None:
        self._stop_event.set()
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(BaseException):
                await self._task
            self._task = None
        self.rsd = None
        self._stats.state = "disconnected"

    async def _run(self, udid: Optional[str]) -> None:
        try:
            logger.info("CoreDeviceScreenCaptureBackend importing userspace_tunnel...")
            from pymobiledevice3.remote import userspace_tunnel
            from pymobiledevice3.remote.core_device.screen_capture_service import ScreenCaptureService

            logger.info("CoreDeviceScreenCaptureBackend starting tunnel for udid=%s", udid)
            self._stats.message = "Dang tao tunnel CoreDevice (doi 2-5s)..."
            rsd = await asyncio.wait_for(userspace_tunnel.establish_userspace_rsd(serial=udid), timeout=15.0)
            self.rsd = rsd
            logger.info("UserspaceRsdTunnel established: ios=%s addr=%s", getattr(rsd, "product_version", "?"), rsd.service.address)

            # Prefer 2-channel parallel DVT Screenshot (~4 FPS) over ScreenCaptureService (~1-2 FPS)
            if await self._run_dvt_loop(rsd):
                return

            async with ScreenCaptureService(rsd) as sc:
                disp_uid = await asyncio.wait_for(sc.active_display_unique_id(), timeout=6.0)
                self._stats.message = "Dang lay anh man hinh iPhone..."
                first = True
                while not self._stop_event.is_set():
                    if self.paused:
                        await asyncio.sleep(0.2)
                        continue
                    t0 = time.perf_counter()
                    batch = 1 if first else self.concurrency
                    first = False
                    results = await asyncio.wait_for(
                        asyncio.gather(
                            *[sc.capture_screenshot(display_unique_id=disp_uid) for _ in range(batch)],
                            return_exceptions=True,
                        ),
                        timeout=12.0,
                    )
                    batch_dt = (time.perf_counter() - t0) * 1000.0
                    for res in results:
                        if isinstance(res, BaseException):
                            raise res
                        self._publish_png(res.get("image") or b"", batch_dt, len(results), "CoreDevice ScreenCapture")
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.exception("CoreDeviceScreenCaptureBackend error: %s", exc)
            self._stats.state = "error"
            self._stats.error = f"{type(exc).__name__}: {exc}"
            self._stats.message = "Loi CoreDevice ScreenCapture"

    def _publish_png(self, raw: bytes, batch_dt_ms: float, batch_count: int, label: str) -> None:
        if not raw:
            return
        img = Image.open(io.BytesIO(raw)).convert("RGB")
        now = time.perf_counter()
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
        self._stats.latency_ms = round(batch_dt_ms / max(1, batch_count), 1)
        self._stats.frames_total += 1
        self._stats.message = f"{label} {img.width}x{img.height} (Bat AirPlay 'PCMIOS' -> 60FPS)"
        self._stats.error = ""

    async def _run_dvt_loop(self, rsd: Any) -> bool:
        try:
            from pymobiledevice3.services.dvt.instruments.dvt_provider import DvtProvider
            from pymobiledevice3.services.dvt.instruments.screenshot import Screenshot

            async with DvtProvider(rsd) as d1, Screenshot(d1) as s1, DvtProvider(rsd) as d2, Screenshot(d2) as s2:
                self._stats.message = "Dang truyen man hinh qua DVT USB..."
                first = True
                while not self._stop_event.is_set():
                    if self.paused:
                        await asyncio.sleep(0.2)
                        continue
                    t0 = time.perf_counter()
                    if first:
                        first = False
                        raw_list = [await asyncio.wait_for(s1.get_screenshot(), timeout=10.0)]
                    else:
                        raw_list = list(
                            await asyncio.wait_for(
                                asyncio.gather(s1.get_screenshot(), s2.get_screenshot()),
                                timeout=10.0,
                            )
                        )
                    batch_dt = (time.perf_counter() - t0) * 1000.0
                    for raw in raw_list:
                        self._publish_png(raw, batch_dt, len(raw_list), "DVT USB")
            return True
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.info("DVT Screenshot unavailable (%s), falling back to ScreenCaptureService", exc)
            return False
