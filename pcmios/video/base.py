"""Base types and interface for iPhone video capture backends."""

from __future__ import annotations

import abc
from dataclasses import dataclass, field
from typing import Optional
from PIL import Image


@dataclass
class VideoFrame:
    """Single decoded video frame ready for viewport rendering."""

    image: Image.Image
    width: int
    height: int
    timestamp: float
    source: str
    rotation_deg: int = 0


@dataclass
class VideoStats:
    """Live telemetry for the active video stream."""

    backend: str = "idle"
    state: str = "disconnected"  # disconnected | connecting | streaming | error
    fps: float = 0.0
    width: int = 0
    height: int = 0
    latency_ms: float = 0.0
    frames_total: int = 0
    message: str = ""
    error: str = ""


class VideoBackend(abc.ABC):
    """Abstract base class for USB/CoreDevice/Demo video capture backends."""

    kind: str = "base"

    def __init__(self) -> None:
        self._latest_frame: Optional[VideoFrame] = None
        self._stats = VideoStats(backend=self.kind)

    @property
    def stats(self) -> VideoStats:
        return self._stats

    def latest_frame(self) -> Optional[VideoFrame]:
        return self._latest_frame

    @abc.abstractmethod
    async def start(self, udid: Optional[str] = None) -> None:
        """Start streaming frames in background tasks/threads."""

    @abc.abstractmethod
    async def stop(self) -> None:
        """Stop streaming and release device/USB resources."""
