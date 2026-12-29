"""Explicit demonstration capture, with independent contact slots and monotonic time."""

from __future__ import annotations

from dataclasses import replace
import os
from queue import Empty, Full, Queue
import re
import subprocess
import threading
from time import monotonic

from wzry_ai.config.base import ADB_PATH
from wzry_ai.runtime.layout import SCREEN
from .human_demo import (
    AdbGeteventParser,
    AdbTouchDemoSource,
    HumanActionMapper,
    WindowsKeyboardDemoSource,
    parse_getevent_touch_raw_size,
)


def touch_device(output):
    matches = []
    for section in re.split(r"(?=add device \d+:)", output):
        match = re.match(r"add device \d+:\s*(/dev/input/event\d+)", section)
        size = parse_getevent_touch_raw_size(section)
        if match and size:
            matches.append((match[1], size))
    if len(matches) != 1:
        raise ValueError("未能确认唯一的触摸屏，请检查设备触摸事件访问权限")
    return matches[0]


class CalibratedTouches(AdbGeteventParser):
    """Emit on the first usable contact sample, never label the release as a second tap."""

    def __init__(self, layout, offset, error):
        super().__init__(width=SCREEN[0], height=SCREEN[1])
        self.calibration = layout
        self.offset = offset
        self.error = error
        self.mapper = HumanActionMapper(width=1920, height=1080, tap_radius=64.0)
        self.mapper.layout = replace(
            self.mapper.layout,
            joystick_center=layout.joystick[:2],
            joystick_radius=layout.joystick[2],
            skill_taps=layout.taps,
        )
        self.slot = 0
        self.contacts = {}

    def feed_line(self, line):
        fields = self._event_fields(line)
        if not fields:
            return []
        kind, code, raw = fields
        value = self._hex_to_int(raw)
        if kind == "0003":
            if code == "002f":
                self.slot = value
            elif code == "0039":
                if value < 0:
                    self.contacts.pop(self.slot, None)
                elif 0 <= self.slot < 32:
                    self.contacts[self.slot] = {}
            elif code in {"0035", "0036"} and self.slot in self.contacts:
                data = self.contacts[self.slot]
                data["x" if code == "0035" else "y"] = value
                data["dirty"] = True
        if kind != "0000" or code != "0000":
            return []
        stamp = re.search(r"\[\s*(\d+(?:\.\d+)?)\]", line)
        now = monotonic()
        # Earliest plausible host time prevents assigning an action to a future frame.
        at = float(stamp[1]) + self.offset - self.error if stamp else now
        actions = []
        for slot, c in self.contacts.items():
            if not c.get("dirty") or "x" not in c or "y" not in c:
                continue
            c["dirty"] = False
            x, y = map(round, self.calibration.from_raw((c["x"], c["y"])))
            if c.get("done"):
                continue
            if c.get("joystick"):
                action = self.mapper.map_touch_hold(x, y, timestamp=at)
            else:
                action = self.mapper.map_tap(x, y, timestamp=at)
                c["joystick"] = action.action in {"move", "stop"}
                c["done"] = not c["joystick"]
            if c.get("last") == action.payload.get("direction") and c.get("joystick"):
                continue
            c["last"] = action.payload.get("direction")
            payload = {
                **action.payload,
                "slot": slot,
                "clock_error_ms": round(1000 * self.error, 3),
                "arrival_ms": round((now - at) * 1000, 3),
                "clock_verified": bool(stamp),
            }
            actions.append(replace(action, payload=payload))
        return actions


class ScreenSource(AdbTouchDemoSource):
    def __init__(self, serial, layout):
        def query(*args):
            return subprocess.run(
                [ADB_PATH, "-s", serial, "shell", *args],
                capture_output=True,
                text=True,
                check=True,
                timeout=6,
            ).stdout

        self.node, raw = touch_device(query("getevent", "-pl"))
        if layout.raw and layout.raw != raw:
            raise ValueError("触摸屏原始范围与校准不一致")
        samples = []
        for _ in range(3):
            before = monotonic()
            uptime = float(query("cat", "/proc/uptime").split()[0])
            after = monotonic()
            samples.append((after - before, (after + before) / 2 - uptime))
        duration, offset = min(samples)
        parser = CalibratedTouches(replace(layout, raw=raw), offset, duration / 2 + 0.011)
        super().__init__(adb_path=ADB_PATH, device_serial=serial, parser=parser)

    def build_command(self):
        return [*super().build_command(), self.node]


class WindowSource(WindowsKeyboardDemoSource):
    """Record game controls only while the bound emulator is in the foreground."""

    def __init__(self, title):
        import win32gui

        self.gui = win32gui
        self.hwnd = win32gui.FindWindow(None, title)
        if not self.hwnd:
            raise ValueError("找不到指定 MuMu 窗口")
        super().__init__()

    def iter_actions(self, stop_event):
        previous = None
        while not stop_event.is_set():
            if self.gui.GetForegroundWindow() != self.hwnd:
                previous = None
            else:
                now = monotonic()
                keys = self.read_pressed_keys()
                # Only key-down edges are demonstrations. Releasing a skill
                # while still holding another key does not repeat that skill.
                current = set(keys)
                pressed = current - previous if previous is not None else set()
                if pressed and self.gui.GetForegroundWindow() == self.hwnd:
                    held = current & {"w", "a", "s", "d"}
                    event = self.mapper.map_key_snapshot(
                        pressed | held, source="windows_keyboard", timestamp=now
                    )
                    if event.action != "no_op":
                        yield event
                previous = current
            stop_event.wait(self.poll_interval)


class DemoInbox:
    def __init__(self, source, size=512):
        self.source = source
        self.actions = Queue(maxsize=size)
        self.enabled = threading.Event()
        self.alive = True
        self.dropped = 0

    def run(self, stop):
        try:
            for event in self.source.iter_actions(stop):
                if stop.is_set():
                    break
                if self.enabled.is_set():
                    try:
                        self.actions.put_nowait(event)
                    except Full:
                        self.dropped += 1
        finally:
            self.alive = False

    def drain(self):
        out = []
        while True:
            try:
                item = self.actions.get_nowait()
            except Empty:
                return tuple(out)
            out.append(
                {
                    "at": item.timestamp,
                    "source": item.source,
                    "action": item.action,
                    "payload": item.payload,
                }
            )

    def close(self):
        self.enabled.clear()
        close = getattr(self.source, "close", None)
        if close:
            close()


def create_inbox(services, layout):
    if services.gate.options.mode != "demo" or not services.adb_device:
        raise ValueError("示范需要明确指定设备")
    name = os.environ.get("WZRY_HUMAN_DEMO_SOURCE", "auto")
    if name == "auto":
        name = "adb_touch" if services._should_use_android_device() else "windows_keyboard"
    if name == "windows_keyboard":
        return DemoInbox(WindowSource(services.emulator_config.window_title))
    if name == "adb_touch":
        return DemoInbox(ScreenSource(services.adb_device, layout))
    raise ValueError("示范来源必须是触摸屏或 MuMu 练习窗口")
