"""QuickTime USB Screen Capture (Apple CMIO subclass 0x2A) backend over pyusb + libusb + PyAV.

Supports iOS 11 through iOS 26.x+ at up to 60 FPS over USB when the Windows
CMIO/QuickTime interface is bound to a libusb-compatible driver (WinUSB /
libusb-win32 / libusbK).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import struct
import sys
import threading
import time
from typing import Any, Optional

import av
from PIL import Image

from pcmios.video.base import VideoBackend, VideoFrame, VideoStats

logger = logging.getLogger(__name__)

APPLE_VID = 0x05AC
APPLE_IOS_PIDS = {
    0x12A8,
    0x12AB,
    0x12AC,
    0x12A0,
    0x12A2,
    0x12A4,
    0x12A6,
    0x1338,
    0x12AA,
    0x12AE,
}
QT_INTERFACE_SUBCLASS = 0x2A
CTRL_REQTYPE_VENDOR_OUT = 0x40
CTRL_QT_ENABLE = 0x52

# CMIO USB packet magics (stored little-endian in wire stream)
MAGIC_PING = b"gnip"  # 'ping'
MAGIC_SYNC = b"cnys"  # 'sync'
MAGIC_ASYN = b"nysa"  # 'asyn'
MAGIC_RPLY = b"ylpr"  # 'rply'

SUB_CWPA = b"apwc"
SUB_AFMT = b"tmfa"
SUB_OG = b"!og"
SUB_GO = b"go!\x00"
SUB_FEED = b"deef"
SUB_SBUF = b"fubs"
SUB_AVCC = b"ccva"
SUB_HVCC = b"ccvh"
SUB_TDAT = b"tadt"


def get_libusb_backend() -> Any:
    """Resolve libusb1 backend using the bundled ``libusb`` Python wheel DLL."""
    import ctypes
    import libusb
    import usb.backend.libusb1

    dll = os.path.abspath(libusb.dll._name)
    if not os.path.exists(dll) and hasattr(sys, "_MEIPASS"):
        meipass = getattr(sys, "_MEIPASS")
        candidate = os.path.join(meipass, "libusb", "_platform", "windows", "x86_64", "libusb-1.0.dll")
        if os.path.exists(candidate):
            dll = candidate
    # Enable UsbDk backend when UsbDk is installed so QuickTime USB works alongside Apple USB Driver
    if os.path.exists(r"C:\Program Files\UsbDk Runtime Library\UsbDkController.exe"):
        with contextlib.suppress(Exception):
            ctypes.CDLL(dll).libusb_set_option(None, 1)
    return usb.backend.libusb1.get_backend(find_library=lambda _name: dll)


def find_apple_usb_devices() -> list[dict[str, Any]]:
    """Return Apple iOS USB devices visible to libusb."""
    import usb.core

    try:
        be = get_libusb_backend()
        devs = list(usb.core.find(idVendor=APPLE_VID, find_all=True, backend=be) or [])
    except Exception:
        return []
    found: list[dict[str, Any]] = []
    for d in devs:
        if d.idProduct not in APPLE_IOS_PIDS:
            continue
        serial = ""
        product = "iPhone"
        with contextlib.suppress(Exception):
            serial = (d.serial_number or "").replace("\x00", "").strip()
        with contextlib.suppress(Exception):
            product = (d.product or "iPhone").replace("\x00", "").strip()
        has_qt = False
        with contextlib.suppress(Exception):
            for cfg in d:
                for intf in cfg:
                    if intf.bInterfaceSubClass == QT_INTERFACE_SUBCLASS:
                        has_qt = True
        found.append(
            {
                "pid": d.idProduct,
                "serial": serial,
                "product": product,
                "has_qt_config": has_qt,
            }
        )
    return found


def parse_avcc_to_annexb(avcc: bytes) -> list[bytes]:
    """Extract SPS/PPS NAL units from an ISO/IEC 14496-15 AVCDecoderConfigurationRecord."""
    if len(avcc) < 7:
        return []
    nals: list[bytes] = []
    num_sps = avcc[5] & 0x1F
    pos = 6
    for _ in range(num_sps):
        if pos + 2 > len(avcc):
            return nals
        sps_len = struct.unpack_from(">H", avcc, pos)[0]
        pos += 2
        if pos + sps_len > len(avcc):
            return nals
        nals.append(avcc[pos : pos + sps_len])
        pos += sps_len
    if pos >= len(avcc):
        return nals
    num_pps = avcc[pos]
    pos += 1
    for _ in range(num_pps):
        if pos + 2 > len(avcc):
            return nals
        pps_len = struct.unpack_from(">H", avcc, pos)[0]
        pos += 2
        if pos + pps_len > len(avcc):
            return nals
        nals.append(avcc[pos : pos + pps_len])
        pos += pps_len
    return nals


def parse_hvcc_to_annexb(hvcc: bytes) -> list[bytes]:
    """Extract VPS/SPS/PPS NAL units from an HEVCDecoderConfigurationRecord."""
    if len(hvcc) < 23:
        return []
    nals: list[bytes] = []
    num_arrays = hvcc[22]
    pos = 23
    for _ in range(num_arrays):
        if pos + 3 > len(hvcc):
            break
        pos += 1  # array_completeness + nal_unit_type
        num_nalus = struct.unpack_from(">H", hvcc, pos)[0]
        pos += 2
        for _ in range(num_nalus):
            if pos + 2 > len(hvcc):
                return nals
            nlen = struct.unpack_from(">H", hvcc, pos)[0]
            pos += 2
            if pos + nlen > len(hvcc):
                return nals
            nals.append(hvcc[pos : pos + nlen])
            pos += nlen
    return nals


def length_prefixed_to_annexb(payload: bytes, length_size: int = 4) -> bytes:
    """Convert AVCC/HVCC length-prefixed NAL units into Annex-B start-code stream."""
    out = bytearray()
    pos = 0
    total = len(payload)
    while pos + length_size <= total:
        if length_size == 4:
            nal_len = struct.unpack_from(">I", payload, pos)[0]
        elif length_size == 2:
            nal_len = struct.unpack_from(">H", payload, pos)[0]
        else:
            nal_len = int.from_bytes(payload[pos : pos + length_size], "big")
        pos += length_size
        if nal_len <= 0 or pos + nal_len > total:
            break
        out.extend(b"\x00\x00\x00\x01")
        out.extend(payload[pos : pos + nal_len])
        pos += nal_len
    return bytes(out)


def extract_cmio_chunks(buf: bytearray) -> list[bytes]:
    """Consume complete 4-byte-LE length-prefixed CMIO USB packets from ``buf``."""
    packets: list[bytes] = []
    while len(buf) >= 4:
        pkt_len = struct.unpack_from("<I", buf, 0)[0]
        if pkt_len < 8 or pkt_len > 16 * 1024 * 1024:
            # Desync guard: discard 4 bytes and rescan
            del buf[:4]
            continue
        if len(buf) < pkt_len:
            break
        packets.append(bytes(buf[:pkt_len]))
        del buf[:pkt_len]
    return packets


def _find_subchunk(payload: bytes, fourcc: bytes) -> Optional[bytes]:
    """Scan nested CMIO length-prefixed subchunks for ``fourcc``."""
    pos = 0
    n = len(payload)
    while pos + 8 <= n:
        clen = struct.unpack_from("<I", payload, pos)[0]
        if clen < 8 or pos + clen > n:
            break
        tag = payload[pos + 4 : pos + 8]
        if tag == fourcc:
            return payload[pos + 8 : pos + clen]
        pos += clen
    return None


class QuickTimeUSBBackend(VideoBackend):
    """Stream iPhone screen via Apple QuickTime CMIO USB bulk protocol."""

    kind = "quicktime_usb"

    def __init__(self) -> None:
        super().__init__()
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._codec_ctx: Optional[Any] = None
        self._codec_name: str = "h264"
        self._fps_times: list[float] = []

    async def start(self, udid: Optional[str] = None) -> None:
        await self.stop()
        self._stop_event.clear()
        self._stats = VideoStats(
            backend=self.kind,
            state="connecting",
            message="Dang kich hoat QuickTime USB CMIO (0x05AC)...",
        )
        self._thread = threading.Thread(
            target=self._worker_loop,
            args=(udid,),
            name="pcmios-qt-usb",
            daemon=True,
        )
        self._thread.start()

    async def stop(self) -> None:
        self._stop_event.set()
        if self._thread and self._thread.is_alive():
            await asyncio.to_thread(self._thread.join, 2.5)
        self._thread = None
        self._stats.state = "disconnected"

    def _open_qt_device(self, udid: Optional[str]) -> tuple[Any, Any, Any, Any]:
        import usb.core
        import usb.util

        be = get_libusb_backend()

        def find_dev() -> Any:
            devs = list(usb.core.find(idVendor=APPLE_VID, find_all=True, backend=be) or [])
            for d in devs:
                if d.idProduct not in APPLE_IOS_PIDS:
                    continue
                if udid:
                    with contextlib.suppress(Exception):
                        if (d.serial_number or "").replace("-", "") == udid.replace("-", ""):
                            return d
                else:
                    return d
            return devs[0] if devs and devs[0].idProduct in APPLE_IOS_PIDS else None

        dev = find_dev()
        if dev is None:
            raise RuntimeError(
                "Khong tim thay iPhone qua libusb. Hay cam cap USB va kiem tra driver (Zadig: libusb-win32 / WinUSB)."
            )

        has_qt = any(
            intf.bInterfaceSubClass == QT_INTERFACE_SUBCLASS
            for cfg in dev
            for intf in cfg
        )
        if not has_qt:
            # Activate QuickTime hidden configuration (vendor control transfer 0x52)
            with contextlib.suppress(Exception):
                dev.ctrl_transfer(CTRL_REQTYPE_VENDOR_OUT, CTRL_QT_ENABLE, 0x00, 0x02, b"", timeout=3000)
            time.sleep(1.5)
            dev = find_dev()
            if dev is None:
                raise RuntimeError("iPhone da ngat ket noi sau khi kich hoat CMIO. Hay thu lai.")

        qt_cfg = None
        qt_intf = None
        for cfg in dev:
            for intf in cfg:
                if intf.bInterfaceSubClass == QT_INTERFACE_SUBCLASS:
                    qt_cfg = cfg
                    qt_intf = intf
                    break
            if qt_intf is not None:
                break

        if qt_cfg is None or qt_intf is None:
            raise RuntimeError(
                "Khong tim thay interface QuickTime CMIO (0x2A). Can cai driver libusb-win32/WinUSB bang Zadig cho iPhone."
            )

        # Toggle out of QT config -> back into QT config when already active to reset stale bulk pipes
        with contextlib.suppress(Exception):
            if dev.get_active_configuration().bConfigurationValue == qt_cfg.bConfigurationValue:
                mux_cfg = next((c.bConfigurationValue for c in dev if c.bConfigurationValue != qt_cfg.bConfigurationValue), None)
                if mux_cfg is not None:
                    dev.set_configuration(mux_cfg)
                    time.sleep(0.25)
        with contextlib.suppress(Exception):
            dev.set_configuration(qt_cfg.bConfigurationValue)

        usb.util.claim_interface(dev, qt_intf.bInterfaceNumber)
        ep_in = usb.util.find_descriptor(
            qt_intf,
            custom_match=lambda e: usb.util.endpoint_direction(e.bEndpointAddress) == usb.util.ENDPOINT_IN,
        )
        ep_out = usb.util.find_descriptor(
            qt_intf,
            custom_match=lambda e: usb.util.endpoint_direction(e.bEndpointAddress) == usb.util.ENDPOINT_OUT,
        )
        if ep_in is None or ep_out is None:
            raise RuntimeError("Thieu endpoint bulk IN/OUT tren interface CMIO.")

        for ep in (ep_in, ep_out):
            with contextlib.suppress(Exception):
                dev.clear_halt(ep.bEndpointAddress)
        return dev, qt_intf, ep_in, ep_out

    @staticmethod
    def _encode_strk_dict(entries: list[tuple[str, tuple[str, Any]]]) -> bytes:
        body = bytearray()
        for k, (kind, val) in entries:
            kb = k.encode("utf-8")
            k_chunk = struct.pack("<I", 8 + len(kb)) + b"krts" + kb
            if kind == "bool":
                v_chunk = struct.pack("<I", 9) + b"vlub" + bytes([1 if val else 0])
            elif kind == "u32":
                v_chunk = struct.pack("<I", 13) + b"vbmn" + bytes([3]) + struct.pack("<I", int(val))
            elif kind == "f64":
                v_chunk = struct.pack("<I", 17) + b"vbmn" + bytes([6]) + struct.pack("<d", float(val))
            elif kind == "str":
                sb = str(val).encode("utf-8")
                v_chunk = struct.pack("<I", 8 + len(sb)) + b"vrts" + sb
            elif kind == "bytes":
                v_chunk = struct.pack("<I", 8 + len(val)) + b"vtad" + val
            elif kind == "dict":
                v_chunk = QuickTimeUSBBackend._encode_strk_dict(val)
            else:
                raise ValueError(f"Unsupported dict entry kind: {kind}")
            kv_len = 8 + len(k_chunk) + len(v_chunk)
            body.extend(struct.pack("<I", kv_len) + b"vyek" + k_chunk + v_chunk)
        return struct.pack("<I", 8 + len(body)) + b"tcid" + body

    @staticmethod
    def _build_asyn_dict(subtype: int, clock_ref: int, entries: list[tuple[str, tuple[str, Any]]]) -> bytes:
        payload = QuickTimeUSBBackend._encode_strk_dict(entries)
        return struct.pack("<IIQI", 20 + len(payload), 0x6173796E, clock_ref, subtype) + payload

    def _build_hpd1_packet(self) -> bytes:
        # Match QuickTimeSession.cpp: Valeria=False (live mirror, not demo bar) + native display size
        return self._build_asyn_dict(
            0x68706431,  # HPD1
            1,
            [
                ("Valeria", ("bool", False)),
                ("HEVCDecoderSupports444", ("bool", True)),
            ],
        )

    def _build_hpa1_packet(self, device_audio_clock_ref: int) -> bytes:
        # 56-byte AudioStreamBasicDescription (48kHz stereo LPCM)
        asbd = struct.pack("<dIIIIIII", 48000.0, 0x6C70636D, 0x0C, 4, 1, 4, 2, 16) + b"\x00" * 20
        return self._build_asyn_dict(
            0x68706131,  # HPA1
            device_audio_clock_ref,
            [
                ("BufferAheadInterval", ("f64", 0.073)),
                ("deviceUID", ("str", "Valeria")),
                ("ScreenLatency", ("f64", 0.04)),
                ("formats", ("bytes", asbd)),
                ("EDIDAC3Support", ("u32", 0)),
                ("deviceName", ("str", "Valeria")),
            ],
        )

    def _build_need_packet(self, video_clock_ref: int) -> bytes:
        return struct.pack("<IIQI", 20, 0x6173796E, video_clock_ref, 0x6E656564)

    def _build_sync_reply(self, correlation: bytes, payload: bytes = b"") -> bytes:
        body = MAGIC_RPLY + correlation + b"\x00\x00\x00\x00" + payload
        return struct.pack("<I", 4 + len(body)) + body

    def _decode_annexb(self, annexb: bytes) -> None:
        if not annexb:
            return
        if self._codec_ctx is None:
            self._codec_ctx = av.CodecContext.create(self._codec_name, "r")
        try:
            frames = self._codec_ctx.decode(av.Packet(annexb))
        except Exception:
            return
        now = time.perf_counter()
        for fr in frames:
            img = fr.to_image()
            self._fps_times.append(now)
            self._fps_times = [t for t in self._fps_times if now - t <= 1.0]
            self._latest_frame = VideoFrame(
                image=img,
                width=img.width,
                height=img.height,
                timestamp=now,
                source=self.kind,
            )
            self._stats.state = "streaming"
            self._stats.width = img.width
            self._stats.height = img.height
            self._stats.fps = float(len(self._fps_times))
            self._stats.frames_total += 1
            self._stats.message = f"QuickTime USB {img.width}x{img.height}"
            self._stats.error = ""

    def _extract_fdsc_sps_pps(self, sbuf: bytes) -> None:
        """Extract SPS/PPS from CoreMedia FormatDescriptor (fdsc) inside FEED CMSampleBuffer."""
        idx = sbuf.find(b"csdf")  # 'fdsc' in LE
        if idx < 4:
            return
        if b"1cvh" in sbuf[idx : idx + 80]:
            self._codec_name = "hevc"
        else:
            self._codec_name = "h264"
        avcc = _find_subchunk(sbuf[idx - 4 :], SUB_AVCC)
        if avcc:
            self._codec_ctx = av.CodecContext.create("h264", "r")
            ps = b"".join(b"\x00\x00\x00\x01" + n for n in parse_avcc_to_annexb(avcc))
            self._decode_annexb(ps)
            return
        # Fallback: qvh index-dict PPS/SPS encoding (keys 49 -> 105)
        marker = sbuf.find(b"\x01", idx)
        _ = marker
        # Scan for 0x67 (SPS) / 0x68 (PPS) inside extension data if avcC wasn't directly wrapped
        ext_pos = sbuf.find(b"txef", idx)  # 'fext' / extension magic
        if ext_pos >= 0:
            raw_ext = sbuf[ext_pos:]
            # Locate length-prefixed avcC-like blob where byte[0]==0x01 and byte[5]&0x1f==1
            for off in range(0, max(0, len(raw_ext) - 16)):
                if raw_ext[off] == 0x01 and (raw_ext[off + 5] & 0x1F) == 1 and raw_ext[off + 4] == 0xFF:
                    nals = parse_avcc_to_annexb(raw_ext[off:])
                    if nals:
                        self._codec_ctx = av.CodecContext.create("h264", "r")
                        ps = b"".join(b"\x00\x00\x00\x01" + n for n in nals)
                        self._decode_annexb(ps)
                        return

    def _handle_packet(self, pkt: bytes, dev: Any, ep_out: Any) -> None:
        magic = pkt[4:8]
        if magic == MAGIC_PING:
            with contextlib.suppress(Exception):
                dev.write(ep_out.bEndpointAddress, pkt, timeout=1000)
            return

        if magic == MAGIC_SYNC and len(pkt) >= 28:
            clock_ref = struct.unpack_from("<Q", pkt, 8)[0]
            sub = pkt[16:20]
            corr = pkt[20:28]
            payload = pkt[28:]

            if sub == SUB_CWPA and len(payload) >= 8:
                dev_audio_ref = struct.unpack_from("<Q", payload, 0)[0]
                local_audio_ref = dev_audio_ref + 0x1000
                hpd1 = self._build_hpd1_packet()
                with contextlib.suppress(Exception):
                    dev.write(ep_out.bEndpointAddress, hpd1, timeout=1000)
                    dev.write(ep_out.bEndpointAddress, self._build_sync_reply(corr, struct.pack("<Q", local_audio_ref)), timeout=1000)
                    dev.write(ep_out.bEndpointAddress, self._build_hpa1_packet(dev_audio_ref), timeout=1000)
            elif sub == SUB_AFMT:
                err_dict = self._encode_strk_dict([("Error", ("u32", 0))])
                with contextlib.suppress(Exception):
                    dev.write(ep_out.bEndpointAddress, self._build_sync_reply(corr, err_dict), timeout=1000)
            elif sub == b"prvc" and len(payload) >= 8:  # CVRP
                dev_video_ref = struct.unpack_from("<Q", payload, 0)[0]
                self._video_need_pkt = self._build_need_packet(dev_video_ref)
                local_video_ref = dev_video_ref + 0x1000AF
                with contextlib.suppress(Exception):
                    dev.write(ep_out.bEndpointAddress, self._build_need_packet(dev_video_ref), timeout=1000)
                    dev.write(ep_out.bEndpointAddress, self._build_sync_reply(corr, struct.pack("<Q", local_video_ref)), timeout=1000)
            elif sub == b"kolc":  # CLOK
                local_clk = clock_ref + 0x10000
                with contextlib.suppress(Exception):
                    dev.write(ep_out.bEndpointAddress, self._build_sync_reply(corr, struct.pack("<Q", local_clk)), timeout=1000)
            elif sub == b"emit":  # TIME
                ns = time.monotonic_ns()
                cmtime = struct.pack("<qIIq", ns, 1_000_000_000, 1, 0)
                with contextlib.suppress(Exception):
                    dev.write(ep_out.bEndpointAddress, self._build_sync_reply(corr, cmtime), timeout=1000)
            elif sub == b"weks":  # SKEW
                with contextlib.suppress(Exception):
                    dev.write(ep_out.bEndpointAddress, self._build_sync_reply(corr, struct.pack("<d", 48000.0)), timeout=1000)
            elif sub[:3] == SUB_OG or sub == b" !go" or sub == b" !og":
                with contextlib.suppress(Exception):
                    dev.write(ep_out.bEndpointAddress, self._build_sync_reply(corr, b"\x00" * 8), timeout=1000)
            elif sub == b"pots":  # STOP
                with contextlib.suppress(Exception):
                    dev.write(ep_out.bEndpointAddress, self._build_sync_reply(corr, b"\x00" * 8), timeout=1000)
            return

        if magic == MAGIC_ASYN and len(pkt) >= 20:
            sub = pkt[16:20]
            if sub == SUB_FEED:
                sbuf = pkt[20:]
                self._extract_fdsc_sps_pps(sbuf)
                # Locate 'tads' ('sdat') sample data inside CMSampleBuffer
                sdat_pos = sbuf.find(b"tads")
                if sdat_pos >= 4:
                    slen = struct.unpack_from("<I", sbuf, sdat_pos - 4)[0]
                    if 8 <= slen <= len(sbuf) - (sdat_pos - 4):
                        sample_bytes = sbuf[sdat_pos + 4 : sdat_pos - 4 + slen]
                        self._decode_annexb(length_prefixed_to_annexb(sample_bytes, 4))
                if getattr(self, "_video_need_pkt", None):
                    with contextlib.suppress(Exception):
                        dev.write(ep_out.bEndpointAddress, self._video_need_pkt, timeout=1000)

    def _worker_loop(self, udid: Optional[str]) -> None:
        dev = None
        qt_intf = None
        try:
            dev, qt_intf, ep_in, ep_out = self._open_qt_device(udid)
            self._stats.state = "connecting"
            self._stats.message = "Da mo kenh Valeria USB, dang bat tay..."
            # Send initial ping if device is already waiting on config 5
            ping_pkt = bytes.fromhex("10000000676e69700000000001000000")
            with contextlib.suppress(Exception):
                dev.write(ep_out.bEndpointAddress, ping_pkt, timeout=1000)
            rx_buf = bytearray()
            while not self._stop_event.is_set():
                try:
                    chunk = dev.read(ep_in.bEndpointAddress, 65536, timeout=300)
                except Exception as exc:
                    if "timed out" in str(exc).lower() or "10060" in str(exc):
                        continue
                    raise
                if chunk:
                    rx_buf.extend(bytes(chunk))
                    for pkt in extract_cmio_chunks(rx_buf):
                        self._handle_packet(pkt, dev, ep_out)
        except Exception as exc:
            logger.warning("QuickTimeUSBBackend error: %s", exc)
            self._stats.state = "error"
            self._stats.error = str(exc)
            self._stats.message = "Loi QuickTime USB"
        finally:
            if dev is not None:
                import usb.util

                if qt_intf is not None:
                    with contextlib.suppress(Exception):
                        usb.util.release_interface(dev, qt_intf.bInterfaceNumber)
                with contextlib.suppress(Exception):
                    dev.ctrl_transfer(CTRL_REQTYPE_VENDOR_OUT, CTRL_QT_ENABLE, 0x00, 0x00, b"", timeout=1500)
                with contextlib.suppress(Exception):
                    usb.util.dispose_resources(dev)
