"""High-FPS Canvas viewport with translucent MSI-style HUD & drag-and-drop Keymap Editor."""

from __future__ import annotations

import math
import tkinter as tk
from typing import Any, Callable, Optional

import customtkinter as ctk
from PIL import Image, ImageTk

from pcmios.mapper.engine import InputMapperEngine, normalize_tk_key
from pcmios.models import ControlKind, KeymapControl, KeymapProfile, TouchContact, clamp01
from pcmios.ui import theme


def _format_key_badge(key: str) -> str:
    """Short readable badge label for keymap circles."""
    aliases = {
        "MouseRight": "RMB",
        "MouseLeft": "LMB",
        "MouseMiddle": "MMB",
        "Mouse4": "M4",
        "Mouse5": "M5",
        "Shift_L": "Shift",
        "Shift_R": "RShft",
        "Ctrl_L": "Ctrl",
        "Ctrl_R": "RCtrl",
        "Alt_L": "Alt",
        "Alt_R": "RAlt",
        "Win_L": "Win",
        "Win_R": "RWin",
        "Escape": "Esc",
        "Backspace": "Bksp",
    }
    return aliases.get(key, key)[:6]


class MirrorViewport(ctk.CTkFrame):
    """Renders the iPhone screen, interactive keymap controls overlay, and live touch dots."""

    def __init__(
        self,
        master: ctk.CTkBaseClass,
        mapper: InputMapperEngine,
        *,
        on_control_selected: Optional[Callable[[Optional[KeymapControl]], None]] = None,
        on_profile_changed: Optional[Callable[[], None]] = None,
        on_quick_bind_request: Optional[Callable[[float, float, Optional[KeymapControl]], None]] = None,
        on_capture_mouse_bind: Optional[Callable[[str], bool]] = None,
        on_delete_control: Optional[Callable[[str], None]] = None,
    ) -> None:
        super().__init__(master, fg_color="#07090D", corner_radius=8)
        self.mapper = mapper
        self.on_control_selected = on_control_selected
        self.on_profile_changed = on_profile_changed
        self.on_quick_bind_request = on_quick_bind_request
        self.on_capture_mouse_bind = on_capture_mouse_bind
        self.on_delete_control = on_delete_control

        self.canvas = tk.Canvas(
            self,
            bg="#07090D",
            highlightthickness=0,
            bd=0,
            cursor="arrow",
        )
        self.canvas.pack(fill="both", expand=True, padx=2, pady=2)

        self._photo: Optional[ImageTk.PhotoImage] = None
        self._last_source_img: Optional[Image.Image] = None
        self._last_video_key: Any = None
        self._last_hud_key: Any = None
        self._last_touch_key: Any = None
        self._last_placeholder_key: Any = None
        self._img_box = (0, 0, 1280, 720)  # (x0, y0, w, h) inside canvas
        self._edit_mode = False
        self._selected_id: Optional[str] = None
        self._drag_target: Optional[tuple[str, str]] = None  # (ctrl_id, 'body'|'p2'|'radius')
        self._drag_offset = (0.0, 0.0)
        self._press_px = (0.0, 0.0)
        self._moved_while_down = False
        self._skip_next_lmb_release = False
        self._delete_hit_id: Optional[str] = None
        self._live_touches: list[TouchContact] = []
        self._awaiting_bind_id: Optional[str] = None

        self.canvas.bind("<Configure>", self._on_resize)
        self.canvas.bind("<ButtonPress-1>", lambda e: self._on_mouse(e, "MouseLeft", True))
        self.canvas.bind("<ButtonRelease-1>", lambda e: self._on_mouse(e, "MouseLeft", False))
        self.canvas.bind("<ButtonPress-2>", lambda e: self._on_mouse(e, "MouseMiddle", True))
        self.canvas.bind("<ButtonRelease-2>", lambda e: self._on_mouse(e, "MouseMiddle", False))
        self.canvas.bind("<ButtonPress-3>", lambda e: self._on_mouse(e, "MouseRight", True))
        self.canvas.bind("<ButtonRelease-3>", lambda e: self._on_mouse(e, "MouseRight", False))
        self.canvas.bind("<ButtonPress-4>", lambda e: self._on_mouse(e, "Mouse4", True))
        self.canvas.bind("<ButtonRelease-4>", lambda e: self._on_mouse(e, "Mouse4", False))
        self.canvas.bind("<ButtonPress-5>", lambda e: self._on_mouse(e, "Mouse5", True))
        self.canvas.bind("<ButtonRelease-5>", lambda e: self._on_mouse(e, "Mouse5", False))
        self.canvas.bind("<Motion>", self._on_motion)

    @property
    def selected_control_id(self) -> Optional[str]:
        return self._selected_id

    def set_edit_mode(self, enabled: bool) -> None:
        self._edit_mode = enabled
        self._drag_target = None
        self._awaiting_bind_id = None
        self._skip_next_lmb_release = False
        self._delete_hit_id = None
        self.canvas.configure(cursor="hand2" if enabled else "arrow")
        if not enabled:
            self._selected_id = None
            if self.on_control_selected:
                self.on_control_selected(None)

    def set_awaiting_bind(self, ctrl_id: Optional[str]) -> None:
        self._awaiting_bind_id = ctrl_id

    def set_selected_control(self, ctrl_id: Optional[str]) -> None:
        self._selected_id = ctrl_id
        if self.on_control_selected:
            found = self._find_ctrl(ctrl_id) if ctrl_id else None
            self.on_control_selected(found)

    def set_live_touches(self, touches: list[TouchContact]) -> None:
        self._live_touches = list(touches)

    def get_screen_center(self) -> tuple[int, int]:
        x0, y0, w, h = self._img_box
        cx = self.canvas.winfo_rootx() + x0 + w // 2
        cy = self.canvas.winfo_rooty() + y0 + h // 2
        return (cx, cy)

    def _find_ctrl(self, ctrl_id: Optional[str]) -> Optional[KeymapControl]:
        if not ctrl_id:
            return None
        for c in self.mapper.profile.controls:
            if c.id == ctrl_id:
                return c
        return None

    def _canvas_to_norm(self, px: float, py: float) -> tuple[float, float]:
        x0, y0, w, h = self._img_box
        if w <= 1 or h <= 1:
            return (0.5, 0.5)
        return (clamp01((px - x0) / w), clamp01((py - y0) / h))

    def _norm_to_canvas(self, u: float, v: float) -> tuple[float, float]:
        x0, y0, w, h = self._img_box
        return (x0 + u * w, y0 + v * h)

    def _on_resize(self, _event: tk.Event[tk.Misc]) -> None:
        self._last_video_key = None
        self._last_hud_key = None
        self._last_touch_key = None
        self._last_placeholder_key = None

    def _on_mouse(self, event: tk.Event[tk.Misc], btn: str, down: bool) -> Optional[str]:
        self.canvas.focus_set()
        vx, vy = self._canvas_to_norm(event.x, event.y)

        if self._edit_mode:
            if down and self.on_capture_mouse_bind is not None and self.on_capture_mouse_bind(btn):
                if btn == "MouseLeft":
                    self._skip_next_lmb_release = True
                return "break"
            if btn == "MouseLeft":
                if down:
                    self._press_px = (float(event.x), float(event.y))
                    self._moved_while_down = False
                    self._start_editor_drag(event.x, event.y)
                else:
                    self._drag_target = None
                    del_id = self._delete_hit_id
                    self._delete_hit_id = None
                    if self._skip_next_lmb_release:
                        self._skip_next_lmb_release = False
                        return "break"
                    if del_id is not None and not self._moved_while_down:
                        if self.on_delete_control is not None:
                            self.on_delete_control(del_id)
                        return "break"
                    if not self._moved_while_down and self.on_quick_bind_request is not None:
                        self.on_quick_bind_request(vx, vy, self._find_ctrl(self._selected_id))
                    elif self._moved_while_down and self.on_profile_changed:
                        self.on_profile_changed()
            return "break"

        self.mapper.on_mouse_button(btn, down, vx, vy)
        return None

    def _on_motion(self, event: tk.Event[tk.Misc]) -> None:
        vx, vy = self._canvas_to_norm(event.x, event.y)
        if self._edit_mode and self._drag_target is not None:
            if not self._moved_while_down:
                if math.hypot(event.x - self._press_px[0], event.y - self._press_px[1]) < 5.0:
                    return
                self._moved_while_down = True
            ctrl_id, part = self._drag_target
            ctrl = self._find_ctrl(ctrl_id)
            if ctrl is None:
                return
            if part == "body":
                ctrl.x = clamp01(vx - self._drag_offset[0])
                ctrl.y = clamp01(vy - self._drag_offset[1])
            elif part == "p2":
                ctrl.x2 = clamp01(vx)
                ctrl.y2 = clamp01(vy)
            elif part == "radius":
                dist = math.hypot(vx - ctrl.x, vy - ctrl.y)
                ctrl.radius = max(0.03, min(0.30, dist))
            if self.on_profile_changed:
                self.on_profile_changed()
            return

        if not self._edit_mode:
            self.mapper.on_mouse_move_unlocked(vx, vy)

    def _delete_badge_pos(self, ctrl: KeymapControl, vw: float) -> tuple[float, float]:
        cx, cy = self._norm_to_canvas(ctrl.x, ctrl.y)
        if ctrl.kind == ControlKind.DPAD:
            r = max(24.0, ctrl.radius * vw) * 0.78
            return (cx + r, cy - r)
        if ctrl.kind == ControlKind.AIM:
            return (cx + 24.0, cy - 24.0)
        if ctrl.kind == ControlKind.FIRE:
            return (cx + 20.0, cy - 20.0)
        if ctrl.kind == ControlKind.SWIPE:
            return (cx + 15.0, cy - 15.0)
        return (cx + 17.0, cy - 17.0)

    def _start_editor_drag(self, px: float, py: float) -> None:
        profile = self.mapper.profile
        vx, vy = self._canvas_to_norm(px, py)
        vw = float(self._img_box[2])
        self._delete_hit_id = None

        # Check red '×' delete badge first on every control
        for ctrl in reversed(profile.controls):
            bx, by = self._delete_badge_pos(ctrl, vw)
            if math.hypot(px - bx, py - by) <= 11.0:
                self._delete_hit_id = ctrl.id
                self._drag_target = None
                return

        hit_ctrl: Optional[KeymapControl] = None
        hit_part = "body"

        for ctrl in reversed(profile.controls):
            if ctrl.kind == ControlKind.SWIPE:
                cx2, cy2 = self._norm_to_canvas(ctrl.x2, ctrl.y2)
                if math.hypot(px - cx2, py - cy2) <= 18:
                    hit_ctrl = ctrl
                    hit_part = "p2"
                    break
            if ctrl.kind == ControlKind.DPAD:
                rx, ry = self._norm_to_canvas(ctrl.x + ctrl.radius, ctrl.y)
                if math.hypot(px - rx, py - ry) <= 14:
                    hit_ctrl = ctrl
                    hit_part = "radius"
                    break
            cx, cy = self._norm_to_canvas(ctrl.x, ctrl.y)
            pick_r = max(24.0, (ctrl.radius * self._img_box[2]) if ctrl.kind == ControlKind.DPAD else 28.0)
            if math.hypot(px - cx, py - cy) <= pick_r:
                hit_ctrl = ctrl
                hit_part = "body"
                break

        if hit_ctrl is not None:
            self.set_selected_control(hit_ctrl.id)
            self._drag_target = (hit_ctrl.id, hit_part)
            self._drag_offset = (vx - hit_ctrl.x, vy - hit_ctrl.y)
        else:
            self.set_selected_control(None)
            self._drag_target = None

    def render(
        self,
        frame_image: Optional[Image.Image],
        profile: KeymapProfile,
        *,
        placeholder_text: Optional[str] = None,
    ) -> None:
        """Draw only changed video, placeholder, HUD, or touch layers to eliminate flicker."""
        cw = max(100, self.canvas.winfo_width())
        ch = max(100, self.canvas.winfo_height())

        if frame_image is not None:
            if self._last_placeholder_key is not None:
                self.canvas.delete("placeholder")
                self._last_placeholder_key = None

            video_key = (id(frame_image), frame_image.size, profile.rotation_deg, cw, ch)
            if video_key != self._last_video_key:
                img = frame_image
                if profile.rotation_deg in (90, 180, 270):
                    # PIL.Image.rotate uses CCW degrees; clockwise rot -> -rotation_deg
                    img = img.rotate(-profile.rotation_deg, expand=True)

                iw, ih = img.size
                scale = min(cw / max(1, iw), ch / max(1, ih))
                dw = max(16, int(iw * scale))
                dh = max(16, int(ih * scale))
                x0 = (cw - dw) // 2
                y0 = (ch - dh) // 2
                self._img_box = (x0, y0, dw, dh)

                resized = img.resize((dw, dh), Image.Resampling.BILINEAR)
                self._photo = ImageTk.PhotoImage(resized)
                if self.canvas.find_withtag("video"):
                    self.canvas.coords("video", x0, y0)
                    self.canvas.itemconfigure("video", image=self._photo)
                else:
                    self.canvas.create_image(x0, y0, anchor="nw", image=self._photo, tags=("video",))
                    self.canvas.tag_lower("video")
                self._last_source_img = frame_image
                self._last_video_key = video_key
        else:
            if self._last_video_key is not None:
                self.canvas.delete("video")
                self._photo = None
                self._last_source_img = None
                self._last_video_key = None

            self._img_box = (20, 20, cw - 40, ch - 40)
            ph_text = placeholder_text or "Chua ket noi video — Chon thiet bi hoac Demo Mode"
            ph_key = (ph_text, self._img_box)
            if ph_key != self._last_placeholder_key:
                self.canvas.delete("placeholder")
                self.canvas.create_rectangle(
                    *self._box_coords(),
                    outline=theme.BORDER,
                    width=2,
                    fill="#0D121A",
                    tags=("placeholder",),
                )
                self.canvas.create_text(
                    cw // 2,
                    ch // 2,
                    text=ph_text,
                    fill=theme.TEXT_MUTED,
                    font=("Segoe UI", 13),
                    tags=("placeholder",),
                )
                self.canvas.tag_lower("placeholder")
                self._last_placeholder_key = ph_key

        hud_visible = profile.overlay_opacity > 0.02 or self._edit_mode
        hud_key = (
            self._img_box,
            hud_visible,
            self._edit_mode,
            self._selected_id,
            self._awaiting_bind_id,
            self.mapper.aim_locked,
            round(profile.overlay_opacity, 2),
            profile.aim_lock_key,
            tuple(
                (
                    c.id,
                    c.kind.value,
                    round(c.x, 4),
                    round(c.y, 4),
                    round(c.x2, 4),
                    round(c.y2, 4),
                    round(c.radius, 4),
                    c.key,
                    c.label,
                    round(c.sens_x, 2),
                    round(c.sens_y, 2),
                )
                for c in profile.controls
            ),
        )
        if hud_key != self._last_hud_key:
            self.canvas.delete("hud")
            if hud_visible:
                self._draw_controls_hud(profile)
            self._last_hud_key = hud_key
            self.canvas.tag_raise("touches")

        touch_key = (
            self._img_box,
            tuple((t.finger_id, round(t.x, 4), round(t.y, 4)) for t in self._live_touches),
        )
        if touch_key != self._last_touch_key:
            self.canvas.delete("touches")
            self._draw_live_touches()
            self._last_touch_key = touch_key

    def _box_coords(self) -> tuple[int, int, int, int]:
        x0, y0, w, h = self._img_box
        return (x0, y0, x0 + w, y0 + h)

    def _draw_controls_hud(self, profile: KeymapProfile) -> None:
        _, _, vw, _ = self._img_box
        stipple = "" if self._edit_mode or profile.overlay_opacity >= 0.85 else "gray50"
        cw = max(100, self.canvas.winfo_width())

        if self._edit_mode:
            if self._awaiting_bind_id is not None:
                banner = "DANG CHO GAN PHIM: Bam PHIM (ke ca Shift/Ctrl) hoac CHUOT  (Esc: huy, Del: xoa)"
                b_col = theme.ACCENT_AMBER
            else:
                banner = "CHINH PHIM: Click man hinh de tao/gan nut  |  Keo de doi cho  |  Bam × do de xoa"
                b_col = theme.ACCENT_CYAN
            self.canvas.create_rectangle(
                cw // 2 - 330,
                8,
                cw // 2 + 330,
                34,
                fill="#0B1220",
                outline=b_col,
                width=1.5,
                tags=("hud",),
            )
            self.canvas.create_text(
                cw // 2,
                21,
                text=banner,
                fill=b_col,
                font=("Segoe UI", 10, "bold"),
                tags=("hud",),
            )

        for ctrl in profile.controls:
            cx, cy = self._norm_to_canvas(ctrl.x, ctrl.y)
            selected = self._edit_mode and ctrl.id == self._selected_id
            awaiting = self._edit_mode and ctrl.id == self._awaiting_bind_id

            if ctrl.kind == ControlKind.DPAD:
                r = max(24.0, ctrl.radius * vw)
                ring_color = theme.ACCENT_AMBER if selected else theme.ACCENT_CYAN
                self.canvas.create_oval(
                    cx - r,
                    cy - r,
                    cx + r,
                    cy + r,
                    outline=ring_color,
                    width=3 if selected else 2,
                    fill="#0B2230" if self._edit_mode else "",
                    stipple=stipple if self._edit_mode else "",
                    tags=("hud",),
                )
                self.canvas.create_oval(cx - 5, cy - 5, cx + 5, cy + 5, fill=ring_color, outline="", tags=("hud",))
                # Directional keycaps
                offsets = [
                    (0, -r * 0.72, ctrl.key_up),
                    (0, r * 0.72, ctrl.key_down),
                    (-r * 0.72, 0, ctrl.key_left),
                    (r * 0.72, 0, ctrl.key_right),
                ]
                for ox, oy, kname in offsets:
                    self.canvas.create_text(
                        cx + ox,
                        cy + oy,
                        text=kname,
                        fill=theme.TEXT_PRIMARY,
                        font=("Consolas", 10, "bold"),
                        tags=("hud",),
                    )
                if self._edit_mode:
                    # Radius resize handle on right edge
                    self.canvas.create_rectangle(
                        cx + r - 6,
                        cy - 6,
                        cx + r + 6,
                        cy + 6,
                        fill=theme.ACCENT_AMBER,
                        outline="#000",
                        tags=("hud",),
                    )

            elif ctrl.kind == ControlKind.AIM:
                col = theme.ACCENT_AMBER if selected else (theme.ACCENT_GREEN if self.mapper.aim_locked else theme.ACCENT_CYAN)
                r = 26
                self.canvas.create_oval(cx - r, cy - r, cx + r, cy + r, outline=col, width=2, tags=("hud",))
                self.canvas.create_line(cx - r - 6, cy, cx + r + 6, cy, fill=col, width=1.5, tags=("hud",))
                self.canvas.create_line(cx, cy - r - 6, cx, cy + r + 6, fill=col, width=1.5, tags=("hud",))
                badge = f"{profile.aim_lock_key}  X:{ctrl.sens_x:.2f} Y:{ctrl.sens_y:.2f}"
                self.canvas.create_text(
                    cx,
                    cy + r + 14,
                    text=badge,
                    fill=col,
                    font=("Consolas", 10, "bold"),
                    tags=("hud",),
                )

            elif ctrl.kind == ControlKind.FIRE:
                col = theme.ACCENT_AMBER if (selected or awaiting) else theme.ACCENT_CRIMSON
                r = 24 if awaiting else 22
                self.canvas.create_oval(
                    cx - r,
                    cy - r,
                    cx + r,
                    cy + r,
                    outline=col,
                    width=3 if (selected or awaiting) else 2,
                    fill="#331118",
                    stipple=stipple,
                    tags=("hud",),
                )
                self.canvas.create_text(
                    cx,
                    cy,
                    text="?" if awaiting else ("FIRE" if ctrl.key == "MouseLeft" else _format_key_badge(ctrl.key)),
                    fill="#FFFFFF",
                    font=("Consolas", 10 if awaiting else 9, "bold"),
                    tags=("hud",),
                )

            elif ctrl.kind == ControlKind.SWIPE:
                x2, y2 = self._norm_to_canvas(ctrl.x2, ctrl.y2)
                col = theme.ACCENT_AMBER if (selected or awaiting) else theme.ACCENT_PURPLE
                self.canvas.create_line(cx, cy, x2, y2, fill=col, width=2.5, arrow="last", tags=("hud",))
                self.canvas.create_oval(cx - 16, cy - 16, cx + 16, cy + 16, outline=col, width=3 if awaiting else 2, fill="#1E1433", stipple=stipple, tags=("hud",))
                self.canvas.create_text(cx, cy, text="?" if awaiting else _format_key_badge(ctrl.key), fill=theme.TEXT_PRIMARY, font=("Consolas", 9, "bold"), tags=("hud",))
                if self._edit_mode:
                    self.canvas.create_oval(x2 - 8, y2 - 8, x2 + 8, y2 + 8, fill=col, outline="#000", tags=("hud",))

            else:  # TAP
                col = theme.ACCENT_AMBER if (selected or awaiting) else theme.ACCENT_CYAN
                r = 21 if awaiting else 18
                self.canvas.create_oval(
                    cx - r,
                    cy - r,
                    cx + r,
                    cy + r,
                    outline=col,
                    width=3 if (selected or awaiting) else 2,
                    fill="#2A1D08" if awaiting else "#14202E",
                    stipple=stipple,
                    tags=("hud",),
                )
                txt = "?" if awaiting else _format_key_badge(ctrl.key)
                self.canvas.create_text(
                    cx,
                    cy,
                    text=txt,
                    fill=theme.ACCENT_AMBER if awaiting else theme.TEXT_PRIMARY,
                    font=("Consolas", 11 if awaiting else 9, "bold"),
                    tags=("hud",),
                )
                if ctrl.label:
                    self.canvas.create_text(
                        cx,
                        cy + r + 11,
                        text=ctrl.label,
                        fill=theme.TEXT_MUTED,
                        font=("Segoe UI", 9),
                        tags=("hud",),
                    )

            if self._edit_mode:
                bx, by = self._delete_badge_pos(ctrl, vw)
                self.canvas.create_oval(
                    bx - 8,
                    by - 8,
                    bx + 8,
                    by + 8,
                    fill="#DC2626",
                    outline="#FFFFFF",
                    width=1.5,
                    tags=("hud",),
                )
                self.canvas.create_text(
                    bx,
                    by,
                    text="×",
                    fill="#FFFFFF",
                    font=("Segoe UI", 10, "bold"),
                    tags=("hud",),
                )

    def _draw_live_touches(self) -> None:
        for t in self._live_touches:
            tx, ty = self._norm_to_canvas(t.x, t.y)
            r = 12
            self.canvas.create_oval(
                tx - r,
                ty - r,
                tx + r,
                ty + r,
                outline=theme.ACCENT_GREEN,
                width=2.5,
                fill="#00FF99",
                stipple="gray25",
                tags=("touches",),
            )
            self.canvas.create_text(
                tx,
                ty - 18,
                text=f"F{t.finger_id}",
                fill=theme.ACCENT_GREEN,
                font=("Consolas", 9, "bold"),
                tags=("touches",),
            )
