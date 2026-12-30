"""A single ordered decision/writer loop and bounded latest-only perception."""

from __future__ import annotations

from collections import Counter, deque
from contextlib import ExitStack
from pathlib import Path
from queue import Empty, Full, Queue, SimpleQueue
from threading import Event
from time import monotonic

from wzry_ai.control.dispatch import Dispatcher
from wzry_ai.replay.player import Preview
from wzry_ai.replay.trace import TraceWriter, Step

COMMANDS = {"pause", "resume", "observe", "stop", "preview_raw", "preview_overlay"}


class Commands:
    """Append-only, session-specific GUI channel. No command can grant device access."""

    def __init__(self, path=None):
        self.path = Path(path) if path else None
        self.offset = 0
        self.direct = SimpleQueue()

    def send(self, command):
        if command not in COMMANDS:
            raise ValueError("无法通过消息授予执行权限")
        if self.path:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("ab") as f:
                f.write((command + "\n").encode())
        else:
            self.direct.put(command)

    def poll(self):
        result = []
        while not self.direct.empty():
            result.append(self.direct.get())
        if self.path and self.path.is_file():
            with self.path.open("rb") as f:
                f.seek(self.offset)
                for line in f:
                    if not line.endswith(b"\n"):
                        break
                    self.offset += len(line)
                    cmd = line.strip().decode("ascii", "ignore")
                    if cmd in COMMANDS:
                        result.append(cmd)
        return result


def _percentiles(numbers):
    import numpy as np

    return {
        "n": len(numbers),
        **{
            f"p{q}": round(float(np.percentile(numbers, q)), 3) if numbers else None
            for q in (50, 95, 99)
        },
    }


