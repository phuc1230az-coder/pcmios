"""Local simulator touch backend for testing keymaps and X/Y mouse sensitivity without an iPhone."""

from __future__ import annotations

from typing import Any, Optional

from pcmios.input_backends.base import TouchBackend, TouchBackendStatus
from pcmios.models import TouchContact


class SimulatorTouchBackend(TouchBackend):
    """Records touch reports in memory so the UI can display live finger dots."""

    kind = "simulator"

    def __init__(self) -> None:
        super().__init__()
        self.last_contacts: list[TouchContact] = []
        self.total_reports = 0

    async def connect(
        self,
        udid: Optional[str] = None,
        *,
        rsd: Any = None,
        stream_active: bool = False,
    ) -> None:
        self.status = TouchBackendStatus(
            backend=self.kind,
            connected=True,
            authenticated=True,
            message="Mo phong cam ung (hien thi cham tren man hinh PC)",
        )

    async def disconnect(self) -> None:
        self.last_contacts.clear()
        self.status.connected = False

    async def send_contacts(self, contacts: list[TouchContact]) -> None:
        self.last_contacts = list(contacts)
        self.total_reports += 1
