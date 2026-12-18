"""Windows cursor capture/lock and X/Y sensitivity endless-360 aim controller."""

from __future__ import annotations

import ctypes
import math
import sys
import time
from ctypes import wintypes
from typing import Optional

from pcmios.models import KeymapControl, clamp01


class _RECT(ctypes.Structure):
    _fields_ = [
        ("left", wintypes.LONG),
        ("top", wintypes.LONG),
        ("right", wintypes.LONG),
        ("bottom", wintypes.LONG),
    ]


class _POINT(ctypes.Structure):
    _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]


class Win32MouseLock:
    """Locks and hides the Windows cursor around a target widget center, reading raw deltas."""

    def __init__(self) -> None:
        self._locked = False
        self._center_x = 0
        self._center_y = 0
        self._cursor_hidden = False
        self._is_win = sys.platform == "win32"
        self._user32 = ctypes.windll.user32 if self._is_win else None

    @property
    def locked(self) -> bool:
        return self._locked

    def lock(self, center_screen_x: int, center_screen_y: int) -> None:
        self._center_x = int(center_screen_x)
        self._center_y = int(center_screen_y)
        self._locked = True
        if not self._is_win or self._user32 is None:
            return
        rect = _RECT(
            self._center_x - 24,
            self._center_y - 24,
            self._center_x + 24,
            self._center_y + 24,
        )
        self._user32.ClipCursor(ctypes.byref(rect))
        self._user32.SetCursorPos(self._center_x, self._center_y)
        if not self._cursor_hidden:
            # ShowCursor maintains an internal display counter; decrement once cleanly.
            while self._user32.ShowCursor(False) >= 0:
                pass
            self._cursor_hidden = True

    def update_center(self, center_screen_x: int, center_screen_y: int) -> None:
        if not self._locked:
            return
        self._center_x = int(center_screen_x)
        self._center_y = int(center_screen_y)
        if self._is_win and self._user32 is not None:
            rect = _RECT(
                self._center_x - 24,
                self._center_y - 24,
                self._center_x + 24,
                self._center_y + 24,
            )
            self._user32.ClipCursor(ctypes.byref(rect))

    def poll_delta(self) -> tuple[int, int]:
        """Return (dx, dy) pixels moved since last poll and re-center cursor."""
        if not self._locked or not self._is_win or self._user32 is None:
            return (0, 0)
        pt = _POINT()
        if not self._user32.GetCursorPos(ctypes.byref(pt)):
            return (0, 0)
        dx = int(pt.x - self._center_x)
        dy = int(pt.y - self._center_y)
        if dx != 0 or dy != 0:
            self._user32.SetCursorPos(self._center_x, self._center_y)
        return (dx, dy)

    def unlock(self) -> None:
        self._locked = False
        if not self._is_win or self._user32 is None:
            return
        self._user32.ClipCursor(None)
        if self._cursor_hidden:
            while self._user32.ShowCursor(True) < 0:
                pass
            self._cursor_hidden = False


class AimController:
    """Converts PC mouse (dx, dy) into smooth, endless 360-degree touch swipes with X/Y sensitivity."""

    # Normalized viewport travel per mouse pixel at sens = 1.0
    BASE_SCALE = 0.00055

    def __init__(self, idle_lift_sec: float = 0.28) -> None:
        self.idle_lift_sec = idle_lift_sec
        self._active = False
        self._cur_x = 0.68
        self._cur_y = 0.48
        self._ema_dx = 0.0
        self._ema_dy = 0.0
        self._last_move_ts = 0.0
        self._recentering = False

    @property
    def active(self) -> bool:
        return self._active

    def reset(self, ctrl: Optional[KeymapControl] = None) -> None:
        self._active = False
        self._ema_dx = 0.0
        self._ema_dy = 0.0
        self._recentering = False
        if ctrl is not None:
            self._cur_x = ctrl.x
            self._cur_y = ctrl.y

    def feed_delta(
        self,
        dx_px: float,
        dy_px: float,
        ctrl: KeymapControl,
        now: Optional[float] = None,
    ) -> list[tuple[str, float, float]]:
        """Process mouse delta and return touch actions: [('down'|'move'|'up', x, y), ...]."""
        if now is None:
            now = time.perf_counter()
        if dx_px == 0 and dy_px == 0:
            return []

        events: list[tuple[str, float, float]] = []
        alpha = 1.0 - max(0.0, min(0.85, ctrl.smoothing))
        self._ema_dx = alpha * dx_px + (1.0 - alpha) * self._ema_dx
        self._ema_dy = alpha * dy_px + (1.0 - alpha) * self._ema_dy

        y_sign = -1.0 if ctrl.invert_y else 1.0
        step_x = self._ema_dx * ctrl.sens_x * self.BASE_SCALE
        step_y = self._ema_dy * ctrl.sens_y * self.BASE_SCALE * y_sign

        if not self._active:
            self._cur_x = ctrl.x
            self._cur_y = ctrl.y
            self._active = True
            events.append(("down", self._cur_x, self._cur_y))

        next_x = self._cur_x + step_x
        next_y = self._cur_y + step_y
        drift = math.hypot(next_x - ctrl.x, next_y - ctrl.y)

        # Seamless endless-360 recenter when virtual finger nears boundary or max drift
        if (
            drift > ctrl.recenter_radius
            or next_x < 0.03
            or next_x > 0.97
            or next_y < 0.03
            or next_y > 0.97
        ):
            events.append(("up", self._cur_x, self._cur_y))
            self._cur_x = clamp01(ctrl.x)
            self._cur_y = clamp01(ctrl.y)
            events.append(("down", self._cur_x, self._cur_y))
            next_x = clamp01(self._cur_x + step_x)
            next_y = clamp01(self._cur_y + step_y)

        self._cur_x = clamp01(next_x)
        self._cur_y = clamp01(next_y)
        self._last_move_ts = now
        events.append(("move", self._cur_x, self._cur_y))
        return events

    def tick_idle(self, ctrl: Optional[KeymapControl], now: Optional[float] = None) -> list[tuple[str, float, float]]:
        """Lift aim finger cleanly after brief mouse stillness so touch recentering stays fresh."""
        if not self._active:
            return []
        if now is None:
            now = time.perf_counter()
        if (now - self._last_move_ts) >= self.idle_lift_sec:
            x, y = self._cur_x, self._cur_y
            self.reset(ctrl)
            return [("up", x, y)]
        return []
