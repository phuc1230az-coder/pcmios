"""Unit and smoke tests for pcmios core logic, X/Y aim, multi-touch, QuickTime parser, and UI."""

from __future__ import annotations

import asyncio
import math
import struct
import tempfile
import unittest
from pathlib import Path

from pcmios.input_backends.base import TouchEngine
from pcmios.input_backends.sim_backend import SimulatorTouchBackend
from pcmios.mapper.engine import InputMapperEngine, normalize_tk_key
from pcmios.mapper.mouse_capture import AimController, Win32MouseLock
from pcmios.models import (
    ControlKind,
    KeymapControl,
    KeymapProfile,
    compute_touch_rotation,
    device_to_hid_uint16,
    device_to_pixels,
    viewport_to_device_norm,
)
from pcmios.profiles import ProfileStore
from pcmios.video.airplay_receiver import depacketize_h264, parse_rtp_packet
from pcmios.video.quicktime_usb import (
    extract_cmio_chunks,
    length_prefixed_to_annexb,
    parse_avcc_to_annexb,
)


class _FakeMouseLock(Win32MouseLock):
    """Non-invasive Win32MouseLock stub for headless unit tests."""

    def lock(self, center_screen_x: int, center_screen_y: int) -> None:
        self._locked = True
        self._center_x = center_screen_x
        self._center_y = center_screen_y

    def unlock(self) -> None:
        self._locked = False

    def poll_delta(self) -> tuple[int, int]:
        return (0, 0)


class TestCoordinatesAndProfiles(unittest.TestCase):
    def test_rotation_mapping(self) -> None:
        self.assertEqual(viewport_to_device_norm(0.25, 0.75, 0), (0.25, 0.75))
        u90, v90 = viewport_to_device_norm(0.2, 0.8, 90)
        self.assertAlmostEqual(u90, 0.8)
        self.assertAlmostEqual(v90, 0.8)
        u270, v270 = viewport_to_device_norm(0.2, 0.8, 270)
        self.assertAlmostEqual(u270, 0.2)
        self.assertAlmostEqual(v270, 0.2)
        u180, v180 = viewport_to_device_norm(0.2, 0.8, 180)
        self.assertAlmostEqual(u180, 0.8)
        self.assertAlmostEqual(v180, 0.2)

    def test_hid_and_pixel_scaling(self) -> None:
        self.assertEqual(device_to_hid_uint16(0.0, 1.0), (0, 65535))
        self.assertEqual(device_to_pixels(1.0, 0.5, 414, 896), (413, 448))
        # Landscape video (rotation=0, w>h) + HID portrait digitizer -> auto 270 deg
        self.assertEqual(compute_touch_rotation(0, True, True, "auto"), 270)
        # Moving mouse UP (v: 0.5 -> 0.4) at rot=270 changes portrait hx (0.5 -> 0.6), NOT hy (0.5)!
        hx1, hy1 = viewport_to_device_norm(0.5, 0.5, 270)
        hx2, hy2 = viewport_to_device_norm(0.5, 0.4, 270)
        self.assertGreater(hx2, hx1)
        self.assertAlmostEqual(hy2, hy1)
        # Portrait video -> stays 0
        self.assertEqual(compute_touch_rotation(0, False, True, "auto"), 0)
        # Explicit override respected
        self.assertEqual(compute_touch_rotation(0, True, True, "90"), 90)

    def test_profile_store_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = ProfileStore(Path(tmp))
            names = store.list_names()
            self.assertGreaterEqual(len(names), 2)
            prof = store.load(names[0])
            prof.name = "Custom Test"
            aim = prof.get_aim_control()
            assert aim is not None
            aim.sens_x = 2.45
            aim.sens_y = 1.35
            store.save(prof)

            loaded = store.load("Custom Test")
            loaded_aim = loaded.get_aim_control()
            assert loaded_aim is not None
            self.assertAlmostEqual(loaded_aim.sens_x, 2.45)
            self.assertAlmostEqual(loaded_aim.sens_y, 1.35)
            self.assertTrue(store.delete("Custom Test"))


