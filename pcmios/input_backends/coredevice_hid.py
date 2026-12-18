"""CoreDevice UniversalHIDService + IndigoHIDService multi-touch backend (iOS 27+ native)."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from typing import Any, Optional

from pcmios.input_backends.base import TouchBackend, TouchBackendStatus
from pcmios.models import TouchContact, device_to_hid_uint16

logger = logging.getLogger(__name__)


class CoreDeviceHIDBackend(TouchBackend):
    """Multi-touch (up to 5 fingers) & button injection via CoreDevice HID."""

    kind = "coredevice_hid"
    requires_portrait_coords = True

    def __init__(self) -> None:
        super().__init__()
        self._rsd: Any = None
        self._owns_rsd = False
        self._display_svc: Any = None
        self._drain_task: Optional[asyncio.Task[None]] = None
        self._transport: Any = None
        self._uhs: Any = None
        self._indigo: Any = None
        self._touch_sid: int = 257
        self._kb_sid: Optional[int] = None

    async def connect(
        self,
        udid: Optional[str] = None,
        *,
        rsd: Any = None,
        stream_active: bool = False,
    ) -> None:
        await self.disconnect()
        from packaging.version import Version
        from pymobiledevice3.remote import userspace_tunnel
        from pymobiledevice3.remote.core_device.display_service import DisplayService
        from pymobiledevice3.remote.core_device.hid_service import (
            IndigoHIDService,
            TOUCH_AUTH_SETTLE_SECONDS,
            UniversalHIDServiceService,
        )
        from pymobiledevice3.remote.core_device.screen_stream import open_media_receiver

        try:
            if rsd is not None:
                self._rsd = rsd
                self._owns_rsd = False
            else:
                self._rsd = await userspace_tunnel.establish_userspace_rsd(serial=udid)
                self._owns_rsd = True

            ios_ver = str(getattr(self._rsd, "product_version", "0"))
            auth_ok = stream_active
            auth_note = ""

            if not stream_active:
                try:
                    ver = Version(ios_ver)
                except Exception:
                    ver = Version("0")
                if ver >= Version("27.0"):
                    disp = DisplayService(self._rsd)
                    await disp.__aenter__()
                    self._display_svc = disp
                    transport, recv_ip = open_media_receiver(disp, (1024 * 1024,))
                    self._transport = transport

                    async def _drain() -> None:
                        try:
                            while True:
                                await transport.recv()
                        except (asyncio.CancelledError, OSError):
                            pass

                    await asyncio.wait_for(
                        disp.start_video_stream(
                            receiver_ip=recv_ip,
                            receiver_port=transport.port,
                            sender_ip=self._rsd.service.address[0],
                            display_id=1,
                        ),
                        timeout=10.0,
                    )
                    await asyncio.sleep(TOUCH_AUTH_SETTLE_SECONDS)
                    self._drain_task = asyncio.create_task(_drain(), name="pcmios-hid-drain")
                    auth_ok = True
                else:
                    auth_note = (
                        f" (iOS {ios_ver} < 27.0: Apple chan startmediastream code 9021; "
                        "cam ung da diem native can iOS 27+ hoac dung WDA USB)"
                    )

            self._uhs = UniversalHIDServiceService(self._rsd)
            await self._uhs.__aenter__()
            with contextlib.suppress(Exception):
                self._touch_sid = await self._uhs.active_touchscreen_service_id()

            self._indigo = IndigoHIDService(self._rsd)
            await self._indigo.__aenter__()

            self.status = TouchBackendStatus(
                backend=self.kind,
                connected=True,
                authenticated=auth_ok,
                message=(
                    f"CoreDevice HID san sang (sid={self._touch_sid})"
                    if auth_ok
                    else f"CoreDevice HID ket noi han che{auth_note}"
                ),
            )
        except Exception as exc:
            logger.warning("CoreDeviceHIDBackend connect failed: %s", exc)
            self.status = TouchBackendStatus(
                backend=self.kind,
                connected=False,
                authenticated=False,
                message="Loi ket noi CoreDevice HID",
                error=str(exc),
            )
            await self.disconnect()

    async def disconnect(self) -> None:
        if self._drain_task is not None:
            self._drain_task.cancel()
            with contextlib.suppress(BaseException):
                await self._drain_task
            self._drain_task = None
        if self._display_svc is not None:
            with contextlib.suppress(Exception):
                await self._display_svc.stop_media_stream(stop_all=True)
            with contextlib.suppress(BaseException):
                await self._display_svc.__aexit__(None, None, None)
            self._display_svc = None
        if self._transport is not None:
            with contextlib.suppress(Exception):
                self._transport.close()
            self._transport = None
        if self._uhs is not None:
            with contextlib.suppress(BaseException):
                await self._uhs.__aexit__(None, None, None)
            self._uhs = None
        if self._indigo is not None:
            with contextlib.suppress(BaseException):
                await self._indigo.__aexit__(None, None, None)
            self._indigo = None
        self._kb_sid = None
        self._rsd = None
        self._owns_rsd = False
        self.status.connected = False

    async def send_contacts(self, contacts: list[TouchContact]) -> None:
        if self._uhs is None or not contacts:
            return
        from pymobiledevice3.remote.core_device.hid_service import TouchscreenContact

        hid_contacts = []
        for c in contacts[:5]:
            hx, hy = device_to_hid_uint16(c.x, c.y)
            hid_contacts.append(TouchscreenContact(c.finger_id, hx, hy, c.touching))
        await self._uhs.send_multitouch(hid_contacts, service_id=self._touch_sid)

    async def press_button(self, name: str) -> None:
        if self._indigo is None:
            return
        from pymobiledevice3.remote.core_device.hid_service import HID_BUTTON_STATE_DOWN, HID_BUTTON_STATE_UP

        table = {
            "home": (0x0C, 0x40, 0.05),
            "lock": (0x0C, 0x30, 0.05),
            "volume-up": (0x0C, 0xE9, 0.05),
            "volume-down": (0x0C, 0xEA, 0.05),
            "mute": (0x0C, 0xE2, 0.05),
            "siri": (0x0C, 0xCF, 1.0),
        }
        entry = table.get(name)
        if not entry:
            return
        page, code, hold = entry
        await self._indigo.send_button(page, code, HID_BUTTON_STATE_DOWN)
        await asyncio.sleep(hold)
        await self._indigo.send_button(page, code, HID_BUTTON_STATE_UP)

    async def send_text(self, text: str) -> None:
        if self._uhs is None or not text:
            return
        from pymobiledevice3.remote.core_device.hid_service import ASCII_TO_HID, KEY_LEFT_SHIFT

        if self._kb_sid is None:
            self._kb_sid = await self._uhs.create_keyboard_service()
        for ch in text:
            mapping = ASCII_TO_HID.get(ch)
            if mapping is None:
                continue
            usage, needs_shift = mapping
            if needs_shift:
                await self._uhs.send_keyboard(self._kb_sid, (KEY_LEFT_SHIFT,))
                await asyncio.sleep(0.02)
            usages = (KEY_LEFT_SHIFT, usage) if needs_shift else (usage,)
            await self._uhs.send_keyboard(self._kb_sid, usages)
            await asyncio.sleep(0.03)
            await self._uhs.send_keyboard(self._kb_sid, ())
            await asyncio.sleep(0.015)
