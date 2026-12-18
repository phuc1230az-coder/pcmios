"""AirPlay 60 FPS H.264 Screen Mirroring receiver backend via UxPlay + PyAV."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import queue
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Optional

import av
from PIL import Image

from pcmios.video.base import VideoBackend, VideoFrame, VideoStats

logger = logging.getLogger(__name__)


def find_airplay_runtime_dir() -> Optional[Path]:
    """Locate the bundled ``runtime/AirPlay`` directory containing ``UxPlay.exe``."""
    candidates: list[Path] = [
        Path.cwd() / "runtime" / "AirPlay",
        Path(__file__).resolve().parents[2] / "runtime" / "AirPlay",
    ]
    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).resolve().parent
        candidates.insert(0, exe_dir / "runtime" / "AirPlay")
        if hasattr(sys, "_MEIPASS"):
            candidates.append(Path(getattr(sys, "_MEIPASS")) / "runtime" / "AirPlay")
    for p in candidates:
        if (p / "UxPlay.exe").is_file():
            return p
    return None


def parse_rtp_packet(pkt: bytes) -> Optional[tuple[bool, int, bytes]]:
    """Parse RFC 3550 RTP packet -> ``(marker, timestamp, payload)`` or ``None``."""
    if len(pkt) < 12 or (pkt[0] >> 6) != 2:
        return None
    csrc_cnt = pkt[0] & 0x0F
    off = 12 + csrc_cnt * 4
    if off > len(pkt):
        return None
    if pkt[0] & 0x10:  # extension header
        if off + 4 > len(pkt):
            return None
        ext_words = struct.unpack_from(">H", pkt, off + 2)[0]
        off += 4 + ext_words * 4
    end = len(pkt)
    if pkt[0] & 0x20:  # padding
        pad = pkt[-1]
        if pad == 0 or pad > end - off:
            return None
        end -= pad
    if off >= end:
        return None
    marker = bool(pkt[1] & 0x80)
    ts = struct.unpack_from(">I", pkt, 4)[0]
    return marker, ts, pkt[off:end]


def depacketize_h264(payload: bytes, fu_buf: bytearray, nal_out: list[bytes]) -> None:
    """RFC 6184 RTP/H.264 depacketizer (Single NALU, STAP-A=24, FU-A=28)."""
    if not payload:
        return
    nal_type = payload[0] & 0x1F
    if 1 <= nal_type <= 23:
        nal_out.append(payload)
    elif nal_type == 24:  # STAP-A
        pos = 1
        while pos + 2 <= len(payload):
            sz = struct.unpack_from(">H", payload, pos)[0]
            pos += 2
            if sz <= 0 or pos + sz > len(payload):
                break
            nal_out.append(payload[pos : pos + sz])
            pos += sz
    elif nal_type == 28 and len(payload) >= 2:  # FU-A
        fu_ind = payload[0]
        fu_hdr = payload[1]
        start = bool(fu_hdr & 0x80)
        end = bool(fu_hdr & 0x40)
        orig_type = fu_hdr & 0x1F
        if start:
            fu_buf[:] = bytes([(fu_ind & 0xE0) | orig_type]) + payload[2:]
        else:
            if fu_buf:
                fu_buf.extend(payload[2:])
        if end and fu_buf:
            nal_out.append(bytes(fu_buf))
            fu_buf.clear()


class AirPlayReceiverBackend(VideoBackend):
    """Receives hardware-encoded 60 FPS AirPlay H.264 video via UxPlay + PyAV."""

    kind = "airplay"

    def __init__(self, receiver_name: str = "PCMIOS") -> None:
        super().__init__()
        self.receiver_name = receiver_name
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._proc: Optional[subprocess.Popen[bytes]] = None
        self._sock: Optional[socket.socket] = None
        self._codec: Optional[Any] = None
        self._fps_times: list[float] = []
        self.client_active: bool = False

    async def start(self, udid: Optional[str] = None) -> None:
        await self.stop()
        self._stop_event.clear()
        self._stats = VideoStats(
            backend=self.kind,
            state="connecting",
            message="Khoi dong AirPlay 60FPS: Tren iPhone chon Phan chieu man hinh -> PCMIOS",
        )
        self._thread = threading.Thread(
            target=self._worker,
            name="pcmios-airplay",
            daemon=True,
        )
        self._thread.start()

    async def stop(self) -> None:
        self._stop_event.set()
        if self._sock is not None:
            with contextlib.suppress(Exception):
                self._sock.close()
        if self._proc is not None:
            with contextlib.suppress(Exception):
                self._proc.terminate()
        if self._thread and self._thread.is_alive():
            await asyncio.to_thread(self._thread.join, 2.5)
        self._thread = None
        if self._proc is not None:
            with contextlib.suppress(Exception):
                self._proc.kill()
            self._proc = None
        self._sock = None
        self._latest_frame = None
        self.client_active = False
        self._stats.state = "disconnected"

    def _decode_au(self, nals: list[bytes]) -> None:
        if not nals:
            return
        if self._codec is None:
            self._codec = av.CodecContext.create("h264", "r")
            self._codec.thread_type = "SLICE"
            self._codec.flags |= av.codec.context.Flags.low_delay
            self._codec.open()
        annexb = b"".join(b"\x00\x00\x00\x01" + n for n in nals)
        try:
            frames = self._codec.decode(av.Packet(annexb))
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
            self.client_active = True
            self._stats.state = "streaming"
            self._stats.width = img.width
            self._stats.height = img.height
            self._stats.fps = float(len(self._fps_times))
            self._stats.frames_total += 1
            self._stats.message = f"AirPlay {img.width}x{img.height}"
            self._stats.error = ""

    def _worker(self) -> None:
        try:
            rt = find_airplay_runtime_dir()
            if rt is None:
                raise RuntimeError("Khong tim thay thu muc runtime/AirPlay/UxPlay.exe")

            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 8 * 1024 * 1024)
            sock.bind(("127.0.0.1", 0))
            sock.settimeout(0.15)
            self._sock = sock
            port = sock.getsockname()[1]

            env = os.environ.copy()
            sys32 = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32")
            env["PATH"] = f"{rt};{sys32}"
            gst_plugins = str(rt / "lib" / "gstreamer-1.0")
            env["GST_PLUGIN_PATH"] = gst_plugins
            env["GST_PLUGIN_PATH_1_0"] = gst_plugins
            env["GST_PLUGIN_SYSTEM_PATH"] = ""
            env["GST_PLUGIN_SYSTEM_PATH_1_0"] = ""
            env["GST_REGISTRY_1_0"] = os.path.join(tempfile.gettempdir(), "pcmios-gst-registry.bin")
            env["GST_REGISTRY_FORK"] = "no"

            vrtp = f"pt=96 mtu=16384 config-interval=1 ! udpsink host=127.0.0.1 port={port} sync=false async=false"
            flags = 0x08000000 if sys.platform == "win32" else 0
            self._proc = subprocess.Popen(
                [
                    str(rt / "UxPlay.exe"),
                    "-n",
                    self.receiver_name,
                    "-nh",
                    "-s",
                    "1920x1080@60",
                    "-fps",
                    "60",
                    "-vrtp",
                    vrtp,
                    "-as",
                    "0",
                    "-vs",
                    "fakesink",
                    "-nofreeze",
                ],
                cwd=str(rt),
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                creationflags=flags,
            )

            def _drain_stdout(proc: subprocess.Popen[bytes]) -> None:
                if proc.stdout is None:
                    return
                try:
                    for raw_line in iter(proc.stdout.readline, b""):
                        line = raw_line.decode("utf-8", errors="ignore").strip()
                        if not line:
                            continue
                        logger.info("UxPlay: %s", line)
                        low = line.lower()
                        if "raop_rtp_mirror" in low or "begin video" in low:
                            self.client_active = True
                        elif "connection closed" in low or "resetting" in low or "stop mirroring" in low:
                            self.client_active = False
                except Exception:
                    pass

            threading.Thread(target=_drain_stdout, args=(self._proc,), name="pcmios-uxplay-log", daemon=True).start()

            pkt_q: queue.SimpleQueue[Optional[bytes]] = queue.SimpleQueue()

            def _recv_udp() -> None:
                while not self._stop_event.is_set():
                    try:
                        data, _ = sock.recvfrom(65536)
                        pkt_q.put(data)
                    except socket.timeout:
                        continue
                    except OSError:
                        break
                pkt_q.put(None)

            threading.Thread(target=_recv_udp, name="pcmios-airplay-udp", daemon=True).start()

            fu_buf = bytearray()
            au_nals: list[bytes] = []
            last_ts: Optional[int] = None
            expected_seq: Optional[int] = None

            while not self._stop_event.is_set():
                if self._proc.poll() is not None:
                    raise RuntimeError(f"UxPlay thoat voi ma {self._proc.returncode}")
                try:
                    pkt = pkt_q.get(timeout=0.15)
                except queue.Empty:
                    continue
                if pkt is None:
                    break
                parsed = parse_rtp_packet(pkt)
                if parsed is None:
                    continue
                seq = struct.unpack_from(">H", pkt, 2)[0]
                if expected_seq is not None and seq != expected_seq:
                    # Drop partial fragmented NAL/AU on UDP loss instead of flashing corrupted macroblocks
                    fu_buf.clear()
                    au_nals.clear()
                expected_seq = (seq + 1) & 0xFFFF

                marker, ts, payload = parsed
                if last_ts is not None and ts != last_ts:
                    fu_buf.clear()
                    if au_nals:
                        self._decode_au(au_nals)
                        au_nals.clear()
                last_ts = ts
                depacketize_h264(payload, fu_buf, au_nals)
                if marker and au_nals:
                    self._decode_au(au_nals)
                    au_nals.clear()
        except Exception as exc:
            logger.exception("AirPlayReceiverBackend error: %s", exc)
            self._stats.state = "error"
            self._stats.error = str(exc)
            self._stats.message = "Loi AirPlay 60FPS"
        finally:
            if self._proc is not None:
                with contextlib.suppress(Exception):
                    self._proc.terminate()
            if self._sock is not None:
                with contextlib.suppress(Exception):
                    self._sock.close()
