"""One bounded latest-frame slot. Every subscriber owns its cursor."""

from __future__ import annotations

from dataclasses import dataclass, field
from hashlib import sha256
from math import isfinite
from threading import Condition
from time import monotonic
from typing import Any
from uuid import uuid4


@dataclass(frozen=True)
class Frame:
    number: int
    at: float
    image: Any = field(repr=False, compare=False)
    generation: int = 1
    session: str = ""
    device: str = ""

    @property
    def size(self):
        return self.image.shape[1::-1]


class FrameHub:
    def __init__(self, device: str, clock=monotonic):
        self.session = uuid4().hex
        self.device = sha256((self.session + device).encode()).hexdigest()[:12]
        self._clock = clock
        self._condition = Condition()
        self._last: Frame | None = None
        self.generation = 1
        self.count = 0
        self.closed = False

    def publish(self, image, generation: int, *, at: float | None = None) -> bool:
        if image is None or image.ndim != 3 or image.shape[2] != 3 or image.size == 0:
            return False
        at = self._clock() if at is None else at
        if not isfinite(at) or at < 0:
            return False
        owned = image.copy()
        owned.setflags(write=False)
        with self._condition:
            if self.closed or generation != self.generation or (self._last and at < self._last.at):
                return False
            self.count += 1
            self._last = Frame(self.count, at, owned, generation, self.session, self.device)
            self._condition.notify_all()
            return True

    def subscribe(self):
        return Cursor(self)

    @property
    def latest(self) -> Frame | None:
        with self._condition:
            return self._last

    def invalidate(self) -> int:
        """Invalidate callbacks captured by an old source without reusing a frame number."""
        with self._condition:
            self.generation += 1
            self._last = None
            self._condition.notify_all()
            return self.generation

    def close(self):
        with self._condition:
            self.closed = True
            self._last = None
            self._condition.notify_all()


class Cursor:
    def __init__(self, hub: FrameHub):
        self.hub = hub
        self.number = 0
        self.skipped = 0

    def read(self, timeout: float = 0.0) -> Frame | None:
        hub = self.hub
        with hub._condition:
            ready = hub._condition.wait_for(
                lambda: hub.closed or (hub._last is not None and hub._last.number > self.number), timeout
            )
            if not ready or hub.closed:
                return None
            frame = hub._last
            self.skipped += max(0, frame.number - self.number - 1)
            self.number = frame.number
            return frame
