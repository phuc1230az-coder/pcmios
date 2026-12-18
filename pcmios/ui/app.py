"""Main PCMIOS desktop application window and async device coordinator."""

from __future__ import annotations

import asyncio
import contextlib
import ctypes
import logging
import sys
import threading
import time
import tkinter as tk
import uuid
from pathlib import Path
from typing import Any, Coroutine, Optional

import customtkinter as ctk

logger = logging.getLogger(__name__)

from pcmios.input_backends import (
    CoreDeviceHIDBackend,
    SimulatorTouchBackend,
    TouchBackend,
    TouchBackendKind,
    TouchEngine,
    WDAUSBBackend,
)
from pcmios.mapper import InputMapperEngine, normalize_tk_key
from pcmios.models import ControlKind, DeviceSummary, KeymapControl, KeymapProfile, compute_touch_rotation
from pcmios.profiles import ProfileStore
from pcmios.ui import theme
from pcmios.ui.sidebar import ControlsSidebar
from pcmios.ui.viewport import MirrorViewport
from pcmios.video import VideoBackendKind, VideoManager, discover_devices
from pcmios.video.quicktime_usb import find_apple_usb_devices


class _AsyncRunner:
    """Dedicated background asyncio event loop thread for USB & CoreDevice I/O."""

    def __init__(self) -> None:
        self.loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._run, name="pcmios-async", daemon=True)
        self._thread.start()

    def _run(self) -> None:
        asyncio.set_event_loop(self.loop)
        self.loop.run_forever()

    def submit(self, coro: Coroutine[Any, Any, Any]) -> asyncio.Future[Any]:
        fut = asyncio.run_coroutine_threadsafe(coro, self.loop)

        def _log_exc(f: asyncio.Future[Any]) -> None:
            if f.cancelled():
                return
            exc = f.exception()
            if exc is not None:
                logger.error("Async background task failed", exc_info=exc)

        fut.add_done_callback(_log_exc)
        return fut

    def stop(self) -> None:
        if self.loop.is_running():
            self.loop.call_soon_threadsafe(self.loop.stop)
        self._thread.join(timeout=2.0)


