"""Tests for Android touch input fallback."""

from __future__ import annotations

import struct
from types import SimpleNamespace

import pytest

from wzry_ai.control.permissions import Gate, RunOptions


@pytest.fixture(autouse=True)
def authorize_fake_input(monkeypatch):
    monkeypatch.setenv("WZRY_ADB_DEVICE", "serial")
    with Gate(RunOptions("execute", "serial", frozenset({"battle"}))).authorize("battle"):
        yield


import wzry_ai.utils.keyboard_controller as keyboard_controller
from wzry_ai.utils.keyboard_controller import (
    AndroidTouchController,
    ScrcpyTouchController,
    build_android_touch_layout,
    _is_scrcpy_input_mode,
)


def test_build_android_touch_layout_uses_frame_dimensions():
    layout = build_android_touch_layout(2400, 1080)

    assert layout.joystick_center == (360, 885)
    assert layout.skill_taps["space"] == (2184, 864)
    assert layout.skill_taps["q"] == (1812, 934)
    assert layout.skill_taps["e"] == (1944, 793)
    assert layout.skill_taps["r"] == (2136, 675)
    assert layout.skill_taps["1"] == (1699, 826)
    assert layout.skill_taps["2"] == (1802, 642)
    assert layout.skill_taps["3"] == (2059, 550)
    assert layout.skill_taps["4"] == (2112, 160)


def test_scrcpy_frame_source_defaults_to_scrcpy_input(monkeypatch):
    monkeypatch.delenv("WZRY_INPUT_MODE", raising=False)
    monkeypatch.setenv("WZRY_FRAME_SOURCE", "scrcpy")

    assert _is_scrcpy_input_mode() is True


def test_explicit_adb_input_overrides_scrcpy_frame_source(monkeypatch):
    monkeypatch.setenv("WZRY_INPUT_MODE", "adb")
    monkeypatch.setenv("WZRY_FRAME_SOURCE", "scrcpy")

    assert _is_scrcpy_input_mode() is False


def test_get_keyboard_uses_scrcpy_controller_for_scrcpy_frame_source(monkeypatch):
    class FakeScrcpyController:
        pass

    class FakeAndroidController:
        pass

    monkeypatch.delenv("WZRY_INPUT_MODE", raising=False)
    monkeypatch.setenv("WZRY_FRAME_SOURCE", "scrcpy")
    monkeypatch.setenv("WZRY_DEVICE_MODE", "android")
    monkeypatch.setattr(keyboard_controller, "_keyboard", None)
    monkeypatch.setattr(keyboard_controller, "ScrcpyTouchController", FakeScrcpyController)
    monkeypatch.setattr(keyboard_controller, "AndroidTouchController", FakeAndroidController)

    controller = keyboard_controller._get_keyboard()

    assert isinstance(controller, FakeScrcpyController)
    monkeypatch.setattr(keyboard_controller, "_keyboard", None)


def test_android_touch_controller_taps_mapped_key():
    commands = []
    controller = AndroidTouchController(
        adb_path="adb",
        device_serial="serial",
        screen_size=(2400, 1080),
        command_runner=lambda command: commands.append(command),
    )

    controller.tap("space", duration=0)

    assert commands == [["adb", "-s", "serial", "shell", "input", "tap", "2184", "864"]]


def test_android_touch_controller_sends_swipe_for_pressed_direction(monkeypatch):
    monkeypatch.setenv("WZRY_ADB_MOVE_MODE", "swipe")
    commands = []
    controller = AndroidTouchController(
        adb_path="adb",
        device_serial="serial",
        screen_size=(2400, 1080),
        command_runner=lambda command: commands.append(command),
        auto_start=False,
    )

    controller.press("d")
    sent = controller.pump_once(duration_ms=180)

    assert sent is True
    assert commands == [
        [
            "adb",
            "-s",
            "serial",
            "shell",
            "input",
            "swipe",
            "360",
            "885",
            "468",
            "885",
            "180",
        ]
    ]


def test_android_touch_controller_uses_sustained_swipe_duration(monkeypatch):
    monkeypatch.setenv("WZRY_ADB_MOVE_MODE", "swipe")
    monkeypatch.delenv("WZRY_ADB_MOVE_SWIPE_MS", raising=False)
    commands = []
    controller = AndroidTouchController(
        adb_path="adb",
        device_serial="serial",
        screen_size=(2400, 1080),
        command_runner=lambda command: commands.append(command),
        auto_start=False,
    )

    controller.press("d")
    sent = controller.pump_once()

    assert sent is True
    assert commands[-1][-1] == "650"


