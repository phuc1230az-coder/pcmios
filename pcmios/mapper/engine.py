"""Translates PC keyboard + mouse events into multi-touch iPhone gestures."""

from __future__ import annotations

import asyncio
import math
import time
from typing import Callable, Optional

from pcmios.input_backends.base import TouchEngine
from pcmios.mapper.mouse_capture import AimController, Win32MouseLock
from pcmios.models import ControlKind, KeymapControl, KeymapProfile, clamp01


_TK_KEY_ALIASES: dict[str, str] = {
    "space": "Space",
    "return": "Enter",
    "kp_enter": "Enter",
    "escape": "Esc",
    "backspace": "Backspace",
    "tab": "Tab",
    "iso_left_tab": "Tab",
    "shift_l": "Shift_L",
    "shift_r": "Shift_R",
    "control_l": "Ctrl_L",
    "control_r": "Ctrl_R",
    "alt_l": "Alt_L",
    "alt_r": "Alt_R",
    "grave": "`",
    "asciitilde": "`",
    "up": "Up",
    "down": "Down",
    "left": "Left",
    "right": "Right",
    "mouse1": "MouseLeft",
    "mouseleft": "MouseLeft",
    "mouse2": "MouseMiddle",
    "mousemiddle": "MouseMiddle",
    "mouse3": "MouseRight",
    "mouseright": "MouseRight",
    "mouse4": "Mouse4",
    "mouse5": "Mouse5",
}


def normalize_tk_key(keysym: str) -> str:
    """Normalize Tk keysyms (e.g. 'w', 'W', 'space', 'F1') into canonical profile names."""
    if not keysym:
        return ""
    low = keysym.lower()
    if low in _TK_KEY_ALIASES:
        return _TK_KEY_ALIASES[low]
    if len(keysym) == 1:
        return keysym.upper()
    if low.startswith("f") and low[1:].isdigit():
        return f"F{low[1:]}"
    return keysym