class PCMIOSApp(ctk.CTk):
    """MSI App Player-style iPhone USB Mirror + Key/Mouse X-Y Mapper."""

    def __init__(self, workspace_dir: Optional[Path] = None) -> None:
        super().__init__()
        ctk.set_appearance_mode("dark")
        ctk.set_default_color_theme("dark-blue")

        self.title("PCMIOS - iPhone USB Mirror & Key/Mouse Mapper")
        self.geometry("1280x780")
        self.minsize(980, 640)
        self.configure(fg_color=theme.BG_DARK)

        root_dir = Path(workspace_dir or Path.cwd())
        self.profile_store = ProfileStore(root_dir / "profiles")
        self.profile: KeymapProfile = self.profile_store.load(self.profile_store.list_names()[0])

        self._async = _AsyncRunner()
        self.video_mgr = VideoManager()
        self._touch_backend: TouchBackend = SimulatorTouchBackend()
        self.touch_engine = TouchEngine(on_visual_update=self._on_visual_touches)
        self.touch_engine.set_backend(self._touch_backend)
        self.touch_engine.set_rotation(self.profile.rotation_deg)

        self.mapper = InputMapperEngine(
            self.touch_engine,
            self.profile,
            on_aim_lock_changed=self._on_aim_lock_changed,
            schedule_coro=self._schedule_bg,
        )

        self._devices: list[DeviceSummary] = []
        self._connected = False
        self._edit_mode = False
        self._rebind_target: Optional[str] = None
        self._temp_bind_ctrl_id: Optional[str] = None
        self._visual_touches_pending: list[Any] = []
        self._last_render_ts = 0.0
        self._video_is_landscape = True
        self._last_effective_touch_rot = -1
        self._win32_vk_down: dict[int, bool] = {}
        self._win32_injected_keys: set[str] = set()

        self._build_top_bar()
        self._build_body()
        self._build_status_bar()

        self.mapper.set_viewport_center_provider(self.viewport.get_screen_center)
        self.sidebar.sync_from_profile(self.profile, self.profile_store.list_names())

        self.bind_all("<KeyPress>", self._on_key_press, add="+")
        self.bind_all("<KeyRelease>", self._on_key_release, add="+")
        self.bind_all("<ButtonPress-2>", lambda _e: self._on_global_mouse_rebind("MouseMiddle"), add="+")
        self.bind_all("<ButtonPress-3>", lambda _e: self._on_global_mouse_rebind("MouseRight"), add="+")
        self.bind_all("<ButtonPress-4>", lambda _e: self._on_global_mouse_rebind("Mouse4"), add="+")
        self.bind_all("<ButtonPress-5>", lambda _e: self._on_global_mouse_rebind("Mouse5"), add="+")
        self.bind("<FocusOut>", self._on_focus_out)
        self.protocol("WM_DELETE_WINDOW", self._on_close)

        # Start in Demo preview mode, then auto-connect as soon as an iPhone is discovered
        logger.info("PCMIOSApp initialized, starting demo + device scan")
        self._auto_connect_pending = True
        self._async.submit(self._start_demo_initial())
        self._refresh_devices(auto_connect=True)
        self.after(8, self._tick_loop)

    def _schedule_bg(self, coro: Any) -> None:
        if asyncio.iscoroutine(coro):
            self._async.submit(coro)

    async def _start_demo_initial(self) -> None:
        await self._touch_backend.connect()
        await self.video_mgr.start(VideoBackendKind.DEMO)

    # ------------------------------------------------------------------
    # Layout builders
    # ------------------------------------------------------------------
    def _build_top_bar(self) -> None:
        bar = ctk.CTkFrame(self, fg_color=theme.BG_PANEL, height=50, corner_radius=0)
        bar.pack(fill="x", side="top")

        ctk.CTkLabel(
            bar,
            text="PCMIOS",
            font=("Segoe UI", 16, "bold"),
            text_color=theme.ACCENT_CYAN,
        ).pack(side="left", padx=(14, 10), pady=8)

        self.device_var = tk.StringVar(value="Demo / Chua chon")
        self.device_menu = ctk.CTkOptionMenu(
            bar,
            variable=self.device_var,
            values=["Demo / Chua chon"],
            width=210,
            fg_color=theme.BG_CARD,
        )
        self.device_menu.pack(side="left", padx=4)

        ctk.CTkButton(
            bar,
            text="Tim USB",
            width=72,
            height=28,
            fg_color=theme.BG_CARD_ALT,
            command=self._refresh_devices,
        ).pack(side="left", padx=4)

        self.video_mode_var = tk.StringVar(value="Auto")
        ctk.CTkOptionMenu(
            bar,
            variable=self.video_mode_var,
            values=["Auto", "AirPlay 60FPS", "QuickTime USB", "CoreDevice HEVC", "DVT/Capture USB", "Demo"],
            width=148,
            fg_color=theme.BG_CARD,
        ).pack(side="left", padx=4)

        self.touch_mode_var = tk.StringVar(value="Auto")
        ctk.CTkOptionMenu(
            bar,
            variable=self.touch_mode_var,
            values=["Auto", "CoreDevice HID", "WDA USB", "Simulator"],
            width=132,
            fg_color=theme.BG_CARD,
        ).pack(side="left", padx=4)

        self.btn_connect = ctk.CTkButton(
            bar,
            text="Ket noi",
            width=86,
            height=28,
            fg_color=theme.ACCENT_GREEN,
            command=self._toggle_connect,
        )
        self.btn_connect.pack(side="left", padx=6)

        # Right side HUD & Aim controls
        self.aim_pill = ctk.CTkButton(
            bar,
            text="Aim: MO (F1)",
            width=120,
            height=28,
            fg_color=theme.BG_CARD_ALT,
            command=self.mapper.toggle_aim_lock,
        )
        self.aim_pill.pack(side="right", padx=(4, 12))

        self.edit_switch_var = tk.BooleanVar(value=False)
        ctk.CTkSwitch(
            bar,
            text="Chinh / Gan phim",
            variable=self.edit_switch_var,
            command=self._on_edit_toggled,
            progress_color=theme.ACCENT_AMBER,
        ).pack(side="right", padx=8)

        self.opacity_slider = ctk.CTkSlider(
            bar,
            from_=0.0,
            to=1.0,
            width=88,
            command=self._on_opacity_changed,
        )
        self.opacity_slider.set(self.profile.overlay_opacity)
        self.opacity_slider.pack(side="right", padx=4)
        ctk.CTkLabel(bar, text="HUD:", font=theme.FONT_SMALL, text_color=theme.TEXT_MUTED).pack(side="right")

    def _build_body(self) -> None:
        body = ctk.CTkFrame(self, fg_color="transparent")
        body.pack(fill="both", expand=True, padx=8, pady=8)

        self.viewport = MirrorViewport(
            body,
            self.mapper,
            on_control_selected=self.sidebar_select_cb,
            on_profile_changed=self._on_viewport_edited,
            on_quick_bind_request=self._on_quick_bind_request,
            on_capture_mouse_bind=self._capture_mouse_bind,
            on_delete_control=self._delete_control,
        )
        self.viewport.pack(side="left", fill="both", expand=True, padx=(0, 8))

        self.sidebar = ControlsSidebar(
            body,
            on_profile_select=self._select_profile,
            on_profile_save=self._save_profile,
            on_profile_new=self._new_profile,
            on_profile_delete=self._delete_profile,
            on_add_control=self._add_control,
            on_delete_control=self._delete_control,
            on_sens_changed=self._update_sensitivity,
            on_rebind_request=self._start_rebind,
            on_hw_button=self._press_hw_button,
            on_send_text=self._send_text_to_device,
            on_rotate_toggle=self._toggle_rotation,
            on_touch_rotate_toggle=self._toggle_touch_rotation,
            on_open_diagnostics=self._open_diagnostics,
        )
        self.sidebar.pack(side="right", fill="y")

    def _build_status_bar(self) -> None:
        bar = ctk.CTkFrame(self, fg_color=theme.BG_PANEL, height=28, corner_radius=0)
        bar.pack(fill="x", side="bottom")
        self.lbl_video_status = ctk.CTkLabel(
            bar, text="Video: Demo", font=theme.FONT_SMALL, text_color=theme.TEXT_MUTED, anchor="w"
        )
        self.lbl_video_status.pack(side="left", padx=12)
        self.lbl_touch_status = ctk.CTkLabel(
            bar, text="Touch: Simulator", font=theme.FONT_SMALL, text_color=theme.TEXT_MUTED, anchor="w"
        )
        self.lbl_touch_status.pack(side="left", padx=16)
        self.lbl_fps = ctk.CTkLabel(
            bar, text="0 FPS", font=theme.FONT_MONO, text_color=theme.ACCENT_CYAN, anchor="e"
        )
        self.lbl_fps.pack(side="right", padx=12)

    # ------------------------------------------------------------------
    # Device discovery & connection
    # ------------------------------------------------------------------
    def _refresh_devices(self, *, auto_connect: bool = False) -> None:
        async def _scan() -> list[DeviceSummary]:
            return await discover_devices()

        fut = self._async.submit(_scan())

        def _done() -> None:
            if not fut.done():
                self.after(60, _done)
                return
            try:
                self._devices = fut.result()
            except Exception as exc:
                logger.exception("Device discovery failed: %s", exc)
                self._devices = []
            logger.info("Discovered %d device(s): %s", len(self._devices), self._devices)
            labels = [
                f"{d.name} ({d.connection_type}, iOS {d.ios_version}) [{d.udid[:8]}]"
                for d in self._devices
            ]
            if not labels:
                labels = ["Khong thay iPhone (Demo)"]
            self.device_menu.configure(values=labels)
            self.device_var.set(labels[0])
            if auto_connect and self._devices and not self._connected:
                self._toggle_connect()

        self.after(60, _done)

    def _selected_device(self) -> Optional[DeviceSummary]:
        val = self.device_var.get()
        for d in self._devices:
            if f"[{d.udid[:8]}]" in val:
                return d
        return None

    def _toggle_connect(self) -> None:
        if self._connected:
            self._connected = False
            self.btn_connect.configure(text="Ket noi", fg_color=theme.ACCENT_GREEN)
            self._async.submit(self._disconnect_all())
        else:
            self._connected = True
            self.btn_connect.configure(text="Ngat", fg_color=theme.ACCENT_CRIMSON)
            dev = self._selected_device()
            vmode = self.video_mode_var.get()
            tmode = self.touch_mode_var.get()
            self._async.submit(self._connect_all(dev, vmode, tmode))

    async def _disconnect_all(self) -> None:
        self.mapper.set_aim_locked(False)
        self.mapper.release_all()
        await self._touch_backend.disconnect()
        await self.video_mgr.stop()
        sim = SimulatorTouchBackend()
        await sim.connect()
        self._touch_backend = sim
        self.touch_engine.set_backend(sim)
        await self.video_mgr.start(VideoBackendKind.DEMO)
        self._sync_touch_rotation()

    async def _connect_all(self, dev: Optional[DeviceSummary], vmode_label: str, tmode_label: str) -> None:
        vmap = {
            "Auto": VideoBackendKind.AUTO,
            "AirPlay 60FPS": VideoBackendKind.AIRPLAY,
            "QuickTime USB": VideoBackendKind.QUICKTIME_USB,
            "CoreDevice HEVC": VideoBackendKind.COREDEVICE_STREAM,
            "DVT/Capture USB": VideoBackendKind.SCREENCAPTURE_USB,
            "Demo": VideoBackendKind.DEMO,
        }
        tmap = {
            "Auto": TouchBackendKind.AUTO,
            "CoreDevice HID": TouchBackendKind.COREDEVICE_HID,
            "WDA USB": TouchBackendKind.WDA_USB,
            "Simulator": TouchBackendKind.SIMULATOR,
        }
        vkind = vmap.get(vmode_label, VideoBackendKind.AUTO)
        tkind = tmap.get(tmode_label, TouchBackendKind.AUTO)

        logger.info("Connecting: dev=%s vmode=%s tmode=%s", dev, vmode_label, tmode_label)
        udid = dev.udid if dev else None
        ios_ver = dev.ios_version if dev else ""

        await self._touch_backend.disconnect()
        backend_v = await self.video_mgr.start(vkind, udid=udid, ios_version=ios_ver)
        logger.info("VideoManager started kind=%s", self.video_mgr.stats.backend)

        # Give CoreDevice video tunnel enough time to establish so touch shares the SAME RSD
        if vkind in (VideoBackendKind.AUTO, VideoBackendKind.COREDEVICE_STREAM, VideoBackendKind.SCREENCAPTURE_USB):
            for _ in range(150):
                if self.video_mgr.active_rsd is not None or self.video_mgr.stats.state == "error":
                    break
                await asyncio.sleep(0.1)

        chosen_t = tkind
        if chosen_t == TouchBackendKind.AUTO:
            if not udid:
                chosen_t = TouchBackendKind.SIMULATOR
            else:
                # Prefer CoreDevice HID on iOS 27+, otherwise probe WDA USB first and fall back
                major = 0
                with contextlib.suppress(Exception):
                    major = int(ios_ver.split(".")[0])
                if major >= 27:
                    chosen_t = TouchBackendKind.COREDEVICE_HID
                else:
                    wda = WDAUSBBackend()
                    await wda.connect(udid=udid)
                    if wda.status.connected:
                        self._touch_backend = wda
                        self.touch_engine.set_backend(wda)
                        return
                    chosen_t = TouchBackendKind.COREDEVICE_HID

        if chosen_t == TouchBackendKind.COREDEVICE_HID:
            tb: TouchBackend = CoreDeviceHIDBackend()
        elif chosen_t == TouchBackendKind.WDA_USB:
            tb = WDAUSBBackend()
        else:
            tb = SimulatorTouchBackend()

        stream_active = bool(getattr(backend_v, "stream_ready", False))
        shared_rsd = self.video_mgr.active_rsd
        if chosen_t == TouchBackendKind.COREDEVICE_HID and shared_rsd is None and self.video_mgr.stats.state == "error":
            tb = SimulatorTouchBackend()
        await tb.connect(udid=udid, rsd=shared_rsd, stream_active=stream_active)
        self._touch_backend = tb
        self.touch_engine.set_backend(tb)
        self._sync_touch_rotation()

    # ------------------------------------------------------------------
    # Keymapping & UI callbacks
    # ------------------------------------------------------------------
    def sidebar_select_cb(self, ctrl: Optional[KeymapControl]) -> None:
        self.sidebar.set_selected_control(ctrl)

    def _on_viewport_edited(self) -> None:
        sel = self.viewport.selected_control_id
        if sel:
            for c in self.profile.controls:
                if c.id == sel:
                    self.sidebar.set_selected_control(c)
                    break

    def _on_edit_toggled(self) -> None:
        self._edit_mode = bool(self.edit_switch_var.get())
        if not self._edit_mode:
            self._cancel_rebind()
            self.profile_store.save(self.profile)
        self.mapper.set_edit_mode(self._edit_mode)
        self.viewport.set_edit_mode(self._edit_mode)

    def _on_opacity_changed(self, value: float) -> None:
        self.profile.overlay_opacity = float(value)

    def _on_aim_lock_changed(self, locked: bool) -> None:
        if locked:
            self.aim_pill.configure(
                text=f"Aim: KHOA ({self.profile.aim_lock_key})",
                fg_color=theme.ACCENT_GREEN,
            )
        else:
            self.aim_pill.configure(
                text=f"Aim: MO ({self.profile.aim_lock_key})",
                fg_color=theme.BG_CARD_ALT,
            )

    def _on_visual_touches(self, touches: list[Any]) -> None:
        self._visual_touches_pending = list(touches)

    def _select_profile(self, name: str) -> None:
        self.profile = self.profile_store.load(name)
        self.mapper.set_profile(self.profile)
        self.opacity_slider.set(self.profile.overlay_opacity)
        self.sidebar.sync_from_profile(self.profile, self.profile_store.list_names())
        self._sync_touch_rotation()
        self._on_aim_lock_changed(self.mapper.aim_locked)

    def _save_profile(self) -> None:
        self.profile_store.save(self.profile)
        self.sidebar.sync_from_profile(self.profile, self.profile_store.list_names())

    def _new_profile(self, name: str) -> None:
        new_prof = KeymapProfile.from_dict(self.profile.to_dict())
        new_prof.name = name
        self.profile_store.save(new_prof)
        self._select_profile(name)

    def _delete_profile(self) -> None:
        names = self.profile_store.list_names()
        if len(names) <= 1:
            return
        self.profile_store.delete(self.profile.name)
        remaining = self.profile_store.list_names()
        self._select_profile(remaining[0])

    def _add_control(self, kind: ControlKind) -> None:
        cid = f"{kind.value}_{uuid.uuid4().hex[:5]}"
        if kind == ControlKind.DPAD:
            ctrl = KeymapControl(id=cid, kind=kind, x=0.20, y=0.72, label="Move", radius=0.09)
        elif kind == ControlKind.AIM:
            ctrl = KeymapControl(
                id=cid,
                kind=kind,
                x=0.68,
                y=0.48,
                label="Aim X/Y",
                key=self.profile.aim_lock_key,
                sens_x=float(self.sidebar.slider_sx.get()),
                sens_y=float(self.sidebar.slider_sy.get()),
            )
        elif kind == ControlKind.FIRE:
            ctrl = KeymapControl(id=cid, kind=kind, x=0.86, y=0.74, label="Fire", key="MouseLeft")
        elif kind == ControlKind.SWIPE:
            ctrl = KeymapControl(id=cid, kind=kind, x=0.50, y=0.65, x2=0.50, y2=0.30, label="Swipe", key="V")
        else:
            ctrl = KeymapControl(id=cid, kind=kind, x=0.55, y=0.60, label="Tap", key="E")

        self.profile.controls.append(ctrl)
        if not self._edit_mode:
            self.edit_switch_var.set(True)
            self._on_edit_toggled()
        self.viewport.set_selected_control(ctrl.id)
        self.sidebar.sync_from_profile(self.profile, self.profile_store.list_names())

    def _delete_control(self, ctrl_id: str) -> None:
        self._rebind_target = None
        self._temp_bind_ctrl_id = None
        self.viewport.set_awaiting_bind(None)
        self.profile.controls = [c for c in self.profile.controls if c.id != ctrl_id]
        self.viewport.set_selected_control(None)
        self.sidebar.sync_from_profile(self.profile, self.profile_store.list_names())
        self.profile_store.save(self.profile)

    def _update_sensitivity(self, sx: float, sy: float, sm: float, inv_y: bool, recenter: float) -> None:
        aim = self.profile.get_aim_control()
        if aim is None:
            aim = KeymapControl(id="aim_xy", kind=ControlKind.AIM, x=0.68, y=0.48, label="Aim X/Y")
            self.profile.controls.append(aim)
        aim.sens_x = sx
        aim.sens_y = sy
        aim.smoothing = sm
        aim.invert_y = inv_y
        aim.recenter_radius = recenter

    def _on_quick_bind_request(self, vx: float, vy: float, hit_ctrl: Optional[KeymapControl]) -> None:
        """1-click key/mouse binding: click empty space to place Tap, or click existing control to rebind."""
        self._cancel_rebind()
        if hit_ctrl is None:
            cid = f"tap_{uuid.uuid4().hex[:5]}"
            ctrl = KeymapControl(id=cid, kind=ControlKind.TAP, x=vx, y=vy, label="", key="?")
            self.profile.controls.append(ctrl)
            self._temp_bind_ctrl_id = cid
            self.viewport.set_selected_control(cid)
            self.sidebar.sync_from_profile(self.profile, self.profile_store.list_names())
            self._start_rebind("selected")
            self.viewport.set_awaiting_bind(cid)
        elif hit_ctrl.kind == ControlKind.AIM:
            self._start_rebind("aim_lock_key")
            self.viewport.set_awaiting_bind(hit_ctrl.id)
        elif hit_ctrl.kind != ControlKind.DPAD:
            self._start_rebind("selected")
            self.viewport.set_awaiting_bind(hit_ctrl.id)

    def _capture_mouse_bind(self, btn_name: str) -> bool:
        if self._rebind_target is not None:
            self._finish_rebind(btn_name)
            return True
        return False

    def _cancel_rebind(self) -> None:
        self._rebind_target = None
        self.viewport.set_awaiting_bind(None)
        if self._temp_bind_ctrl_id is not None:
            tid = self._temp_bind_ctrl_id
            self._temp_bind_ctrl_id = None
            before = len(self.profile.controls)
            self.profile.controls = [c for c in self.profile.controls if not (c.id == tid and c.key == "?")]
            if len(self.profile.controls) != before:
                self.viewport.set_selected_control(None)
        self.sidebar.sync_from_profile(self.profile, self.profile_store.list_names())

    def _start_rebind(self, target: str) -> None:
        self._rebind_target = target
        self._snapshot_win32_vks()
        if target == "aim_lock_key":
            self.sidebar.btn_lock_key.configure(text="Nhan phim bat ky...")
            aim = self.profile.get_aim_control()
            self.viewport.set_awaiting_bind(aim.id if aim is not None else None)
        else:
            self.sidebar.btn_rebind_sel.configure(text="Nhan phim / chuot...")
            self.viewport.set_awaiting_bind(self.viewport.selected_control_id)

    def _finish_rebind(self, key_name: str) -> None:
        target = self._rebind_target
        self._rebind_target = None
        self._temp_bind_ctrl_id = None
        self.viewport.set_awaiting_bind(None)
        if not target or not key_name:
            return
        if target == "aim_lock_key":
            self.profile.aim_lock_key = key_name
            self._on_aim_lock_changed(self.mapper.aim_locked)
        elif target == "selected" and self.viewport.selected_control_id:
            for c in self.profile.controls:
                if c.id == self.viewport.selected_control_id:
                    c.key = key_name
                    self.sidebar.set_selected_control(c)
                    break
        self.sidebar.sync_from_profile(self.profile, self.profile_store.list_names())
        self.profile_store.save(self.profile)

    def _press_hw_button(self, name: str) -> None:
        self._async.submit(self._touch_backend.press_button(name))

    def _send_text_to_device(self, text: str) -> None:
        self._async.submit(self._touch_backend.send_text(text))

    def _sync_touch_rotation(self) -> None:
        eff = compute_touch_rotation(
            self.profile.rotation_deg,
            self._video_is_landscape,
            bool(getattr(self._touch_backend, "requires_portrait_coords", False)),
            self.profile.touch_rotation_mode,
        )
        if eff != self._last_effective_touch_rot:
            self._last_effective_touch_rot = eff
            self.touch_engine.set_rotation(eff)

    def _toggle_rotation(self) -> None:
        self.profile.rotation_deg = (self.profile.rotation_deg + 90) % 360
        self._sync_touch_rotation()
        self.sidebar.btn_rotate.configure(text=f"Xoay man: {self.profile.rotation_deg}°")

    def _toggle_touch_rotation(self) -> None:
        order = ["auto", "270", "90", "0", "180"]
        cur = self.profile.touch_rotation_mode
        idx = order.index(cur) if cur in order else 0
        nxt = order[(idx + 1) % len(order)]
        self.profile.touch_rotation_mode = nxt
        self._sync_touch_rotation()
        lbl = "Auto (270° ngang)" if nxt == "auto" else f"{nxt}°"
        self.sidebar.btn_touch_rotate.configure(text=f"Truc cam ung: {lbl}")

    # ------------------------------------------------------------------
    # Keyboard & loop
    # ------------------------------------------------------------------
    def _focused_is_entry(self) -> bool:
        w = self.focus_get()
        if w is None:
            return False
        return isinstance(w, (tk.Entry, tk.Text))

    def _on_key_press(self, event: tk.Event[tk.Misc]) -> Optional[str]:
        if self._rebind_target is not None:
            if event.keysym == "Escape":
                self._cancel_rebind()
            elif event.keysym in ("Delete", "KP_Delete") and self.viewport.selected_control_id and self._rebind_target == "selected":
                self._delete_control(self.viewport.selected_control_id)
            else:
                self._finish_rebind(normalize_tk_key(event.keysym))
            return "break"
        if self._focused_is_entry():
            return None
        if self._edit_mode and event.keysym in ("Delete", "KP_Delete", "BackSpace") and self.viewport.selected_control_id:
            self._delete_control(self.viewport.selected_control_id)
            return "break"
        self.mapper.on_key_down(event.keysym)
        return None

    def _on_global_mouse_rebind(self, btn_name: str) -> Optional[str]:
        if self._rebind_target is not None:
            self._finish_rebind(btn_name)
            return "break"
        return None

    def _on_key_release(self, event: tk.Event[tk.Misc]) -> None:
        if self._focused_is_entry():
            return
        self.mapper.on_key_up(event.keysym)

    def _on_focus_out(self, _event: tk.Event[tk.Misc]) -> None:
        # Always unlock cursor if user Alt-Tabs away
        if self.mapper.aim_locked:
            self.mapper.set_aim_locked(False)
        self.mapper.release_all()

    _WIN32_POLL_VKS = (
        (0xA0, "Shift_L"),
        (0xA1, "Shift_R"),
        (0xA2, "Ctrl_L"),
        (0xA3, "Ctrl_R"),
        (0xA4, "Alt_L"),
        (0xA5, "Alt_R"),
        (0x05, "Mouse4"),
        (0x06, "Mouse5"),
    )

    def _snapshot_win32_vks(self) -> None:
        if sys.platform != "win32":
            return
        u32 = ctypes.windll.user32
        self._win32_vk_down = {vk: bool(u32.GetAsyncKeyState(vk) & 0x8000) for vk, _ in self._WIN32_POLL_VKS}

    def _poll_win32_special_keys(self) -> None:
        """Win32 fallback so Shift/Ctrl/Alt/Mouse4/5 bind & sprint reliably even under Vietnamese IME."""
        if sys.platform != "win32":
            return
        u32 = ctypes.windll.user32
        if self._rebind_target is not None:
            for vk, name in self._WIN32_POLL_VKS:
                down = bool(u32.GetAsyncKeyState(vk) & 0x8000)
                was = self._win32_vk_down.get(vk, False)
                self._win32_vk_down[vk] = down
                if down and not was:
                    self._finish_rebind(name)
                    return
            return

        if self._edit_mode or self._focused_is_entry():
            return
        if self.focus_displayof() is None:
            return
        for vk, name in self._WIN32_POLL_VKS:
            if name in ("Alt_L", "Alt_R"):
                continue  # keep Alt_L managed cleanly by Tkinter free-cursor hold
            down = bool(u32.GetAsyncKeyState(vk) & 0x8000)
            was = self._win32_vk_down.get(vk, False)
            self._win32_vk_down[vk] = down
            if down and not was:
                if name.startswith("Mouse"):
                    self.mapper.on_mouse_button(name, True, 0.5, 0.5)
                elif name not in self.mapper._pressed_keys:
                    self.mapper.on_key_down(name)
                    self._win32_injected_keys.add(name)
            elif not down and was:
                if name.startswith("Mouse"):
                    self.mapper.on_mouse_button(name, False, 0.5, 0.5)
                elif name in self._win32_injected_keys:
                    self._win32_injected_keys.discard(name)
                    self.mapper.on_key_up(name)

    def _tick_loop(self) -> None:
        try:
            self._poll_win32_special_keys()
            self.mapper.tick()
            self.viewport.set_live_touches(self._visual_touches_pending)

            vstats = self.video_mgr.stats
            tstatus = self._touch_backend.status
            frame = self.video_mgr.latest_frame()

            if frame is not None:
                dw, dh = (frame.height, frame.width) if self.profile.rotation_deg in (90, 270) else (frame.width, frame.height)
                self._video_is_landscape = dw > dh
                self._sync_touch_rotation()

            self.viewport.render(
                frame.image if frame is not None else None,
                self.profile,
                placeholder_text=(vstats.error or vstats.message) if vstats.state in ("connecting", "error") else None,
            )

            vtext = f"Video: {vstats.message or vstats.backend}"
            if vstats.error:
                vtext = f"Video LOI: {vstats.error[:70]}"
            self.lbl_video_status.configure(
                text=vtext,
                text_color=theme.ACCENT_CRIMSON if vstats.state == "error" else theme.TEXT_MUTED,
            )
            self.lbl_touch_status.configure(
                text=f"Touch: {tstatus.message[:72]}",
                text_color=theme.ACCENT_GREEN if tstatus.authenticated else theme.ACCENT_AMBER,
            )
            self.lbl_fps.configure(text=f"{vstats.fps:.0f} FPS")
        finally:
            self.after(8, self._tick_loop)

    def _open_diagnostics(self) -> None:
        win = ctk.CTkToplevel(self)
        win.title("Kiem tra USB & Driver PCMIOS")
        win.geometry("620x420")
        win.configure(fg_color=theme.BG_DARK)

        box = ctk.CTkTextbox(win, font=("Consolas", 11), fg_color=theme.BG_PANEL)
        box.pack(fill="both", expand=True, padx=12, pady=12)

        qt_devs = find_apple_usb_devices()
        lines = [
            "=== KIEM TRA THONG SO KET NOI PCMIOS ===",
            f"1) Thiet bi usbmux / CoreDevice tim thay: {len(self._devices)}",
        ]
        for d in self._devices:
            lines.append(f"   - {d.name} ({d.product_type}) | iOS {d.ios_version} | {d.connection_type} | {d.udid}")
        lines.append(f"2) Thiet bi Apple qua libusb (QuickTime USB): {len(qt_devs)}")
        for q in qt_devs:
            lines.append(f"   - PID=0x{q['pid']:04X} | CMIO_0x2A={q['has_qt_config']} | serial={q['serial']}")
        lines.extend(
            [
                "",
                "=== HUONG DAN XUAT MAN HINH QUA CAP USB ===",
                "- QuickTime USB (60 FPS, iOS 11-26+): Can cai driver libusb-win32 / WinUSB cho",
                "  interface QuickTime/CMIO cua iPhone bang Zadig (hoac UsbDk / libusb filter).",
                "- CoreDevice ScreenCapture: Chay ngay tren driver Apple (iTunes/3uTools) khong can Zadig,",
                "  phu hop test tren iOS 17-26.1.",
                "- CoreDevice HEVC (60 FPS khong can Zadig): Apple ho tro tu iOS 27.0 tro len.",
                "",
                "=== HUONG DAN DIEU KHIEN PHIM / CHUOT X-Y ===",
                "- iOS 27+: Ho tro da diem 5 ngon native qua CoreDevice HID (UniversalHIDService).",
                "- iOS 15-26.x: Apple chan startmediastream (code 9021) nen can chay WebDriverAgent (WDA)",
                "  tren iPhone (port 8100 qua cap USB) de nhan cam ung da diem WASD + Aim X/Y + Fire.",
                "- Simulator: Luon san sang de test map phim & do nhay X/Y ngay tren PC.",
            ]
        )
        box.insert("1.0", "\n".join(lines))
        box.configure(state="disabled")

    def _on_close(self) -> None:
        self.mapper.set_aim_locked(False)
        self.mapper.release_all()
        with contextlib.suppress(Exception):
            fut = self._async.submit(self._disconnect_all())
            fut.result(timeout=1.5)
        self._async.stop()
        self.destroy()
