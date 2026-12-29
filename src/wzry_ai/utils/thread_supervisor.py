"""Cooperative worker lifetime, heartbeats and bounded restart policy."""

from __future__ import annotations

from dataclasses import dataclass, field
import threading
import time
from typing import Callable

from wzry_ai.utils.logging_utils import get_logger

logger = get_logger(__name__)


@dataclass
class ManagedThread:
    name: str
    target: Callable
    args: tuple = ()
    kwargs: dict = field(default_factory=dict)
    daemon: bool = True
    max_restarts: int = 2
    cooldown: float = 1.0
    restart_count: int = 0
    last_restart_time: float = -float("inf")
    heartbeat: float = 0
    thread: threading.Thread | None = None
    error: str = ""

    def beat(self):
        self.heartbeat = time.monotonic()

    def _run(self):
        self.beat()
        try:
            self.target(*self.args, **self.kwargs)
        except Exception as exc:
            self.error = str(exc)
            logger.exception("工作线程异常退出 %s", self.name)

    def create_thread(self):
        if self.is_alive():
            raise RuntimeError(f"线程已在运行 {self.name}")
        self.thread = threading.Thread(target=self._run, daemon=self.daemon, name=self.name)
        return self.thread

    def is_alive(self):
        return self.thread is not None and self.thread.is_alive()

    def can_restart(self):
        return (
            not self.is_alive()
            and self.restart_count < self.max_restarts
            and time.monotonic() - self.last_restart_time >= self.cooldown
        )


class ThreadSupervisor:
    def __init__(self):
        self._threads: list[ManagedThread] = []
        self._started = False
        self.stop_event = threading.Event()

    def register(self, name, target, args=(), kwargs=None, daemon=True, max_restarts=2, cooldown=1.0):
        if self._started or any(t.name == name for t in self._threads):
            raise RuntimeError(f"不能重复注册或运行中注册 {name}")
        item = ManagedThread(name, target, args, kwargs or {}, daemon, max_restarts, cooldown)
        self._threads.append(item)
        return item

    def start_all(self):
        if self._started or any(t.is_alive() for t in self._threads):
            raise RuntimeError("监督器仍在运行")
        self.stop_event.clear()
        self._started = True
        try:
            for worker in self._threads:
                worker.create_thread().start()
        except BaseException:
            self.stop_all()
            raise

    def check_and_restart(self):
        restarted = []
        if not self._started or self.stop_event.is_set():
            return restarted
        for worker in self._threads:
            if worker.can_restart():
                worker.restart_count += 1
                worker.last_restart_time = time.monotonic()
                worker.create_thread().start()
                restarted.append(worker.name)
        return restarted

    def get_status(self):
        now = time.monotonic()
        return [
            dict(
                name=t.name,
                alive=t.is_alive(),
                restart_count=t.restart_count,
                max_restarts=t.max_restarts,
                age=round(now - t.heartbeat, 3) if t.heartbeat else None,
                error=t.error,
            )
            for t in self._threads
        ]

    def stop_all(self, timeout=2.0):
        self._started = False
        self.stop_event.set()
        deadline = time.monotonic() + timeout
        for t in self._threads:
            if t.is_alive() and t.thread is not threading.current_thread():
                t.thread.join(max(0, deadline - time.monotonic()))
        stuck = [t.name for t in self._threads if t.is_alive()]
        if stuck:
            logger.error("以下线程未退出，禁止重新绑定设备 %s", stuck)
        return stuck

    def reset(self):
        if self.stop_all():
            raise RuntimeError("仍有工作线程未退出")
        self._threads.clear()