class Session:
    """The worker may drop frames. It never receives an input grant."""

    def __init__(
        self,
        services,
        vision,
        layout,
        *,
        engine,
        transport,
        trace=None,
        commands=None,
        demo=None,
        stream_timeout=3.0,
        worker_timeout=12.0,
        retries=2,
    ):
        self.services = services
        self.hub = services.hub
        self.vision = vision
        self.layout = layout
        self.engine = engine
        self.trace = trace
        self.trace_created = False
        self.commands = commands or Commands()
        self.writer = Dispatcher(services.gate, transport, layout, self.hub.generation)
        self.supervisor = services.thread_supervisor
        self.results = Queue(maxsize=1)
        self.paused = Event()
        self.preview_raw = False
        self.stop = self.supervisor.stop_event
        self.cursor = self.hub.subscribe()
        self.resume_at = 0.0
        self.demo = demo
        self.stream_timeout = stream_timeout
        self.worker_timeout = worker_timeout
        self.retries = retries
        self.counts = Counter()
        self.latency = deque(maxlen=10000)
        self.durations = {}
        self.releases = []
        self._last_release = None
        self._last_alert = ""
        self.finish_reason = ""
        self.worker = self.supervisor.register("perception", self._perceive, cooldown=0.15)
        enable_events = getattr(vision, "enable_live_events", None)
        self.sampler = enable_events(self.supervisor) if enable_events else None
        self.resources = {
            **engine.resources,
            "perception": getattr(vision, "resources", {}),
            "layout": layout.fingerprint,
            "anonymous_device": self.hub.device,
            "frame_source": services.source,
            "clock_basis": {"adb": "capture_start", "scrcpy": "decoded_callback"}.get(
                services.source, "unknown"
            ),
        }
        if demo:
            if services.gate.options.mode != "demo":
                raise ValueError("仅人工示范模式可以读取示范输入")
            self.supervisor.register("demo", demo.run, args=(self.stop,), max_restarts=0)

    def command(self, command):
        if command in {"pause", "stop", "observe"}:
            self.writer.gate.revoke()
        self.commands.direct.put(command)

    def _perceive(self):
        while not self.stop.is_set():
            self.worker.beat()
            frame = self.cursor.read(0.05)
            if frame is None or self.paused.is_set() or frame.at < self.resume_at:
                continue
            if frame.size != self.layout.video:
                self.writer.gate.revoke()
                self._last_alert = "画面尺寸变化，需要重新校准"
                self.stop.set()
                return
            obs = self.vision.observe(frame, self.layout)
            if (obs.frame, obs.generation, obs.layout, obs.at) != (
                frame.number,
                frame.generation,
                self.layout.fingerprint,
                frame.at,
            ):
                raise ValueError("帧与观测来源不匹配")
            while not self.stop.is_set():
                try:
                    self.results.put_nowait((frame, obs, monotonic()))
                    break
                except Full:
                    try:
                        self.results.get_nowait()
                        self.counts["overwritten"] += 1
                    except Empty:
                        pass

    def _commands(self):
        for cmd in self.commands.poll():
            if cmd in ("pause", "observe", "stop"):
                self.writer.stop()
            if cmd == "stop":
                self.finish_reason = self.finish_reason or "操作员停止控制"
                self.stop.set()
            elif cmd in {"preview_raw", "preview_overlay"}:
                self.preview_raw = cmd == "preview_raw"
            elif cmd == "pause":
                self.paused.set()
                if self.demo:
                    self.demo.enabled.clear()
                    self.demo.drain()
            elif cmd == "resume" and self.paused.is_set():
                self.resume_at = monotonic()
                if self.sampler is not None:
                    self.sampler.invalidate(self.resume_at)
                self.paused.clear()
                if self.demo:
                    self.demo.enabled.clear()

    def _remember_release(self):
        result = self.writer.last_release
        if result and result is not self._last_release:
            self.releases.append(result.outcome)
            self._last_release = result

    def _guard(self):
        self._commands()
        now = monotonic()
        self.writer.tick(now)
        self._remember_release()
        if self.stop.is_set():
            return
        guard = getattr(self.services, "practice_guard", None)
        if guard:
            if guard.error or now - guard.last_verified > 1.0:
                self.writer.stop()
                raise RuntimeError(guard.error or "游戏前台确认超时，已停止控制")
            if self.writer.gate.revoked and self.writer.gate.options.mode == "execute":
                self.stop.set()
                return
        if now - self.worker.heartbeat > self.worker_timeout:
            raise RuntimeError("检测线程心跳超时，已停止控制")
        if not self.worker.is_alive():
            self.writer.stop()
            if self.worker.restart_count >= self.worker.max_restarts:
                raise RuntimeError("检测线程异常退出，重试预算耗尽")
        self.supervisor.check_and_restart()
        if self.demo and not self.demo.alive:
            raise RuntimeError("示范输入源已断开，停止采集")
        latest = self.hub.latest
        last = latest.at if latest else self.started_source
        if guard and now - last > min(self.stream_timeout, 1.0):
            self.writer.stop()
            raise RuntimeError("单局练习断流，已停止控制")
        if now - last > self.stream_timeout:
            self.writer.stop()
            if self.counts["reconnects"] >= self.retries:
                raise RuntimeError("帧源持续断流，重连预算耗尽")
            self.services.reconnect()
            self.counts["reconnects"] += 1
            self.started_source = monotonic()

    def measure(self, key, value):
        self.durations.setdefault(key, deque(maxlen=10000)).append(value)

    def report(self):
        seconds = max(1e-6, monotonic() - self.started)
        return {
            **self.counts,
            "frames": self.counts["frames"],
            "sent": self.counts["sent"],
            "skipped": self.cursor.skipped,
            "source_frames": self.hub.count,
            "fps": round(self.counts["frames"] / seconds, 2),
            "source_fps": round(self.hub.count / seconds, 2),
            "latency_ms": _percentiles(self.latency),
            "stage_ms": {k: _percentiles(v) for k, v in self.durations.items()},
            "releases": len(self.releases),
            "unconfirmed_releases": self.releases.count("unconfirmed"),
            "workers": self.supervisor.get_status(),
            "revoked": self.writer.gate.revoked,
            "finish_reason": self.finish_reason,
            "clock_basis": self.resources["clock_basis"],
            "battle_online_rate": (
                round(self.counts["authorized_frames"] / self.counts["battle_frames"], 6)
                if self.counts["battle_frames"]
                else None
            ),
            "suspensions": self.writer.suspensions,
            "recoveries": self.writer.recoveries,
            "control": self.writer.status(),
            "input_drops": self.demo.dropped if self.demo else 0,
        }

    def run(self, *, max_frames=0, preview=None, duration=0):
        self.started = self.started_source = monotonic()
        trace = None
        try:
            with ExitStack() as stack:
                if self.trace:
                    trace = stack.enter_context(
                        TraceWriter(
                            self.trace,
                            self.resources,
                            mode=self.writer.gate.options.mode,
                            session=self.hub.session,
                        )
                    )
                    self.trace_created = True
                self.supervisor.start_all()
                while not self.stop.is_set():
                    self._guard()
                    if self.stop.is_set() or duration and monotonic() - self.started >= duration:
                        break
                    try:
                        due = getattr(self.writer.transport, "button_due", -1)
                        timeout = min(0.02, max(0.0, due - monotonic())) if due >= 0 else 0.02
                        frame, obs, ready = self.results.get(timeout=timeout)
                    except Empty:
                        continue
                    self._commands()
                    if (
                        self.paused.is_set()
                        or self.stop.is_set()
                        or frame.at < self.resume_at
                        or frame.generation != self.hub.generation
                        or frame.session != self.hub.session
                        or frame.device != self.hub.device
                    ):
                        continue
                    before = monotonic()
                    d = self.engine.step(obs)
                    guard = getattr(self.services, "practice_guard", None)
                    if guard:
                        if guard.error or monotonic() - guard.last_verified > 1.0:
                            self.writer.stop()
                            raise RuntimeError(guard.error or "前台确认超时")
                        self.finish_reason = guard.finish_reason(obs, d, self.engine.heroes)
                        if self.finish_reason:
                            self.writer.stop()
                            self.stop.set()
                            break
                    decided = monotonic()
                    self.measure("decision", 1000 * (decided - before))
                    self._commands()
                    if (
                        self.stop.is_set()
                        or self.paused.is_set()
                        or frame.at < self.resume_at
                        or frame.generation != self.hub.generation
                    ):
                        continue
                    receipts = self.writer.apply(obs, d)
                    self.engine.feedback(obs, receipts)
                    if (
                        self.writer.gate.options.mode == "execute"
                        and d.stage == "in_game"
                        and d.episode >= 1
                    ):
                        self.counts["battle_frames"] += 1
                        if self.writer.gate.allows("battle") and d.world.get("practice") is True:
                            self.counts["authorized_frames"] += 1
                    self._remember_release()
                    self.counts["frames"] += 1
                    self.counts["blocked"] += bool(d.blocked)
                    for r in receipts:
                        self.counts[r.outcome] += 1
                        self.counts["expired"] += r.reason == "expired"
                        if r.outcome == "sent":
                            self.latency.append(r.latency_ms)
                            self.measure("transport", r.duration_ms)
                    for k, v in obs.timing_ms.items():
                        self.measure(k, v)
                    self.measure("queue", 1000 * (before - ready))
                    self.measure("frame_to_decision", 1000 * (decided - obs.at))
                    if self.demo:
                        if d.stage == "in_game" and d.hero and d.state and not d.blocked:
                            self.demo.enabled.set()
                        else:
                            self.demo.enabled.clear()
                    inputs = self.demo.drain() if self.demo else ()
                    telemetry = {"decision_age_ms": round(max(0, 1000 * (decided - obs.at)), 3)}
                    if self.writer.gate.options.mode == "execute":
                        telemetry.update(
                            authorized=self.writer.gate.allows("battle")
                            and d.world.get("practice") is True,
                            suspended=self.writer.gate.suspended,
                        )
                    step = Step(obs, d, receipts, inputs, telemetry=telemetry)
                    if trace:
                        trace.append(step)
                    if preview:
                        preview(Preview(step, frame.image, self.layout))
                    if max_frames and self.counts["frames"] >= max_frames:
                        break
                if self._last_alert:
                    raise RuntimeError(self._last_alert)
        finally:
            self.writer.stop()
            self._remember_release()
            self.stop.set()
            if self.demo:
                self.demo.close()
            self.services.cleanup()
        return self.report()
