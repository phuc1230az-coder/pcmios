"""WebDriverAgent (WDA) over USB (usbmuxd port 8100) multi-touch backend for iOS 15-26.x."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import socket
import time
from typing import Any, Optional

import httpx

from pcmios.input_backends.base import TouchBackend, TouchBackendStatus
from pcmios.models import TouchContact, device_to_pixels

logger = logging.getLogger(__name__)


class _UsbTcpForwarder:
    """Lightweight local TCP -> usbmuxd device port 8100 bridge."""

    def __init__(self, udid: Optional[str], remote_port: int = 8100) -> None:
        self.udid = udid
        self.remote_port = remote_port
        self._server: Optional[asyncio.AbstractServer] = None
        self.local_port: int = 0
        self._tasks: set[asyncio.Task[None]] = set()

    async def start(self) -> int:
        self._server = await asyncio.start_server(self._handle_client, "127.0.0.1", 0)
        sock = self._server.sockets[0]
        self.local_port = int(sock.getsockname()[1])
        return self.local_port

    async def stop(self) -> None:
        for t in list(self._tasks):
            t.cancel()
        self._tasks.clear()
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
            self._server = None

    async def _handle_client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        from pymobiledevice3 import usbmux

        mux_sock: Optional[socket.socket] = None
        try:
            dev = await usbmux.select_device(self.udid)
            if dev is None:
                writer.close()
                return
            mux_sock = await dev.connect(self.remote_port)
            mux_sock.setblocking(False)
            rem_reader, rem_writer = await asyncio.open_connection(sock=mux_sock)

            async def pipe(src: asyncio.StreamReader, dst: asyncio.StreamWriter) -> None:
                try:
                    while data := await src.read(65536):
                        dst.write(data)
                        await dst.drain()
                except Exception:
                    pass
                finally:
                    with contextlib.suppress(Exception):
                        dst.close()

            t1 = asyncio.create_task(pipe(reader, rem_writer))
            t2 = asyncio.create_task(pipe(rem_reader, writer))
            self._tasks.update({t1, t2})
            await asyncio.gather(t1, t2, return_exceptions=True)
        except Exception:
            with contextlib.suppress(Exception):
                writer.close()
            if mux_sock is not None:
                with contextlib.suppress(Exception):
                    mux_sock.close()


class WDAUSBBackend(TouchBackend):
    """Multi-touch W3C Actions backend talking to WebDriverAgent over USB port 8100."""

    kind = "wda_usb"

    def __init__(self, remote_port: int = 8100) -> None:
        super().__init__()
        self.remote_port = remote_port
        self._forwarder: Optional[_UsbTcpForwarder] = None
        self._client: Optional[httpx.AsyncClient] = None
        self._session_id: Optional[str] = None
        self._win_w = 414
        self._win_h = 896
        self._last_size_check = 0.0
        self._down_fingers: set[int] = set()

    @property
    def requires_portrait_coords(self) -> bool:
        return self._win_h > self._win_w

    async def connect(
        self,
        udid: Optional[str] = None,
        *,
        rsd: Any = None,
        stream_active: bool = False,
    ) -> None:
        await self.disconnect()
        try:
            self._forwarder = _UsbTcpForwarder(udid, self.remote_port)
            port = await self._forwarder.start()
            base_url = f"http://127.0.0.1:{port}"
            self._client = httpx.AsyncClient(
                base_url=base_url,
                timeout=2.5,
                limits=httpx.Limits(max_connections=4, max_keepalive_connections=2),
            )

            # Check WDA status; fall back to direct localhost:8100 if user ran iproxy manually
            try:
                r = await self._client.get("/status")
                r.raise_for_status()
            except Exception:
                await self._client.aclose()
                self._client = httpx.AsyncClient(base_url=f"http://127.0.0.1:{self.remote_port}", timeout=3.0)
                r = await self._client.get("/status")
                r.raise_for_status()

            status_json = r.json()
            self._session_id = status_json.get("sessionId")
            if not self._session_id:
                sr = await self._client.post("/session", json={"capabilities": {}})
                sr.raise_for_status()
                self._session_id = sr.json().get("sessionId") or sr.json().get("value", {}).get("sessionId")

            if self._session_id:
                with contextlib.suppress(Exception):
                    wr = await self._client.get(f"/session/{self._session_id}/window/size")
                    val = wr.json().get("value", {})
                    self._win_w = int(val.get("width", 414))
                    self._win_h = int(val.get("height", 896))

            self.status = TouchBackendStatus(
                backend=self.kind,
                connected=True,
                authenticated=True,
                message=f"WDA USB san sang ({self._win_w}x{self._win_h} pt)",
            )
        except Exception as exc:
            logger.warning("WDAUSBBackend connect failed: %s", exc)
            self.status = TouchBackendStatus(
                backend=self.kind,
                connected=False,
                authenticated=False,
                message="Chua thay WebDriverAgent tren port 8100",
                error=str(exc),
            )
            await self.disconnect()

    async def disconnect(self) -> None:
        self._down_fingers.clear()
        self._session_id = None
        if self._client is not None:
            with contextlib.suppress(Exception):
                await self._client.aclose()
            self._client = None
        if self._forwarder is not None:
            with contextlib.suppress(Exception):
                await self._forwarder.stop()
            self._forwarder = None
        self.status.connected = False

    async def send_contacts(self, contacts: list[TouchContact]) -> None:
        if self._client is None or not self._session_id or not contacts:
            return
        now = time.monotonic()
        if now - self._last_size_check >= 2.0:
            self._last_size_check = now
            with contextlib.suppress(Exception):
                wr = await self._client.get(f"/session/{self._session_id}/window/size", timeout=0.6)
                val = wr.json().get("value", {})
                w = int(val.get("width", 0))
                h = int(val.get("height", 0))
                if w > 0 and h > 0:
                    self._win_w = w
                    self._win_h = h
        actions: list[dict[str, Any]] = []
        for c in contacts:
            px, py = device_to_pixels(c.x, c.y, self._win_w, self._win_h)
            fid = c.finger_id
            steps: list[dict[str, Any]] = []
            if c.touching:
                if fid not in self._down_fingers:
                    steps.append({"type": "pointerMove", "duration": 0, "x": px, "y": py})
                    steps.append({"type": "pointerDown", "button": 0})
                    self._down_fingers.add(fid)
                else:
                    steps.append({"type": "pointerMove", "duration": 0, "x": px, "y": py})
            else:
                if fid in self._down_fingers:
                    steps.append({"type": "pointerMove", "duration": 0, "x": px, "y": py})
                    steps.append({"type": "pointerUp", "button": 0})
                    self._down_fingers.discard(fid)
            if steps:
                actions.append(
                    {
                        "type": "pointer",
                        "id": f"finger{fid}",
                        "parameters": {"pointerType": "touch"},
                        "actions": steps,
                    }
                )
        if not actions:
            return
        with contextlib.suppress(Exception):
            await self._client.post(f"/session/{self._session_id}/actions", json={"actions": actions})

    async def press_button(self, name: str) -> None:
        if self._client is None:
            return
        wda_map = {
            "home": "home",
            "volume-up": "volumeUp",
            "volume-down": "volumeDown",
        }
        btn = wda_map.get(name)
        if btn:
            with contextlib.suppress(Exception):
                await self._client.post("/wda/pressButton", json={"name": btn})

    async def send_text(self, text: str) -> None:
        if self._client is None or not self._session_id or not text:
            return
        with contextlib.suppress(Exception):
            await self._client.post(f"/session/{self._session_id}/wda/keys", json={"value": list(text)})