class InputMapperEngine:
    """Coordinates MSI App Player-style WASD, Aim X/Y, Fire, Tap, and Swipe controls."""

    def __init__(
        self,
        touch_engine: TouchEngine,
        profile: KeymapProfile,
        *,
        mouse_lock: Optional[Win32MouseLock] = None,
        on_aim_lock_changed: Optional[Callable[[bool], None]] = None,
        schedule_coro: Optional[Callable[[object], None]] = None,
    ) -> None:
        self.touch = touch_engine
        self.profile = profile
        self.mouse_lock = mouse_lock or Win32MouseLock()
        self.aim_ctrl = AimController()
        self.on_aim_lock_changed = on_aim_lock_changed
        self._schedule_coro = schedule_coro

        self._pressed_keys: set[str] = set()
        self._aim_locked = False
        self._temp_free_cursor = False
        self._edit_mode = False
        self._direct_mouse_down = False
        self._viewport_center_fn: Optional[Callable[[], tuple[int, int]]] = None

    @property
    def aim_locked(self) -> bool:
        return self._aim_locked and not self._temp_free_cursor and not self._edit_mode

    def set_viewport_center_provider(self, fn: Callable[[], tuple[int, int]]) -> None:
        self._viewport_center_fn = fn

    def set_profile(self, profile: KeymapProfile) -> None:
        self.release_all()
        self.profile = profile
        self.touch.set_rotation(profile.rotation_deg)

    def set_edit_mode(self, enabled: bool) -> None:
        self._edit_mode = enabled
        if enabled:
            self.set_aim_locked(False)
            self.release_all()

    def set_aim_locked(self, locked: bool) -> None:
        if self._edit_mode and locked:
            locked = False
        if self._aim_locked == locked:
            return
        self._aim_locked = locked
        if not locked:
            self.mouse_lock.unlock()
            self._lift_aim()
        elif not self._temp_free_cursor and self._viewport_center_fn is not None:
            cx, cy = self._viewport_center_fn()
            self.mouse_lock.lock(cx, cy)
        if self.on_aim_lock_changed is not None:
            self.on_aim_lock_changed(self.aim_locked)

    def toggle_aim_lock(self) -> bool:
        self.set_aim_locked(not self._aim_locked)
        return self.aim_locked

    def release_all(self) -> None:
        self._pressed_keys.clear()
        self._temp_free_cursor = False
        self._direct_mouse_down = False
        self.aim_ctrl.reset(self.profile.get_aim_control())
        self.touch.release_all()
        self._request_flush()

    def _request_flush(self) -> None:
        if self._schedule_coro is not None:
            self._schedule_coro(self.touch.flush())

    def _lift_aim(self) -> None:
        aim = self.profile.get_aim_control()
        self.aim_ctrl.reset(aim)
        self.touch.touch_up("aim")
        self._request_flush()

    def on_key_down(self, raw_key: str) -> bool:
        """Handle key press. Returns True if consumed by keymapper."""
        if self._edit_mode:
            return False
        key = normalize_tk_key(raw_key)
        if not key:
            return False

        # Aim lock toggle (e.g. F1)
        if key == normalize_tk_key(self.profile.aim_lock_key):
            if key not in self._pressed_keys:
                self._pressed_keys.add(key)
                self.toggle_aim_lock()
            return True

        # Hold-to-free-cursor (e.g. Alt_L)
        if key == normalize_tk_key(self.profile.free_cursor_hold_key):
            if not self._temp_free_cursor:
                self._temp_free_cursor = True
                if self._aim_locked:
                    self.mouse_lock.unlock()
                    self._lift_aim()
                    if self.on_aim_lock_changed is not None:
                        self.on_aim_lock_changed(self.aim_locked)
            self._pressed_keys.add(key)
            return True

        if key in self._pressed_keys:
            return True
        self._pressed_keys.add(key)

        consumed = self._apply_key_bindings(key, down=True)
        if consumed:
            self._request_flush()
        return consumed

    def on_key_up(self, raw_key: str) -> bool:
        if self._edit_mode:
            return False
        key = normalize_tk_key(raw_key)
        if not key:
            return False
        self._pressed_keys.discard(key)

        if key == normalize_tk_key(self.profile.aim_lock_key):
            return True

        if key == normalize_tk_key(self.profile.free_cursor_hold_key):
            if self._temp_free_cursor:
                self._temp_free_cursor = False
                if self._aim_locked and self._viewport_center_fn is not None:
                    cx, cy = self._viewport_center_fn()
                    self.mouse_lock.lock(cx, cy)
                if self.on_aim_lock_changed is not None:
                    self.on_aim_lock_changed(self.aim_locked)
            return True

        consumed = self._apply_key_bindings(key, down=False)
        if consumed:
            self._request_flush()
        return consumed

    def _apply_key_bindings(self, key: str, *, down: bool) -> bool:
        consumed = False
        for ctrl in self.profile.controls:
            if ctrl.kind == ControlKind.DPAD:
                dpad_keys = {
                    normalize_tk_key(ctrl.key_up),
                    normalize_tk_key(ctrl.key_down),
                    normalize_tk_key(ctrl.key_left),
                    normalize_tk_key(ctrl.key_right),
                    normalize_tk_key(ctrl.key_sprint),
                }
                if key in dpad_keys:
                    self._update_dpad(ctrl)
                    consumed = True
            elif ctrl.kind == ControlKind.TAP:
                if key == normalize_tk_key(ctrl.key):
                    if down:
                        self.touch.touch_down_or_move(f"tap:{ctrl.id}", ctrl.x, ctrl.y)
                    else:
                        self.touch.touch_up(f"tap:{ctrl.id}")
                    consumed = True
            elif ctrl.kind == ControlKind.FIRE:
                if key == normalize_tk_key(ctrl.key):
                    if down:
                        self.touch.touch_down_or_move(f"fire:{ctrl.id}", ctrl.x, ctrl.y)
                    else:
                        self.touch.touch_up(f"fire:{ctrl.id}")
                    consumed = True
            elif ctrl.kind == ControlKind.SWIPE:
                if down and key == normalize_tk_key(ctrl.key):
                    if self._schedule_coro is not None:
                        self._schedule_coro(self._run_swipe(ctrl))
                    consumed = True
        return consumed

    def _update_dpad(self, ctrl: KeymapControl) -> None:
        dx = 0.0
        dy = 0.0
        if normalize_tk_key(ctrl.key_up) in self._pressed_keys:
            dy -= 1.0
        if normalize_tk_key(ctrl.key_down) in self._pressed_keys:
            dy += 1.0
        if normalize_tk_key(ctrl.key_left) in self._pressed_keys:
            dx -= 1.0
        if normalize_tk_key(ctrl.key_right) in self._pressed_keys:
            dx += 1.0

        tag = f"dpad:{ctrl.id}"
        if dx == 0.0 and dy == 0.0:
            self.touch.touch_up(tag)
            return

        mag = math.hypot(dx, dy)
        dx /= mag
        dy /= mag
        rad = ctrl.radius
        if normalize_tk_key(ctrl.key_sprint) in self._pressed_keys:
            rad *= ctrl.sprint_scale
        tx = clamp01(ctrl.x + dx * rad)
        ty = clamp01(ctrl.y + dy * rad)
        self.touch.touch_down_or_move(tag, tx, ty)

    async def _run_swipe(self, ctrl: KeymapControl) -> None:
        tag = f"swipe:{ctrl.id}"
        steps = max(4, ctrl.swipe_ms // 16)
        interval = (ctrl.swipe_ms / 1000.0) / steps
        for i in range(steps + 1):
            t = i / steps
            x = ctrl.x + (ctrl.x2 - ctrl.x) * t
            y = ctrl.y + (ctrl.y2 - ctrl.y) * t
            self.touch.touch_down_or_move(tag, x, y)
            await self.touch.flush()
            if i < steps:
                await asyncio.sleep(interval)
        self.touch.touch_up(tag)
        await self.touch.flush()

    def on_mouse_button(self, button_name: str, down: bool, vx: float, vy: float) -> None:
        """Handle mouse press/release on viewport.

        When Aim Lock is ON, MouseLeft/MouseRight trigger mapped Fire/ADS buttons.
        When Aim Lock is OFF (and not editing), MouseLeft directly touches/drags the screen.
        """
        if self._edit_mode:
            return
        norm_btn = normalize_tk_key(button_name)
        if self.aim_locked:
            if down:
                self._pressed_keys.add(norm_btn)
            else:
                self._pressed_keys.discard(norm_btn)
            if self._apply_key_bindings(norm_btn, down=down):
                self._request_flush()
            return

        # Direct touch pass-through when cursor is unlocked; still allow mapped auxiliary mouse buttons
        if norm_btn == "MouseLeft":
            if down:
                self._direct_mouse_down = True
                self.touch.touch_down_or_move("mouse_direct", vx, vy)
            else:
                self._direct_mouse_down = False
                self.touch.touch_up("mouse_direct")
            self._request_flush()
        else:
            if down:
                self._pressed_keys.add(norm_btn)
            else:
                self._pressed_keys.discard(norm_btn)
            if self._apply_key_bindings(norm_btn, down=down):
                self._request_flush()

    def on_mouse_move_unlocked(self, vx: float, vy: float) -> None:
        if self._edit_mode or self.aim_locked or not self._direct_mouse_down:
            return
        self.touch.touch_down_or_move("mouse_direct", vx, vy)
        self._request_flush()

    def process_aim_delta(self, dx_px: float, dy_px: float, now: Optional[float] = None) -> bool:
        """Feed raw cursor delta when Aim Lock is active. Returns True if touch updated."""
        if not self.aim_locked:
            return False
        aim = self.profile.get_aim_control()
        if aim is None:
            return False
        events = self.aim_ctrl.feed_delta(dx_px, dy_px, aim, now=now)
        if not events:
            return False
        for kind, tx, ty in events:
            if kind in ("down", "move"):
                self.touch.touch_down_or_move("aim", tx, ty)
            elif kind == "up":
                self.touch.touch_up("aim")
        self._request_flush()
        return True

    def tick(self, now: Optional[float] = None) -> None:
        """Periodic 120Hz tick: poll Win32 cursor lock deltas and lift idle aim finger."""
        if now is None:
            now = time.perf_counter()
        if self.aim_locked:
            dx, dy = self.mouse_lock.poll_delta()
            if dx != 0 or dy != 0:
                self.process_aim_delta(dx, dy, now=now)
            else:
                aim = self.profile.get_aim_control()
                idle_events = self.aim_ctrl.tick_idle(aim, now=now)
                if idle_events:
                    self.touch.touch_up("aim")
                    self._request_flush()