class TestTouchAndAimEngine(unittest.TestCase):
    def test_multitouch_five_fingers_and_lift(self) -> None:
        backend = SimulatorTouchBackend()
        engine = TouchEngine()
        engine.set_backend(backend)
        engine.set_rotation(0)

        for i in range(6):
            fid = engine.touch_down_or_move(f"k{i}", 0.1 * i, 0.5)
            if i < 5:
                self.assertEqual(fid, i)
            else:
                self.assertIsNone(fid)

        asyncio.run(engine.flush())
        self.assertEqual(len(backend.last_contacts), 5)
        self.assertTrue(all(c.touching for c in backend.last_contacts))

        engine.touch_up("k2")
        asyncio.run(engine.flush())
        f2 = [c for c in backend.last_contacts if c.finger_id == 2]
        self.assertEqual(len(f2), 1)
        self.assertFalse(f2[0].touching)

        # Next flush should no longer include lifted finger 2
        engine.touch_down_or_move("k0", 0.25, 0.5)
        asyncio.run(engine.flush())
        self.assertNotIn(2, [c.finger_id for c in backend.last_contacts])

    def test_aim_xy_sensitivity_and_endless_recenter(self) -> None:
        aim = AimController(idle_lift_sec=0.3)
        ctrl = KeymapControl(
            id="aim",
            kind=ControlKind.AIM,
            x=0.65,
            y=0.50,
            sens_x=2.0,
            sens_y=0.5,
            smoothing=0.0,
            recenter_radius=0.10,
        )
        ev1 = aim.feed_delta(50.0, 40.0, ctrl, now=1.0)
        self.assertEqual(ev1[0][0], "down")
        self.assertEqual(ev1[1][0], "move")
        dx_norm = ev1[1][1] - 0.65
        dy_norm = ev1[1][2] - 0.50
        # sens_x=2.0, dx=50 vs sens_y=0.5, dy=40 => dx_norm should be 5x larger than dy_norm
        self.assertAlmostEqual(dx_norm / dy_norm, (50 * 2.0) / (40 * 0.5), places=4)

        # Large delta forces endless 360 recenter: up -> down -> move
        ev2 = aim.feed_delta(300.0, 0.0, ctrl, now=1.02)
        kinds = [e[0] for e in ev2]
        self.assertEqual(kinds, ["up", "down", "move"])

        # Idle lift after 0.35s
        ev_idle = aim.tick_idle(ctrl, now=1.40)
        self.assertEqual(len(ev_idle), 1)
        self.assertEqual(ev_idle[0][0], "up")

    def test_mapper_wasd_aim_lock_and_fire(self) -> None:
        backend = SimulatorTouchBackend()
        te = TouchEngine()
        te.set_backend(backend)
        prof = KeymapProfile(
            name="Test",
            rotation_deg=0,
            controls=[
                KeymapControl(id="wasd", kind=ControlKind.DPAD, x=0.2, y=0.7, radius=0.1),
                KeymapControl(id="aim", kind=ControlKind.AIM, x=0.7, y=0.5, sens_x=1.5, sens_y=1.0, smoothing=0.0),
                KeymapControl(id="fire", kind=ControlKind.FIRE, x=0.85, y=0.8, key="MouseLeft"),
            ],
        )
        mapper = InputMapperEngine(te, prof, mouse_lock=_FakeMouseLock())
        mapper.set_viewport_center_provider(lambda: (500, 400))

        # Diagonal W + D moves normalized distance radius=0.1 at 45 degrees
        mapper.on_key_down("w")
        mapper.on_key_down("d")
        contacts = te.current_viewport_contacts()
        self.assertEqual(len(contacts), 1)
        self.assertAlmostEqual(math.hypot(contacts[0].x - 0.2, contacts[0].y - 0.7), 0.1, places=3)

        # Toggle Aim Lock ON with F1 -> MouseLeft triggers Fire at (0.85, 0.8), NOT direct click at (0.1, 0.1)
        mapper.on_key_down("F1")
        mapper.on_key_up("F1")
        self.assertTrue(mapper.aim_locked)

        mapper.on_mouse_button("MouseLeft", True, 0.1, 0.1)
        fire_contacts = [c for c in te.current_viewport_contacts() if c.source == "fire:fire"]
        self.assertEqual(len(fire_contacts), 1)
        self.assertAlmostEqual(fire_contacts[0].x, 0.85)
        self.assertAlmostEqual(fire_contacts[0].y, 0.80)

        # Hold Alt_L -> temporary free cursor unlocks aim; MouseLeft touches directly
        mapper.on_mouse_button("MouseLeft", False, 0.1, 0.1)
        mapper.on_key_down("Alt_L")
        self.assertFalse(mapper.aim_locked)
        mapper.on_mouse_button("MouseLeft", True, 0.33, 0.44)
        direct = [c for c in te.current_viewport_contacts() if c.source == "mouse_direct"]
        self.assertEqual(len(direct), 1)
        self.assertAlmostEqual(direct[0].x, 0.33)
        self.assertAlmostEqual(direct[0].y, 0.44)

        self.assertEqual(normalize_tk_key("space"), "Space")
        self.assertEqual(normalize_tk_key("a"), "A")
        self.assertEqual(normalize_tk_key("mouse4"), "Mouse4")

        # Unlocked mouse auxiliary button still triggers mapped ADS/Tap control
        mapper.on_key_up("Alt_L")
        mapper.set_aim_locked(False)
        prof.controls.append(KeymapControl(id="ads", kind=ControlKind.TAP, x=0.9, y=0.4, key="MouseRight"))
        mapper.on_mouse_button("MouseRight", True, 0.2, 0.2)
        ads_c = [c for c in te.current_viewport_contacts() if c.source == "tap:ads"]
        self.assertEqual(len(ads_c), 1)
        self.assertAlmostEqual(ads_c[0].x, 0.9)


