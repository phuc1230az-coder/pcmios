"""JSON keymap profile storage and MSI-App-Player-style default presets."""

from __future__ import annotations

import json
import re
from pathlib import Path

from pcmios.models import ControlKind, KeymapControl, KeymapProfile


def default_fps_profile() -> KeymapProfile:
    """Preset modeled after MSI App Player's PUBG / Free Fire / CODM layout (landscape)."""
    return KeymapProfile(
        name="FPS Shooter (PUBG / Free Fire)",
        aim_lock_key="F1",
        free_cursor_hold_key="Alt_L",
        overlay_opacity=0.72,
        rotation_deg=0,
        controls=[
            KeymapControl(
                id="dpad_wasd",
                kind=ControlKind.DPAD,
                x=0.17,
                y=0.70,
                label="Move",
                key_up="W",
                key_down="S",
                key_left="A",
                key_right="D",
                key_sprint="Shift_L",
                radius=0.09,
            ),
            KeymapControl(
                id="aim_xy",
                kind=ControlKind.AIM,
                x=0.68,
                y=0.48,
                label="Aim X/Y",
                key="F1",
                sens_x=1.20,
                sens_y=0.95,
                smoothing=0.12,
                recenter_radius=0.18,
            ),
            KeymapControl(
                id="fire_lmb",
                kind=ControlKind.FIRE,
                x=0.86,
                y=0.74,
                label="Fire",
                key="MouseLeft",
            ),
            KeymapControl(
                id="scope_rmb",
                kind=ControlKind.TAP,
                x=0.91,
                y=0.47,
                label="ADS",
                key="MouseRight",
            ),
            KeymapControl(
                id="jump_space",
                kind=ControlKind.TAP,
                x=0.92,
                y=0.63,
                label="Jump",
                key="Space",
            ),
            KeymapControl(
                id="crouch_c",
                kind=ControlKind.TAP,
                x=0.84,
                y=0.88,
                label="Crouch",
                key="C",
            ),
            KeymapControl(
                id="reload_r",
                kind=ControlKind.TAP,
                x=0.76,
                y=0.88,
                label="Reload",
                key="R",
            ),
            KeymapControl(
                id="bag_tab",
                kind=ControlKind.TAP,
                x=0.10,
                y=0.88,
                label="Bag",
                key="Tab",
            ),
            KeymapControl(
                id="loot_f",
                kind=ControlKind.TAP,
                x=0.62,
                y=0.58,
                label="Loot",
                key="F",
            ),
        ],
    )


def default_portrait_profile() -> KeymapProfile:
    """Simple portrait layout for testing, browsing, and casual games."""
    return KeymapProfile(
        name="Portrait Default",
        aim_lock_key="F1",
        free_cursor_hold_key="Alt_L",
        overlay_opacity=0.68,
        rotation_deg=0,
        controls=[
            KeymapControl(
                id="dpad_wasd",
                kind=ControlKind.DPAD,
                x=0.25,
                y=0.78,
                label="Move",
                key_up="W",
                key_down="S",
                key_left="A",
                key_right="D",
                radius=0.11,
            ),
            KeymapControl(
                id="aim_xy",
                kind=ControlKind.AIM,
                x=0.70,
                y=0.52,
                label="Aim X/Y",
                key="F1",
                sens_x=1.0,
                sens_y=1.0,
                recenter_radius=0.18,
            ),
            KeymapControl(
                id="tap_space",
                kind=ControlKind.TAP,
                x=0.80,
                y=0.80,
                label="Action",
                key="Space",
            ),
        ],
    )


class ProfileStore:
    """Manage JSON keymap profiles inside a workspace directory."""

    def __init__(self, profiles_dir: Path | str) -> None:
        self.profiles_dir = Path(profiles_dir)
        self.profiles_dir.mkdir(parents=True, exist_ok=True)
        self.ensure_defaults()

    @staticmethod
    def _slug(name: str) -> str:
        cleaned = re.sub(r"[^a-zA-Z0-9._-]+", "_", name.strip()).strip("_")
        return cleaned or "profile"

    def path_for(self, name: str) -> Path:
        return self.profiles_dir / f"{self._slug(name)}.json"

    def ensure_defaults(self) -> None:
        if list(self.profiles_dir.glob("*.json")):
            return
        self.save(default_fps_profile())
        self.save(default_portrait_profile())

    def list_names(self) -> list[str]:
        names: list[str] = []
        for path in sorted(self.profiles_dir.glob("*.json")):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                names.append(str(data.get("name") or path.stem))
            except Exception:
                names.append(path.stem)
        return names

    def load(self, name: str) -> KeymapProfile:
        direct = self.path_for(name)
        if direct.exists():
            return KeymapProfile.from_dict(json.loads(direct.read_text(encoding="utf-8")))
        for path in sorted(self.profiles_dir.glob("*.json")):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                if data.get("name") == name or path.stem == name:
                    return KeymapProfile.from_dict(data)
            except Exception:
                continue
        return default_fps_profile()

    def save(self, profile: KeymapProfile) -> Path:
        target = self.path_for(profile.name)
        target.write_text(json.dumps(profile.to_dict(), indent=2, ensure_ascii=False), encoding="utf-8")
        return target

    def delete(self, name: str) -> bool:
        for path in list(self.profiles_dir.glob("*.json")):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                if data.get("name") == name or path.stem == name:
                    path.unlink()
                    return True
            except Exception:
                if path.stem == name:
                    path.unlink()
                    return True
        return False
