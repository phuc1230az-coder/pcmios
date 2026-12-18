"""Device discovery and video backend coordinator."""

from __future__ import annotations

import asyncio
import contextlib
import math
import time
from enum import Enum
from typing import Any, Optional

from PIL import Image, ImageDraw

from pcmios.models import DeviceSummary
from pcmios.video.airplay_receiver import AirPlayReceiverBackend
from pcmios.video.base import VideoBackend, VideoFrame, VideoStats
from pcmios.video.coredevice_stream import CoreDeviceStreamBackend
from pcmios.video.quicktime_usb import QuickTimeUSBBackend, find_apple_usb_devices
from pcmios.video.screencapture_usb import CoreDeviceScreenCaptureBackend


class VideoBackendKind(str, Enum):
    AUTO = "auto"
    QUICKTIME_USB = "quicktime_usb"
    AIRPLAY = "airplay"
    COREDEVICE_STREAM = "coredevice_stream"
    SCREENCAPTURE_USB = "screencapture_usb"
    DEMO = "demo"


class DemoPreviewBackend(VideoBackend):
    """Smooth 60 FPS interactive demo canvas for offline keymap / X-Y sensitivity tuning."""

    kind = "demo"

    def __init__(self, width: int = 1280, height: int = 720) -> None:
        super().__init__()
        self._w = width
        self._h = height
        self._task: Optional[asyncio.Task[None]] = None
        self._stop = asyncio.Event()

    async def start(self, udid: Optional[str] = None) -> None:
        await self.stop()
        self._stop.clear()
        self._stats = VideoStats(
            backend=self.kind,
            state="streaming",
            width=self._w,
            height=self._h,
            fps=60.0,
            message="Che do Demo (test map phim & nhay X/Y)",
        )
        self._task = asyncio.create_task(self._loop(), name="pcmios-demo-video")

    async def stop(self) -> None:
        self._stop.set()
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(BaseException):
                await self._task
            self._task = None
        self._stats.state = "disconnected"

    async def _loop(self) -> None:
        t_start = time.perf_counter()
        while not self._stop.is_set():
            now = time.perf_counter()
            elapsed = now - t_start
            img = Image.new("RGB", (self._w, self._h), (16, 20, 30))
            draw = ImageDraw.Draw(img)

            # Subtle grid background simulating a 3D shooter horizon
            horizon_y = int(self._h * 0.44)
            draw.rectangle([0, 0, self._w, horizon_y], fill=(22, 32, 52))
            draw.rectangle([0, horizon_y, self._w, self._h], fill=(28, 30, 38))
            for gx in range(0, self._w, 80):
                draw.line([(gx, horizon_y), (gx, self._h)], fill=(40, 46, 60), width=1)
            for gy in range(horizon_y, self._h, 48):
                draw.line([(0, gy), (self._w, gy)], fill=(40, 46, 60), width=1)

            # Animated target so user can visually verify Aim/Fire smoothness
            tx = int(self._w * 0.5 + math.sin(elapsed * 1.4) * (self._w * 0.18))
            ty = int(self._h * 0.40 + math.cos(elapsed * 2.1) * 24)
            draw.ellipse([tx - 26, ty - 26, tx + 26, ty + 26], outline=(255, 85, 95), width=3)
            draw.ellipse([tx - 8, ty - 8, tx + 8, ty + 8], fill=(255, 85, 95))

            draw.text(
                (24, 20),
                "PCMIOS PREVIEW CANVAS  |  Cam cap USB hoac dung Demo de chinh phim & X/Y",
                fill=(185, 205, 235),
            )
            self._latest_frame = VideoFrame(
                image=img,
                width=self._w,
                height=self._h,
                timestamp=now,
                source=self.kind,
            )
            self._stats.frames_total += 1
            self._stats.fps = 60.0
            await asyncio.sleep(1.0 / 60.0)


async def discover_devices() -> list[DeviceSummary]:
    """Enumerate iOS devices via usbmuxd AND raw libusb QuickTime USB."""
    import logging
    _log = logging.getLogger(__name__)
    devices: list[DeviceSummary] = []
    seen_udids: set[str] = set()

    try:
        from pymobiledevice3 import usbmux
        from pymobiledevice3.lockdown import create_using_usbmux

        mux_list = await usbmux.list_devices()
        _log.info("usbmux.list_devices -> %d items", len(mux_list))
        for item in mux_list:
            udid = item.serial
            if udid in seen_udids:
                continue
            seen_udids.add(udid)
            name = "iPhone"
            ptype = "iPhone"
            ios_ver = "?"
            try:
                ld = await asyncio.wait_for(create_using_usbmux(serial=udid, autopair=False), timeout=2.5)
                name = ld.display_name or "iPhone"
                ptype = ld.product_type or "iPhone"
                ios_ver = ld.product_version or "?"
                await ld.close()
            except Exception as exc:
                _log.warning("lockdown query failed for %s: %s", udid, exc)
            devices.append(
                DeviceSummary(
                    udid=udid,
                    name=name,
                    product_type=ptype,
                    ios_version=ios_ver,
                    connection_type="USB" if item.is_usb else "Network",
                )
            )
    except Exception as exc:
        _log.warning("usbmux discovery failed: %s", exc)

    for usb_item in find_apple_usb_devices():
        serial = (usb_item.get("serial") or "").replace("\x00", "").strip()
        if serial and any(s.replace("-", "") == serial.replace("-", "") for s in seen_udids):
            continue
        devices.append(
            DeviceSummary(
                udid=serial or f"usb-pid-{usb_item['pid']:04x}",
                name=usb_item.get("product") or "iPhone (QuickTime USB)",
                product_type="iPhone",
                ios_version="?",
                connection_type="QuickTimeUSB",
            )
        )
    return devices