class TestQuickTimeBinaryParsers(unittest.TestCase):
    def test_cmio_chunk_extraction_and_nal_conversion(self) -> None:
        pkt1 = struct.pack("<I", 12) + b"gnip" + b"\x00\x00\x00\x00"
        pkt2 = struct.pack("<I", 16) + b"cnys" + b"apwc" + b"\x01\x02\x03\x04"
        buf = bytearray(pkt1 + pkt2[:7])
        got1 = extract_cmio_chunks(buf)
        self.assertEqual(got1, [pkt1])
        buf.extend(pkt2[7:])
        got2 = extract_cmio_chunks(buf)
        self.assertEqual(got2, [pkt2])
        self.assertEqual(len(buf), 0)

        # AVCC with 1 SPS (4 bytes) and 1 PPS (3 bytes)
        sps = b"\x67\x42\x00\x1e"
        pps = b"\x68\xce\x3c"
        avcc = bytes([1, 0x42, 0, 0x1E, 0xFF, 0xE1]) + struct.pack(">H", len(sps)) + sps + bytes([1]) + struct.pack(">H", len(pps)) + pps
        self.assertEqual(parse_avcc_to_annexb(avcc), [sps, pps])

        nal_stream = struct.pack(">I", 3) + b"\x65\x88\x84"
        self.assertEqual(length_prefixed_to_annexb(nal_stream, 4), b"\x00\x00\x00\x01\x65\x88\x84")

    def test_rtp_h264_depacketizer(self) -> None:
        # Single NALU packet (marker=1, ts=90000)
        rtp_single = struct.pack(">BBHII", 0x80, 0x80 | 96, 1, 90000, 123) + b"\x67\x42\x00\x1e"
        parsed = parse_rtp_packet(rtp_single)
        assert parsed is not None
        marker, ts, payload = parsed
        self.assertTrue(marker)
        self.assertEqual(ts, 90000)
        nals: list[bytes] = []
        fu = bytearray()
        depacketize_h264(payload, fu, nals)
        self.assertEqual(nals, [b"\x67\x42\x00\x1e"])

        # FU-A fragmented IDR (nal_type=5, fu_ind=0x7C)
        nals.clear()
        depacketize_h264(bytes([0x7C, 0x85, 0x88, 0x84]), fu, nals)
        self.assertEqual(nals, [])
        depacketize_h264(bytes([0x7C, 0x45, 0x21, 0x99]), fu, nals)
        self.assertEqual(nals, [b"\x65\x88\x84\x21\x99"])


