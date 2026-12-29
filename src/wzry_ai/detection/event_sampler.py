"""Bounded live event detection, isolated from the movement/health deadline."""

from __future__ import annotations

from dataclasses import dataclass
import logging
from threading import Condition
from time import perf_counter
from typing import Callable

from wzry_ai.runtime.contracts import Event

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Result:
    at: float
    duration_ms: float
    status: str
    events: tuple[Event, ...]


class EventSampler:
    """Single pending image, single result, no transport or permission grant.

    A job already running may outlive a transition. Only a matching epoch can
    publish its result. The consumer additionally checks source clock age.
    """

    def __init__(self, supervisor, detect: Callable, period: float):
        self.detect = detect
        self.period = period
        self.stop = supervisor.stop_event
        self.condition = Condition()
        self.epoch = 0
        self.context = None
        self.generation = None
        self.last_request = None
        self.minimum_at = 0.0
        self.pending = None
        self.completed = None
        self.failures = 0
        self.worker = supervisor.register("events", self._run, max_restarts=0)

    def invalidate(self, minimum_at):
        with self.condition:
            self.minimum_at = max(minimum_at, self.minimum_at)
            self._switch(None)

    def _switch(self, context):
        self.context = context
        self.epoch += 1
        self.pending = None
        self.completed = None
        self.last_request = None

    def sample(self, frame, image, context):
        with self.condition:
            if self.stop.is_set() or frame.at < self.minimum_at:
                return None, "skipped"
            if self.generation != frame.generation:
                self.generation = frame.generation
                self.failures = 0
                self._switch(context)
            elif self.context != context:
                # Identity flicker must not defeat the configured rate limit.
                previous = self.last_request
                self._switch(context)
                self.last_request = previous
            result = self.completed
            self.completed = None
            if self.failures >= 3 or self.worker.error:
                return result, "unavailable"
            if self.last_request is None or frame.at - self.last_request >= self.period - 1e-7:
                self.last_request = frame.at
                # Layout.normalize and the detector do not mutate the source.
                # A view retains just this frame until replaced or consumed.
                view = image.view()
                view.setflags(write=False)
                self.pending = (self.epoch, frame.at, view)
                self.condition.notify()
            if result is None:
                return None, "skipped"
            if result.status == "error":
                return result, "error"
            if not 0 <= frame.at - result.at <= 0.5:
                return result, "expired"
            return result, result.status

    def _run(self):
        while not self.stop.is_set():
            self.worker.beat()
            with self.condition:
                if self.pending is None:
                    self.condition.wait(0.05)
                    continue
                epoch, at, image = self.pending
                self.pending = None
            start = perf_counter()
            try:
                events = tuple(self.detect(image))
                status = "ok"
            except Exception as exc:
                logger.warning("事件检测失败 (%s)，主检测继续", type(exc).__name__)
                events = ()
                status = "error"
            finally:
                del image
            elapsed = round((perf_counter() - start) * 1000, 3)
            with self.condition:
                if self.stop.is_set() or epoch != self.epoch:
                    continue
                self.failures = self.failures + 1 if status == "error" else 0
                if self.failures >= 3:
                    self.pending = None
                self.completed = Result(at, elapsed, status, events)
                self.condition.notify_all()
