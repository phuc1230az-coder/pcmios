"""Multi-touch slot manager (5 fingers) and backend interface."""

from __future__ import annotations

import abc
import asyncio
from dataclasses import dataclass
from enum import Enum
from typing import Any, Callable, Optional

from pcmios.models import TouchContact, clamp01, viewport_to_device_norm


class TouchBackendKind(str, Enum):
    AUTO = "auto"
    COREDEVICE_HID = "coredevice_hid"
    WDA_USB = "wda_usb"
    SIMULATOR = "simulator"


@dataclass
class TouchBackendStatus:
    backend: str = "simulator"
    connected: bool = False
    authenticated: bool = False
    message: str = "Che do mo phong (Visual Overlay)"
    error: str = ""


class TouchBackend(abc.ABC):
    """Abstract touch/keyboard/button injection backend."""

    kind: str = "base"
    requires_portrait_coords: bool = False

    def __init__(self) -> None:
        self.status = TouchBackendStatus(backend=self.kind)

    @abc.abstractmethod
    async def connect(
        self,
        udid: Optional[str] = None,
        *,
        rsd: Any = None,
        stream_active: bool = False,
    ) -> None:
        """Connect to device touch service."""

    @abc.abstractmethod
    async def disconnect(self) -> None:
        """Release touch service connection."""

    @abc.abstractmethod
    async def send_contacts(self, contacts: list[TouchContact]) -> None:
        """Send active + just-lifted TouchContact list (device portrait normalized 0..1)."""

    async def press_button(self, name: str) -> None:
        """Press a hardware button ('home', 'lock', 'volume-up', 'volume-down')."""

    async def send_text(self, text: str) -> None:
        """Type ASCII text on the device if supported."""


class TouchEngine:
    """Coalesces multi-touch fingers (0..4), tracks lifts, and maps rotation."""

    MAX_FINGERS = 5

    def __init__(self, on_visual_update: Optional[Callable[[list[TouchContact]], None]] = None) -> None:
        self._backend: Optional[TouchBackend] = None
        self._rotation_deg: int = 0
        self._slots: dict[str, int] = {}  # source_tag -> finger_id (0..4)
        self._active: dict[int, TouchContact] = {}  # currently touching (viewport norm)
        self._pending_lifts: dict[int, TouchContact] = {}  # lifted since last flush
        self._dirty = False
        self._on_visual_update = on_visual_update
        self._flush_lock = asyncio.Lock()

    def set_backend(self, backend: Optional[TouchBackend]) -> None:
        self._backend = backend

    def set_rotation(self, rotation_deg: int) -> None:
        self._rotation_deg = rotation_deg

    def _alloc_finger_id(self, tag: str) -> Optional[int]:
        if tag in self._slots:
            return self._slots[tag]
        used = set(self._slots.values()) | set(self._pending_lifts.keys())
        for fid in range(self.MAX_FINGERS):
            if fid not in used:
                self._slots[tag] = fid
                return fid
        return None

    def touch_down_or_move(self, tag: str, vx: float, vy: float) -> Optional[int]:
        """Set or move a finger identified by ``tag`` in viewport-normalized [0..1] coords."""
        fid = self._alloc_finger_id(tag)
        if fid is None:
            return None
        self._pending_lifts.pop(fid, None)
        contact = TouchContact(
            finger_id=fid,
            x=clamp01(vx),
            y=clamp01(vy),
            touching=True,
            source=tag,
        )
        prev = self._active.get(fid)
        if prev is None or abs(prev.x - contact.x) > 1e-4 or abs(prev.y - contact.y) > 1e-4:
            self._active[fid] = contact
            self._dirty = True
        return fid

    def touch_up(self, tag: str) -> None:
        """Lift the finger identified by ``tag``."""
        fid = self._slots.pop(tag, None)
        if fid is None:
            return
        prev = self._active.pop(fid, None)
        if prev is not None:
            self._pending_lifts[fid] = TouchContact(
                finger_id=fid,
                x=prev.x,
                y=prev.y,
                touching=False,
                source=tag,
            )
            self._dirty = True

    def release_all(self) -> None:
        """Lift every currently active finger."""
        for tag in list(self._slots.keys()):
            self.touch_up(tag)

    def current_viewport_contacts(self) -> list[TouchContact]:
        """Return currently held viewport contacts for HUD finger indicator rendering."""
        return list(self._active.values())

    def build_device_report_contacts(self) -> list[TouchContact]:
        """Consume pending lifts and combine with active touches in device portrait space."""
        out: list[TouchContact] = []
        for c in self._active.values():
            dx, dy = viewport_to_device_norm(c.x, c.y, self._rotation_deg)
            out.append(TouchContact(finger_id=c.finger_id, x=dx, y=dy, touching=True, source=c.source))
        for c in self._pending_lifts.values():
            dx, dy = viewport_to_device_norm(c.x, c.y, self._rotation_deg)
            out.append(TouchContact(finger_id=c.finger_id, x=dx, y=dy, touching=False, source=c.source))
        self._pending_lifts.clear()
        self._dirty = False
        out.sort(key=lambda item: item.finger_id)
        return out

    async def flush(self, force: bool = False) -> None:
        """Push pending touch state changes to the active backend."""
        if not self._dirty and not self._pending_lifts and not force:
            return
        if self._on_visual_update is not None:
            self._on_visual_update(self.current_viewport_contacts())
        payload = self.build_device_report_contacts()
        if not payload or self._backend is None:
            return
        async with self._flush_lock:
            await self._backend.send_contacts(payload)