def test_android_touch_controller_uses_motion_events_by_default(monkeypatch):
    monkeypatch.delenv("WZRY_ADB_MOVE_MODE", raising=False)
    commands = []
    controller = AndroidTouchController(
        adb_path="adb",
        device_serial="serial",
        screen_size=(2400, 1080),
        command_runner=lambda command: commands.append(command),
        auto_start=False,
    )

    controller.press("d")
    sent = controller.pump_once()
    controller.release("d")
    released = controller.pump_once()

    assert sent is True
    assert released is False
    assert commands == [
        ["adb", "-s", "serial", "shell", "input", "motionevent", "DOWN", "360", "885"],
        ["adb", "-s", "serial", "shell", "input", "motionevent", "MOVE", "468", "885"],
        ["adb", "-s", "serial", "shell", "input", "motionevent", "UP", "468", "885"],
    ]


def test_android_touch_controller_keeps_motion_touch_held(monkeypatch):
    monkeypatch.delenv("WZRY_ADB_MOVE_MODE", raising=False)
    commands = []
    controller = AndroidTouchController(
        adb_path="adb",
        device_serial="serial",
        screen_size=(2400, 1080),
        command_runner=lambda command: commands.append(command),
        auto_start=False,
    )

    controller.press("d")
    first_sent = controller.pump_once()
    still_holding = controller.pump_once()

    assert first_sent is True
    assert still_holding is True
    assert commands == [
        ["adb", "-s", "serial", "shell", "input", "motionevent", "DOWN", "360", "885"],
        ["adb", "-s", "serial", "shell", "input", "motionevent", "MOVE", "468", "885"],
    ]


def test_android_touch_controller_resumes_motion_after_tap(monkeypatch):
    monkeypatch.delenv("WZRY_ADB_MOVE_MODE", raising=False)
    commands = []
    controller = AndroidTouchController(
        adb_path="adb",
        device_serial="serial",
        screen_size=(2400, 1080),
        command_runner=lambda command: commands.append(command),
        auto_start=False,
    )

    controller.press("d")
    controller.pump_once()
    controller.tap("q", duration=0)

    assert commands == [
        ["adb", "-s", "serial", "shell", "input", "motionevent", "DOWN", "360", "885"],
        ["adb", "-s", "serial", "shell", "input", "motionevent", "MOVE", "468", "885"],
        ["adb", "-s", "serial", "shell", "input", "motionevent", "UP", "468", "885"],
        ["adb", "-s", "serial", "shell", "input", "tap", "1812", "934"],
        ["adb", "-s", "serial", "shell", "input", "motionevent", "DOWN", "360", "885"],
        ["adb", "-s", "serial", "shell", "input", "motionevent", "MOVE", "468", "885"],
    ]


def test_scrcpy_touch_controller_taps_mapped_key():

    events = []

    class FakeControl:
        def touch(self, x, y, action, touch_id=-1):
            events.append((x, y, action, touch_id))

    class FakeClient:
        device = SimpleNamespace(serial="serial")
        control = FakeControl()

    controller = ScrcpyTouchController(
        client_getter=lambda: FakeClient(),
        screen_size=(2400, 1080),
        auto_start=False,
    )

    controller.tap("space", duration=0)

    assert events == [
        (2184, 864, 0, 2),
        (2184, 864, 1, 2),
    ]


def test_scrcpy_touch_controller_uses_default_tap_duration(monkeypatch):

    events = []
    sleeps = []

    class FakeControl:
        def touch(self, x, y, action, touch_id=-1):
            events.append((x, y, action, touch_id))

    class FakeClient:
        device = SimpleNamespace(serial="serial")
        control = FakeControl()

    monkeypatch.setattr(keyboard_controller.random, "uniform", lambda _a, _b: 0.05)
    monkeypatch.setattr(
        keyboard_controller.time,
        "sleep",
        lambda value: sleeps.append(value),
    )

    controller = ScrcpyTouchController(
        client_getter=lambda: FakeClient(),
        screen_size=(2400, 1080),
        auto_start=False,
    )

    controller.tap("q")

    assert events == [
        (1812, 934, 0, 2),
        (1812, 934, 1, 2),
    ]
    assert sleeps == [0.05]


def test_scrcpy_touch_controller_keeps_motion_touch_held():

    events = []

    class FakeControl:
        def touch(self, x, y, action, touch_id=-1):
            events.append((x, y, action, touch_id))

    class FakeClient:
        device = SimpleNamespace(serial="serial")
        control = FakeControl()

    controller = ScrcpyTouchController(
        client_getter=lambda: FakeClient(),
        screen_size=(2400, 1080),
        auto_start=False,
    )

    controller.press("d")
    first_sent = controller.pump_once()
    still_holding = controller.pump_once()

    assert first_sent is True
    assert still_holding is True
    assert events == [
        (360, 885, 0, 1),
        (468, 885, 2, 1),
    ]


