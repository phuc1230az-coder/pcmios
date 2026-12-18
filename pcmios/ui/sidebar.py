"""MSI App Player-style right sidebar: X/Y sensitivity, control palette, profiles, hardware keys."""

from __future__ import annotations

import tkinter as tk
from typing import Callable, Optional

import customtkinter as ctk

from pcmios.models import ControlKind, KeymapControl, KeymapProfile
from pcmios.ui import theme


class ControlsSidebar(ctk.CTkScrollableFrame):
    """Right-side controls panel for X/Y sensitivity, keymap editor, profiles, and iOS buttons."""

    def __init__(
        self,
        master: ctk.CTkBaseClass,
        *,
        on_profile_select: Callable[[str], None],
        on_profile_save: Callable[[], None],
        on_profile_new: Callable[[str], None],
        on_profile_delete: Callable[[], None],
        on_add_control: Callable[[ControlKind], None],
        on_delete_control: Callable[[str], None],
        on_sens_changed: Callable[[float, float, float, bool, float], None],
        on_rebind_request: Callable[[str], None],
        on_hw_button: Callable[[str], None],
        on_send_text: Callable[[str], None],
        on_rotate_toggle: Callable[[], None],
        on_touch_rotate_toggle: Callable[[], None],
        on_open_diagnostics: Callable[[], None],
    ) -> None:
        super().__init__(master, width=310, fg_color=theme.BG_PANEL, corner_radius=8)
        self._on_profile_select = on_profile_select
        self._on_profile_save = on_profile_save
        self._on_profile_new = on_profile_new
        self._on_profile_delete = on_profile_delete
        self._on_add_control = on_add_control
        self._on_delete_control = on_delete_control
        self._on_sens_changed = on_sens_changed
        self._on_rebind_request = on_rebind_request
        self._on_hw_button = on_hw_button
        self._on_send_text = on_send_text
        self._on_rotate_toggle = on_rotate_toggle
        self._on_touch_rotate_toggle = on_touch_rotate_toggle
        self._on_open_diagnostics = on_open_diagnostics

        self._selected_ctrl: Optional[KeymapControl] = None
        self._suppress_callbacks = False

        self._build_profile_card()
        self._build_aim_xy_card()
        self._build_palette_card()
        self._build_inspector_card()
        self._build_ios_actions_card()

    def _card(self, title: str) -> ctk.CTkFrame:
        frame = ctk.CTkFrame(self, fg_color=theme.BG_CARD, corner_radius=8, border_width=1, border_color=theme.BORDER)
        frame.pack(fill="x", padx=6, pady=(0, 8))
        ctk.CTkLabel(
            frame,
            text=title,
            font=theme.FONT_TITLE,
            text_color=theme.ACCENT_CYAN,
            anchor="w",
        ).pack(fill="x", padx=10, pady=(8, 4))
        return frame

    def _build_profile_card(self) -> None:
        card = self._card("PROFILE GAME / MAP PHIM")
        self.profile_var = tk.StringVar(value="")
        self.profile_menu = ctk.CTkOptionMenu(
            card,
            variable=self.profile_var,
            values=["Default"],
            command=self._on_profile_select,
            fg_color=theme.BG_CARD_ALT,
            button_color=theme.BORDER,
        )
        self.profile_menu.pack(fill="x", padx=10, pady=(2, 6))

        row = ctk.CTkFrame(card, fg_color="transparent")
        row.pack(fill="x", padx=10, pady=(0, 8))
        ctk.CTkButton(row, text="Luu", width=72, height=28, fg_color=theme.ACCENT_GREEN, command=self._on_profile_save).pack(
            side="left", padx=(0, 4)
        )
        ctk.CTkButton(row, text="Tao moi", width=86, height=28, fg_color=theme.BG_CARD_ALT, command=self._prompt_new_profile).pack(
            side="left", padx=4
        )
        ctk.CTkButton(row, text="Xoa", width=60, height=28, fg_color="#7F1D1D", command=self._on_profile_delete).pack(
            side="right"
        )

    def _build_aim_xy_card(self) -> None:
        card = self._card("CHUOT AIM & DO NHAY X / Y")

        # X Sensitivity
        row_x = ctk.CTkFrame(card, fg_color="transparent")
        row_x.pack(fill="x", padx=10, pady=(2, 0))
        ctk.CTkLabel(row_x, text="Nhay X (Ngang):", font=theme.FONT_LABEL).pack(side="left")
        self.lbl_sx = ctk.CTkLabel(row_x, text="1.20", font=theme.FONT_MONO, text_color=theme.ACCENT_CYAN)
        self.lbl_sx.pack(side="right")
        self.slider_sx = ctk.CTkSlider(
            card,
            from_=0.10,
            to=5.00,
            number_of_steps=98,
            command=lambda _v: self._emit_sens(),
            progress_color=theme.ACCENT_CYAN,
        )
        self.slider_sx.pack(fill="x", padx=10, pady=(2, 6))

        # Y Sensitivity
        row_y = ctk.CTkFrame(card, fg_color="transparent")
        row_y.pack(fill="x", padx=10, pady=(2, 0))
        ctk.CTkLabel(row_y, text="Nhay Y (Doc):", font=theme.FONT_LABEL).pack(side="left")
        self.lbl_sy = ctk.CTkLabel(row_y, text="0.95", font=theme.FONT_MONO, text_color=theme.ACCENT_CYAN)
        self.lbl_sy.pack(side="right")
        self.slider_sy = ctk.CTkSlider(
            card,
            from_=0.10,
            to=5.00,
            number_of_steps=98,
            command=lambda _v: self._emit_sens(),
            progress_color=theme.ACCENT_CYAN,
        )
        self.slider_sy.pack(fill="x", padx=10, pady=(2, 6))

        # Smoothing
        row_sm = ctk.CTkFrame(card, fg_color="transparent")
        row_sm.pack(fill="x", padx=10, pady=(2, 0))
        ctk.CTkLabel(row_sm, text="Do muot (Smoothing):", font=theme.FONT_SMALL, text_color=theme.TEXT_MUTED).pack(side="left")
        self.lbl_sm = ctk.CTkLabel(row_sm, text="0.12", font=theme.FONT_MONO, text_color=theme.TEXT_MUTED)
        self.lbl_sm.pack(side="right")
        self.slider_sm = ctk.CTkSlider(
            card,
            from_=0.0,
            to=0.75,
            number_of_steps=75,
            command=lambda _v: self._emit_sens(),
        )
        self.slider_sm.pack(fill="x", padx=10, pady=(2, 6))

        # Recenter radius
        row_rc = ctk.CTkFrame(card, fg_color="transparent")
        row_rc.pack(fill="x", padx=10, pady=(2, 0))
        ctk.CTkLabel(row_rc, text="Vung xoay 360 (Recenter):", font=theme.FONT_SMALL, text_color=theme.TEXT_MUTED).pack(side="left")
        self.lbl_rc = ctk.CTkLabel(row_rc, text="0.18", font=theme.FONT_MONO, text_color=theme.TEXT_MUTED)
        self.lbl_rc.pack(side="right")
        self.slider_rc = ctk.CTkSlider(
            card,
            from_=0.06,
            to=0.35,
            number_of_steps=58,
            command=lambda _v: self._emit_sens(),
        )
        self.slider_rc.pack(fill="x", padx=10, pady=(2, 6))

        opt_row = ctk.CTkFrame(card, fg_color="transparent")
        opt_row.pack(fill="x", padx=10, pady=(0, 8))
        self.invert_y_var = tk.BooleanVar(value=False)
        ctk.CTkSwitch(
            opt_row,
            text="Dao truc Y",
            variable=self.invert_y_var,
            command=self._emit_sens,
            font=theme.FONT_SMALL,
        ).pack(side="left")

        self.btn_lock_key = ctk.CTkButton(
            opt_row,
            text="Khoa chuot: F1",
            width=120,
            height=26,
            fg_color=theme.BG_CARD_ALT,
            command=lambda: self._on_rebind_request("aim_lock_key"),
        )
        self.btn_lock_key.pack(side="right")

    def _build_palette_card(self) -> None:
        card = self._card("THEM NUT AO (NHU MSI APP PLAYER)")
        grid = ctk.CTkFrame(card, fg_color="transparent")
        grid.pack(fill="x", padx=10, pady=(2, 8))
        buttons = [
            ("+ Phim Tap", ControlKind.TAP),
            ("+ Cum WASD", ControlKind.DPAD),
            ("+ Tam Aim X/Y", ControlKind.AIM),
            ("+ Nut Ban", ControlKind.FIRE),
            ("+ Vuot Swipe", ControlKind.SWIPE),
        ]
        for idx, (label, kind) in enumerate(buttons):
            r, c = divmod(idx, 2)
            ctk.CTkButton(
                grid,
                text=label,
                height=28,
                fg_color=theme.BG_CARD_ALT,
                hover_color=theme.BORDER,
                command=lambda k=kind: self._on_add_control(k),
            ).grid(row=r, column=c, sticky="ew", padx=3, pady=3)
        grid.columnconfigure(0, weight=1)
        grid.columnconfigure(1, weight=1)

    def _build_inspector_card(self) -> None:
        card = self._card("NUT DANG CHON (BAT 'CHINH PHIM')")
        self.lbl_sel = ctk.CTkLabel(card, text="Chua chon nut nao", font=theme.FONT_SMALL, text_color=theme.TEXT_MUTED)
        self.lbl_sel.pack(fill="x", padx=10, pady=(0, 6))

        row = ctk.CTkFrame(card, fg_color="transparent")
        row.pack(fill="x", padx=10, pady=(0, 6))
        self.btn_rebind_sel = ctk.CTkButton(
            row,
            text="Gan phim...",
            height=28,
            state="disabled",
            fg_color=theme.ACCENT_CYAN,
            text_color="#000000",
            command=lambda: self._on_rebind_request("selected"),
        )
        self.btn_rebind_sel.pack(side="left", fill="x", expand=True, padx=(0, 4))
        self.btn_del_sel = ctk.CTkButton(
            row,
            text="Xoa nut",
            width=80,
            height=28,
            state="disabled",
            fg_color="#7F1D1D",
            command=self._delete_selected,
        )
        self.btn_del_sel.pack(side="right")

        lbl_row = ctk.CTkFrame(card, fg_color="transparent")
        lbl_row.pack(fill="x", padx=10, pady=(0, 8))
        self.entry_label = ctk.CTkEntry(lbl_row, placeholder_text="Nhan nut (VD: Jump)", height=28)
        self.entry_label.pack(side="left", fill="x", expand=True, padx=(0, 4))
        self.entry_label.bind("<Return>", lambda _e: self._apply_selected_label())
        ctk.CTkButton(lbl_row, text="Dat ten", width=66, height=28, command=self._apply_selected_label).pack(side="right")

    def _build_ios_actions_card(self) -> None:
        card = self._card("DIEU KHIEN IPHONE & USB")
        row1 = ctk.CTkFrame(card, fg_color="transparent")
        row1.pack(fill="x", padx=10, pady=(2, 4))
        for text, cmd_name in [("Home", "home"), ("Khoa man", "lock"), ("Vol +", "volume-up"), ("Vol -", "volume-down")]:
            ctk.CTkButton(
                row1,
                text=text,
                width=64,
                height=26,
                fg_color=theme.BG_CARD_ALT,
                command=lambda n=cmd_name: self._on_hw_button(n),
            ).pack(side="left", expand=True, padx=2)

        row2 = ctk.CTkFrame(card, fg_color="transparent")
        row2.pack(fill="x", padx=10, pady=(2, 4))
        self.btn_rotate = ctk.CTkButton(
            row2,
            text="Xoay man: 0°",
            height=28,
            fg_color=theme.BG_CARD_ALT,
            command=self._on_rotate_toggle,
        )
        self.btn_rotate.pack(side="left", fill="x", expand=True, padx=(0, 4))
        ctk.CTkButton(
            row2,
            text="Kiem tra USB",
            width=102,
            height=28,
            fg_color="#1D4ED8",
            command=self._on_open_diagnostics,
        ).pack(side="right")

        row2b = ctk.CTkFrame(card, fg_color="transparent")
        row2b.pack(fill="x", padx=10, pady=(0, 6))
        self.btn_touch_rotate = ctk.CTkButton(
            row2b,
            text="Truc cam ung: Auto",
            height=26,
            fg_color=theme.BG_CARD_ALT,
            command=self._on_touch_rotate_toggle,
        )
        self.btn_touch_rotate.pack(fill="x")

        row3 = ctk.CTkFrame(card, fg_color="transparent")
        row3.pack(fill="x", padx=10, pady=(0, 8))
        self.entry_text = ctk.CTkEntry(row3, placeholder_text="Go chu gui sang iPhone...", height=28)
        self.entry_text.pack(side="left", fill="x", expand=True, padx=(0, 4))
        self.entry_text.bind("<Return>", lambda _e: self._send_text_action())
        ctk.CTkButton(row3, text="Gui", width=56, height=28, command=self._send_text_action).pack(side="right")

    def _emit_sens(self) -> None:
        if self._suppress_callbacks:
            return
        sx = round(float(self.slider_sx.get()), 2)
        sy = round(float(self.slider_sy.get()), 2)
        sm = round(float(self.slider_sm.get()), 2)
        rc = round(float(self.slider_rc.get()), 2)
        inv = bool(self.invert_y_var.get())
        self.lbl_sx.configure(text=f"{sx:.2f}")
        self.lbl_sy.configure(text=f"{sy:.2f}")
        self.lbl_sm.configure(text=f"{sm:.2f}")
        self.lbl_rc.configure(text=f"{rc:.2f}")
        self._on_sens_changed(sx, sy, sm, inv, rc)

    def sync_from_profile(self, profile: KeymapProfile, all_names: list[str]) -> None:
        self._suppress_callbacks = True
        try:
            if all_names:
                self.profile_menu.configure(values=all_names)
            self.profile_var.set(profile.name)
            self.btn_lock_key.configure(text=f"Khoa chuot: {profile.aim_lock_key}")
            self.btn_rotate.configure(text=f"Xoay man: {profile.rotation_deg}°")
            tmode_lbl = "Auto (270° ngang)" if profile.touch_rotation_mode == "auto" else f"{profile.touch_rotation_mode}°"
            self.btn_touch_rotate.configure(text=f"Truc cam ung: {tmode_lbl}")
            aim = profile.get_aim_control()
            if aim is not None:
                self.slider_sx.set(aim.sens_x)
                self.slider_sy.set(aim.sens_y)
                self.slider_sm.set(aim.smoothing)
                self.slider_rc.set(aim.recenter_radius)
                self.invert_y_var.set(aim.invert_y)
                self.lbl_sx.configure(text=f"{aim.sens_x:.2f}")
                self.lbl_sy.configure(text=f"{aim.sens_y:.2f}")
                self.lbl_sm.configure(text=f"{aim.smoothing:.2f}")
                self.lbl_rc.configure(text=f"{aim.recenter_radius:.2f}")
        finally:
            self._suppress_callbacks = False

    def set_selected_control(self, ctrl: Optional[KeymapControl]) -> None:
        self._selected_ctrl = ctrl
        if ctrl is None:
            self.lbl_sel.configure(text="Chua chon nut nao")
            self.btn_rebind_sel.configure(state="disabled", text="Gan phim...")
            self.btn_del_sel.configure(state="disabled")
            self.entry_label.delete(0, "end")
            return
        desc = f"[{ctrl.kind.value.upper()}]  Phim: {ctrl.key}  ({ctrl.x:.2f}, {ctrl.y:.2f})"
        self.lbl_sel.configure(text=desc)
        self.btn_rebind_sel.configure(state="normal", text=f"Doi phim ({ctrl.key})")
        self.btn_del_sel.configure(state="normal")
        self.entry_label.delete(0, "end")
        self.entry_label.insert(0, ctrl.label)

    def _delete_selected(self) -> None:
        if self._selected_ctrl is not None:
            self._on_delete_control(self._selected_ctrl.id)

    def _apply_selected_label(self) -> None:
        if self._selected_ctrl is not None:
            self._selected_ctrl.label = self.entry_label.get().strip()
            self.set_selected_control(self._selected_ctrl)

    def _send_text_action(self) -> None:
        txt = self.entry_text.get()
        if txt:
            self._on_send_text(txt)
            self.entry_text.delete(0, "end")

    def _prompt_new_profile(self) -> None:
        dialog = ctk.CTkInputDialog(text="Nhap ten profile game moi:", title="Tao Profile Moi")
        name = dialog.get_input()
        if name and name.strip():
            self._on_profile_new(name.strip())