class TestAppSmoke(unittest.TestCase):
    def test_video_manager_airplay_standby_pauses_screencapture(self) -> None:
        import time
        from PIL import Image
        from pcmios.video.airplay_receiver import AirPlayReceiverBackend
        from pcmios.video.base import VideoFrame, VideoStats
        from pcmios.video.manager import VideoManager
        from pcmios.video.screencapture_usb import CoreDeviceScreenCaptureBackend

        mgr = VideoManager()
        sc = CoreDeviceScreenCaptureBackend()
        sc._stats = VideoStats(backend="screencapture_usb", state="streaming", fps=4.0)
        ap = AirPlayReceiverBackend()
        ap._stats = VideoStats(backend="airplay", state="streaming", fps=60.0)
        mgr._backend = sc
        mgr._airplay_standby = ap

        # No AirPlay frame yet -> DVT active, not paused
        self.assertEqual(mgr.stats.backend, "screencapture_usb")
        self.assertFalse(sc.paused)

        # Fresh AirPlay frame -> switches stats/frame to AirPlay and pauses DVT
        ap._latest_frame = VideoFrame(
            image=Image.new("RGB", (64, 64)),
            width=64,
            height=64,
            timestamp=time.perf_counter(),
            source="airplay",
        )
        self.assertEqual(mgr.stats.backend, "airplay")
        self.assertEqual(mgr.stats.fps, 60.0)
        self.assertTrue(sc.paused)
        self.assertIsNotNone(mgr.latest_frame())

        # Idle client active -> stays locked on AirPlay even past 15s (static iPhone screen)
        ap.client_active = True
        ap._latest_frame.timestamp = time.perf_counter() - 20.0
        self.assertEqual(mgr.stats.backend, "airplay")
        self.assertTrue(sc.paused)

        # Client disconnected + stale AirPlay frame -> falls back to DVT and unpauses
        ap.client_active = False
        ap._latest_frame.timestamp = time.perf_counter() - 20.0
        self.assertEqual(mgr.stats.backend, "screencapture_usb")
        self.assertFalse(sc.paused)

    def test_app_instantiates_and_closes_cleanly(self) -> None:
        from pcmios.ui.app import PCMIOSApp

        with tempfile.TemporaryDirectory() as tmp:
            app = PCMIOSApp(workspace_dir=Path(tmp))
            app.withdraw()
            app.update_idletasks()
            app.update()
            self.assertEqual(app.mapper.aim_locked, False)

            # 1-click quick-bind creates Tap and binds next pressed key/mouse, or cancels temp '?' on Esc
            count_before = len(app.profile.controls)
            app._on_quick_bind_request(0.42, 0.61, None)
            self.assertEqual(len(app.profile.controls), count_before + 1)
            self.assertIsNotNone(app.viewport._awaiting_bind_id)
            self.assertTrue(app._capture_mouse_bind("MouseMiddle"))
            self.assertEqual(app.profile.controls[-1].key, "MouseMiddle")
            self.assertIsNone(app.viewport._awaiting_bind_id)

            # Binding Shift_L and deleting via '×' badge / _delete_control works cleanly
            cid = app.profile.controls[-1].id
            app._on_quick_bind_request(0.42, 0.61, app.profile.controls[-1])
            app._finish_rebind("Shift_L")
            self.assertEqual(app.profile.controls[-1].key, "Shift_L")
            bx, by = app.viewport._delete_badge_pos(app.profile.controls[-1], 1280.0)
            self.assertGreater(bx, 0.0)
            self.assertGreater(by, 0.0)
            app._delete_control(cid)
            self.assertEqual(len(app.profile.controls), count_before)

            # Canceling newly placed '?' button removes the temporary button
            app._on_quick_bind_request(0.30, 0.30, None)
            self.assertEqual(len(app.profile.controls), count_before + 1)
            app._cancel_rebind()
            self.assertEqual(len(app.profile.controls), count_before)

            app._on_close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