def test_scrcpy_touch_controller_uses_client_resolution_by_default(monkeypatch):
    monkeypatch.delenv("WZRY_TOUCH_SIZE", raising=False)
    monkeypatch.delenv("WZRY_SCRCPY_TOUCH_SIZE", raising=False)

    class FakeClient:
        device = SimpleNamespace(serial="serial")
        resolution = (1920, 864)

    controller = ScrcpyTouchController(
        client_getter=lambda: FakeClient(),
        auto_start=False,
    )

    assert controller.layout.joystick_center == (288, 708)
    assert controller.layout.skill_taps["space"] == (1747, 691)


def test_scrcpy_touch_controller_uses_scrcpy_3_touch_packet_for_local_server():

    packets = []

    class FakeSocket:
        def send(self, packet):
            packets.append(packet)
            return len(packet)

    class FakeLock:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

    class FakeControl:
        def __init__(self, parent):
            self.parent = parent

        def touch(self, *_args, **_kwargs):
            raise AssertionError("local scrcpy-server must not use legacy touch()")

    class FakeClient:
        device = SimpleNamespace(serial="serial")

        def __init__(self):
            self._wzry_use_local_scrcpy_server = True
            self.resolution = (1920, 864)
            self.control_socket = FakeSocket()
            self.control_socket_lock = FakeLock()
            self.control = FakeControl(self)

    client = FakeClient()
    controller = ScrcpyTouchController(
        client_getter=lambda: client,
        auto_start=False,
    )

    controller.tap("q", duration=0)

    layout = build_android_touch_layout(1920, 864)
    expected_x, expected_y = layout.skill_taps["q"]
    assert len(packets) == 2
    assert all(len(packet) == 32 for packet in packets)

    assert struct.unpack(">BBQiiHHHII", packets[0]) == (
        2,
        0,
        2,
        expected_x,
        expected_y,
        1920,
        864,
        0xFFFF,
        0,
        0,
    )
    assert struct.unpack(">BBQiiHHHII", packets[1]) == (
        2,
        1,
        2,
        expected_x,
        expected_y,
        1920,
        864,
        0,
        0,
        0,
    )


def test_scrcpy_touch_controller_ignores_control_socket_disconnect():
    class BrokenSocket:
        def send(self, _packet):
            raise ConnectionAbortedError("control socket closed")

    class FakeControl:
        def __init__(self, parent):
            self.parent = parent

    class FakeClient:
        device = SimpleNamespace(serial="serial")

        def __init__(self):
            self._wzry_use_local_scrcpy_server = True
            self.resolution = (1920, 864)
            self.control_socket = BrokenSocket()
            self.control_socket_lock = None
            self.control = FakeControl(self)

    client = FakeClient()
    controller = ScrcpyTouchController(
        client_getter=lambda: client,
        auto_start=False,
    )

    controller.tap("q", duration=0)


def test_scrcpy_touch_controller_taps_without_releasing_movement():

    events = []

    class FakeControl:
        def touch(self, x, y, action, touch_id=-1):
            events.append((x, y, action, touch_id))

    class FakeClient:
        device = SimpleNamespace(serial="serial")
        control = FakeControl()
        resolution = (2400, 1080)

    controller = ScrcpyTouchController(
        client_getter=lambda: FakeClient(),
        screen_size=(2400, 1080),
        auto_start=False,
    )

    controller.press("d")
    controller.pump_once()
    controller.tap("q", duration=0)

    assert events == [
        (360, 885, 0, 1),
        (468, 885, 2, 1),
        (1812, 934, 0, 2),
        (1812, 934, 1, 2),
    ]


def test_scrcpy_touch_controller_can_send_move_heartbeat(monkeypatch):

    monkeypatch.setenv("WZRY_SCRCPY_MOVE_HEARTBEAT_MS", "0")
    events = []

    class FakeControl:
        def touch(self, x, y, action, touch_id=-1):
            events.append((x, y, action, touch_id))

    class FakeClient:
        device = SimpleNamespace(serial="serial")
        control = FakeControl()
        resolution = (2400, 1080)

    controller = ScrcpyTouchController(
        client_getter=lambda: FakeClient(),
        screen_size=(2400, 1080),
        auto_start=False,
    )

    controller.press("d")
    controller.pump_once()
    controller.pump_once()

    assert events == [
        (360, 885, 0, 1),
        (468, 885, 2, 1),
        (468, 885, 2, 1),
    ]