class VideoManager:
    """Lifecycle manager choosing and switching between video backends."""

    def __init__(self) -> None:
        self._backend: Optional[VideoBackend] = None
        self._airplay_standby: Optional[AirPlayReceiverBackend] = None
        self._kind: VideoBackendKind = VideoBackendKind.AUTO

    @property
    def backend(self) -> Optional[VideoBackend]:
        if self._airplay_is_live() and self._airplay_standby is not None:
            return self._airplay_standby
        return self._backend

    @property
    def active_rsd(self) -> Any:
        if self._backend is not None and hasattr(self._backend, "rsd"):
            return getattr(self._backend, "rsd")
        return None

    def _airplay_is_live(self) -> bool:
        if self._airplay_standby is None:
            return False
        if self._airplay_standby.stats.state in ("error", "disconnected"):
            return False
        fr = self._airplay_standby.latest_frame()
        if fr is None:
            return False
        if self._airplay_standby.client_active:
            return True
        return (time.perf_counter() - fr.timestamp) < 15.0

    @property
    def stats(self) -> VideoStats:
        if self._airplay_is_live() and self._airplay_standby is not None:
            if isinstance(self._backend, CoreDeviceScreenCaptureBackend):
                self._backend.paused = True
            return self._airplay_standby.stats
        if isinstance(self._backend, CoreDeviceScreenCaptureBackend):
            self._backend.paused = False
        if self._backend is None:
            return VideoStats()
        return self._backend.stats

    def latest_frame(self) -> Optional[VideoFrame]:
        if self._airplay_is_live() and self._airplay_standby is not None:
            return self._airplay_standby.latest_frame()
        if self._backend is None:
            return None
        return self._backend.latest_frame()

    async def start(
        self,
        kind: VideoBackendKind,
        udid: Optional[str] = None,
        ios_version: str = "",
    ) -> VideoBackend:
        await self.stop()
        chosen = kind
        if kind == VideoBackendKind.AUTO:
            chosen = self._pick_auto_backend(udid=udid, ios_version=ios_version)

        self._kind = chosen
        if chosen == VideoBackendKind.QUICKTIME_USB:
            self._backend = QuickTimeUSBBackend()
        elif chosen == VideoBackendKind.AIRPLAY:
            self._backend = AirPlayReceiverBackend()
        elif chosen == VideoBackendKind.COREDEVICE_STREAM:
            self._backend = CoreDeviceStreamBackend()
        elif chosen == VideoBackendKind.SCREENCAPTURE_USB:
            self._backend = CoreDeviceScreenCaptureBackend()
        else:
            self._backend = DemoPreviewBackend()

        await self._backend.start(udid=udid)

        # In Auto mode on iOS < 27 (DVT fallback), also run AirPlay 60FPS listener in background
        # so the moment user taps Screen Mirroring -> PCMIOS on iPhone, it switches to 60 FPS seamlessly.
        if kind == VideoBackendKind.AUTO and chosen == VideoBackendKind.SCREENCAPTURE_USB:
            standby = AirPlayReceiverBackend()
            with contextlib.suppress(Exception):
                await standby.start()
                self._airplay_standby = standby

        return self._backend

    async def stop(self) -> None:
        if self._airplay_standby is not None:
            with contextlib.suppress(Exception):
                await self._airplay_standby.stop()
            self._airplay_standby = None
        if self._backend is not None:
            await self._backend.stop()
            self._backend = None

    @staticmethod
    def _pick_auto_backend(udid: Optional[str], ios_version: str) -> VideoBackendKind:
        if not udid:
            qt_devs = find_apple_usb_devices()
            if qt_devs and any(d.get("has_qt_config") for d in qt_devs):
                return VideoBackendKind.QUICKTIME_USB
            return VideoBackendKind.DEMO

        # iOS 27+ supports native CoreDevice 60 FPS RTP/HEVC over USB
        if ios_version:
            with contextlib.suppress(Exception):
                major = int(ios_version.split(".")[0])
                if major >= 27:
                    return VideoBackendKind.COREDEVICE_STREAM

        # On iOS 17-26.x, CoreDevice ScreenCapture works reliably out of the box.
        # QuickTime USB (60 FPS) remains selectable manually from the Video dropdown.
        if udid.startswith("usb-pid-"):
            return VideoBackendKind.QUICKTIME_USB

        return VideoBackendKind.SCREENCAPTURE_USB
