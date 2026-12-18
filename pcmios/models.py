"""Core data models, keymap control schemas, and coordinate transformations."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Literal


class ControlKind(str, Enum):
    TAP = "tap"
    DPAD = "dpad"
    AIM = "aim"
    FIRE = "fire"
    SWIPE = "swipe"


def clamp01(value: float) -> float:
    """Clamp a floating-point coordinate to [0.0, 1.0]."""
    if value < 0.0:
        return 0.0
    if value > 1.0:
        return 1.0
    return float(value)


def normalize_rotation(degrees: int) -> int:
    """Normalize clockwise rotation degrees into {0, 90, 180, 270}."""
    d = degrees % 360
    if d in (0, 90, 180, 270):
        return d
    return 0


def compute_touch_rotation(
    video_rotation_deg: int,
    video_is_landscape: bool,
    requires_portrait_coords: bool,
    touch_rotation_mode: str = "auto",
) -> int:
    """Determine effective rotation_deg for TouchEngine -> device portrait mapping.

    When DVT/AirPlay already delivers upright landscape video (rotation_deg=0, w>h),
    physical HID digitizers (CoreDevice UniversalHID) still expect portrait coordinates,
    so auto mode applies 270 deg (iPhone Landscape Left / notch-left).
    """
    if touch_rotation_mode in ("0", "90", "180", "270"):
        return int(touch_rotation_mode)
    base = normalize_rotation(video_rotation_deg)
    if base == 0 and video_is_landscape and requires_portrait_coords:
        return 270
    return base


def viewport_to_device_norm(u: float, v: float, rotation_deg: int) -> tuple[float, float]:
    """Map normalized viewport coords (u, v) to device native portrait coords.

    ``rotation_deg`` is clockwise degrees applied to the raw portrait frame to
    display it upright on PC (0, 90, 180, 270 / -90).
    """
    u = clamp01(u)
    v = clamp01(v)
    rot = normalize_rotation(rotation_deg)
    if rot == 90:
        return clamp01(v), clamp01(1.0 - u)
    if rot == 270:
        return clamp01(1.0 - v), clamp01(u)
    if rot == 180:
        return clamp01(1.0 - u), clamp01(1.0 - v)
    return u, v


def device_to_hid_uint16(u: float, v: float) -> tuple[int, int]:
    """Convert normalized [0..1] device coords to CoreDevice UInt16 (0..65535)."""
    return (
        max(0, min(65535, round(clamp01(u) * 65535))),
        max(0, min(65535, round(clamp01(v) * 65535))),
    )


def device_to_pixels(u: float, v: float, width: int, height: int) -> tuple[int, int]:
    """Convert normalized [0..1] device coords to integer pixel coordinates."""
    return (
        max(0, min(max(0, width - 1), round(clamp01(u) * max(1, width - 1)))),
        max(0, min(max(0, height - 1), round(clamp01(v) * max(1, height - 1)))),
    )


@dataclass
class KeymapControl:
    """Single MSI-App-Player-style virtual touch control placed on the viewport."""

    id: str
    kind: ControlKind
    x: float = 0.5
    y: float = 0.5
    label: str = ""
    # Tap / Fire / Swipe trigger key (normalized name like 'Space', 'R', 'MouseLeft', 'MouseRight', 'F')
    key: str = "Space"
    # D-Pad directional keys + radius in normalized viewport units
    key_up: str = "W"
    key_down: str = "S"
    key_left: str = "A"
    key_right: str = "D"
    key_sprint: str = "Shift_L"
    radius: float = 0.085
    sprint_scale: float = 1.35
    # Aim (Free-look / Shooting Mode X & Y sensitivity)
    sens_x: float = 1.0
    sens_y: float = 1.0
    invert_y: bool = False
    smoothing: float = 0.15  # 0.0 = raw instant, 0.0..0.85 = EMA smoothing
    recenter_radius: float = 0.16  # max drift from (x, y) before seamless re-anchor
    # Swipe end point & duration
    x2: float = 0.5
    y2: float = 0.3
    swipe_ms: int = 160

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "kind": self.kind.value,
            "x": round(self.x, 5),
            "y": round(self.y, 5),
            "label": self.label,
            "key": self.key,
            "key_up": self.key_up,
            "key_down": self.key_down,
            "key_left": self.key_left,
            "key_right": self.key_right,
            "key_sprint": self.key_sprint,
            "radius": round(self.radius, 5),
            "sprint_scale": round(self.sprint_scale, 3),
            "sens_x": round(self.sens_x, 3),
            "sens_y": round(self.sens_y, 3),
            "invert_y": bool(self.invert_y),
            "smoothing": round(self.smoothing, 3),
            "recenter_radius": round(self.recenter_radius, 5),
            "x2": round(self.x2, 5),
            "y2": round(self.y2, 5),
            "swipe_ms": int(self.swipe_ms),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "KeymapControl":
        kind = ControlKind(data.get("kind", "tap"))
        return cls(
            id=str(data.get("id", "ctrl")),
            kind=kind,
            x=clamp01(float(data.get("x", 0.5))),
            y=clamp01(float(data.get("y", 0.5))),
            label=str(data.get("label", "")),
            key=str(data.get("key", "Space")),
            key_up=str(data.get("key_up", "W")),
            key_down=str(data.get("key_down", "S")),
            key_left=str(data.get("key_left", "A")),
            key_right=str(data.get("key_right", "D")),
            key_sprint=str(data.get("key_sprint", "Shift_L")),
            radius=max(0.02, min(0.35, float(data.get("radius", 0.085)))),
            sprint_scale=max(1.0, min(2.0, float(data.get("sprint_scale", 1.35)))),
            sens_x=max(0.05, min(8.0, float(data.get("sens_x", 1.0)))),
            sens_y=max(0.05, min(8.0, float(data.get("sens_y", 1.0)))),
            invert_y=bool(data.get("invert_y", False)),
            smoothing=max(0.0, min(0.85, float(data.get("smoothing", 0.15)))),
            recenter_radius=max(0.04, min(0.45, float(data.get("recenter_radius", 0.16)))),
            x2=clamp01(float(data.get("x2", 0.5))),
            y2=clamp01(float(data.get("y2", 0.3))),
            swipe_ms=max(40, min(2000, int(data.get("swipe_ms", 160)))),
        )


@dataclass
class KeymapProfile:
    """Complete MSI-App-Player-style profile for one game or layout."""

    name: str
    aim_lock_key: str = "F1"
    free_cursor_hold_key: str = "Alt_L"
    overlay_opacity: float = 0.72
    rotation_deg: int = 0  # 0 = portrait/upright video, 90 / 270 = rotate video
    touch_rotation_mode: str = "auto"  # 'auto' | '0' | '90' | '180' | '270'
    controls: list[KeymapControl] = field(default_factory=list)

    def get_aim_control(self) -> KeymapControl | None:
        for c in self.controls:
            if c.kind == ControlKind.AIM:
                return c
        return None

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "aim_lock_key": self.aim_lock_key,
            "free_cursor_hold_key": self.free_cursor_hold_key,
            "overlay_opacity": round(self.overlay_opacity, 3),
            "rotation_deg": normalize_rotation(self.rotation_deg),
            "touch_rotation_mode": self.touch_rotation_mode,
            "controls": [c.to_dict() for c in self.controls],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "KeymapProfile":
        return cls(
            name=str(data.get("name", "Default")),
            aim_lock_key=str(data.get("aim_lock_key", "F1")),
            free_cursor_hold_key=str(data.get("free_cursor_hold_key", "Alt_L")),
            overlay_opacity=max(0.0, min(1.0, float(data.get("overlay_opacity", 0.72)))),
            rotation_deg=normalize_rotation(int(data.get("rotation_deg", 0))),
            touch_rotation_mode=str(data.get("touch_rotation_mode", "auto"))
            if str(data.get("touch_rotation_mode", "auto")) in ("auto", "0", "90", "180", "270")
            else "auto",
            controls=[KeymapControl.from_dict(item) for item in data.get("controls", [])],
        )


@dataclass(frozen=True)
class TouchContact:
    """Normalized active touch contact (up to 5 simultaneous fingers)."""

    finger_id: int  # 0..4
    x: float  # normalized [0..1] viewport or device coords
    y: float
    touching: bool = True
    source: str = ""


@dataclass
class DeviceSummary:
    """Discovered iOS device metadata."""

    udid: str
    name: str
    product_type: str
    ios_version: str
    connection_type: Literal["USB", "Network", "QuickTimeUSB", "Unknown"] = "Unknown"
    display_width: int = 1242
    display_height: int = 2688
