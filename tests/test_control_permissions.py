"""Device input permissions are checked where the actual write occurs."""

import threading
from unittest.mock import Mock

import pytest

from wzry_ai.utils.runtime_flags import is_ai_control_enabled


def test_cli_control_is_opt_in(monkeypatch):
    monkeypatch.delenv("WZRY_AI_CONTROL_ENABLED", raising=False)
    assert not is_ai_control_enabled()


def test_observation_never_runs_device_setup(monkeypatch):
    from wzry_ai.app.services import GameServices

    monkeypatch.setenv("WZRY_AI_CONTROL_ENABLED", "0")
    run = Mock()
    GameServices("usb")._prepare_android_device("usb", run)
    run.assert_not_called()


def test_unbound_device_writes_never_reach_transport(monkeypatch):
    from wzry_ai.game_manager import click_executor
    from wzry_ai.utils import keyboard_controller as keys

    run = Mock()
    monkeypatch.setattr(click_executor.subprocess, "run", run)
    ui = click_executor.ClickExecutor("usb")
    assert not ui.click(20, 40, 0)
    assert not ui.swipe(0, 0, 100, 100)
    assert not ui.keyevent(4)
    run.assert_not_called()
    controller = keys.AndroidTouchController(device_serial="usb", command_runner=run, auto_start=False)
    controller.press("d")
    assert not controller.pump_once()
    controller.tap("q")
    controller.stop()
    run.assert_not_called()
    client = Mock(resolution=(1920, 1080))
    touch = keys.ScrcpyTouchController(client_getter=lambda: client, auto_start=False)
    touch.tap("q", 0)
    touch.press("d")
    assert not touch.pump_once()
    touch.stop()
    client.control.touch.assert_not_called()
    win = object.__new__(keys.KeyboardController)
    win._hwnd = 1
    win._send_key("w", True)


@pytest.mark.parametrize("hero", ["瑶", "蔡文姬", "明世隐"])
def test_no_unsolicited_maintenance(hero, monkeypatch):
    from wzry_ai.battle.hero_registry import get_skill_logic
    from wzry_ai.skills import hero_skill_logic_base

    tap = Mock()
    monkeypatch.setattr(hero_skill_logic_base, "tap", tap)
    logic = get_skill_logic(hero)
    logic.health_info = {"game_detected": True}
    logic.auto_maintenance()
    tap.assert_not_called()
    from wzry_ai.control.permissions import Gate, RunOptions

    gate = Gate(RunOptions("execute", "usb", frozenset({"maintenance"})))
    with gate.authorize("maintenance"):
        logic.health_info["game_detected"] = False
        logic.auto_maintenance()
        tap.assert_not_called()
        logic.health_info["game_detected"] = True
        logic.auto_maintenance()
        assert tap.call_count > 0


def test_scopes_are_device_and_thread_bound_and_revocable():
    from wzry_ai.control.permissions import Gate, RunOptions, permitted

    gate = Gate(RunOptions("execute", "usb", frozenset({"battle"})))
    with gate.authorize("ui") as allowed:
        assert not allowed
    with gate.authorize("battle") as allowed:
        assert allowed and permitted("battle", "usb")
        assert not permitted("battle", "other")
        assert not permitted("ui", "usb")
        seen = []
        t = threading.Thread(target=lambda: seen.append(permitted("battle", "usb")))
        t.start()
        t.join()
        assert seen == [False]
        gate.revoke()
        assert not permitted("battle", "usb")
    assert not permitted("battle", "usb")


def test_legacy_flag_alone_does_not_authorize_control():
    from wzry_ai.control.permissions import RunOptions

    for env in [{}, {"WZRY_AI_CONTROL_ENABLED": "1"}]:
        assert RunOptions.from_env(env).mode == "observe"
    with pytest.raises(ValueError):
        RunOptions.from_env({"WZRY_RUN_MODE": "execute", "WZRY_ADB_DEVICE": "usb"})
    with pytest.raises(ValueError):
        RunOptions.from_env({"WZRY_RUN_MODE": "execute", "WZRY_CONTROL_SCOPES": "ui"})
    for mode in ("observe", "replay", "demo"):
        opt = RunOptions.from_env(
            {
                "WZRY_RUN_MODE": mode,
                "WZRY_ADB_DEVICE": "usb",
                "WZRY_CONTROL_SCOPES": "ui",
                "WZRY_AI_CONTROL_ENABLED": "1",
            }
        )
        assert not opt.scopes


def test_missing_client_serial_and_invalid_adb_payloads():
    from types import SimpleNamespace
    from unittest.mock import Mock
    import pytest
    from wzry_ai.control.permissions import Gate, RunOptions
    from wzry_ai.utils.keyboard_controller import AndroidTouchController, ScrcpyTouchController

    run = Mock()
    client = SimpleNamespace(resolution=(1920, 1080), control=Mock())
    touch = ScrcpyTouchController(device_serial="usb", client_getter=lambda: client, auto_start=False)
    adb = AndroidTouchController(
        device_serial="usb", command_runner=run, auto_start=False, screen_size=(1920, 1080)
    )
    with Gate(RunOptions("execute", "usb", frozenset({"battle"}))).authorize("battle"):
        assert not touch._send_touch(0, 1, 2, 1)
        for args in [
            ["keyevent", "26"],
            ["tap", "1920", "2"],
            ["motionevent", "UP", "1", "3", "4"],
            ["swipe", "3", "2", "0", "1", "2000"],
            ["tap", "0", "-2"],
        ]:
            with pytest.raises(PermissionError):
                adb._run_command([*adb._adb_base_command(), "shell", "input", *args])
    run.assert_not_called()
    client.control.touch.assert_not_called()


def test_legacy_adb_ui_cannot_execute_arbitrary_commands_or_resend_after_failure():
    from types import SimpleNamespace
    from wzry_ai.device.ADBTool import ADBTool
    from wzry_ai.control.permissions import Gate, RunOptions

    tool = ADBTool.__new__(ADBTool)
    stream = Mock()
    tool._persistent_shell = SimpleNamespace(
        stdin=stream, poll=lambda: None, terminate=Mock(), wait=Mock()
    )
    tool._adb_error = RuntimeError
    tool.device_serial = SimpleNamespace(
        serial="usb", shell=Mock(return_value="Physical size: 1920x1080")
    )
    gate = Gate(RunOptions("execute", "usb", frozenset({"ui"})))
    with gate.authorize("ui"):
        with pytest.raises(PermissionError):
            tool.execute_command("svc power stayon true")
        assert not tool._shell("input keyevent 26")[0]
        assert not tool._run_adb("shell input tap 10 10")[0]
        for cmd in [
            "input keyevent 26",
            "input tap 0 1\ninput tap 5 5",
            "input swipe 0 0 5 5 3000",
            "input tap 0 -2",
            "input tap 0 1080",
        ]:
            with pytest.raises(PermissionError):
                tool._shell_cmd(cmd)
        stream.write.assert_not_called()
        stream.write.side_effect = BrokenPipeError()
        with pytest.raises(BrokenPipeError):
            tool._shell_cmd("input tap 42 13")
        stream.write.assert_called_once_with(b"input tap 42 13\n")
        tool.device_serial.shell.side_effect = OSError()
        tool._reconnect = Mock()
        assert not tool._shell("input text ok")[0]
        tool._reconnect.assert_not_called()


def test_scrcpy_rechecks_after_waiting_for_socket_lock():
    from contextlib import contextmanager
    from types import SimpleNamespace
    from wzry_ai.control.permissions import Gate, RunOptions
    from wzry_ai.utils.keyboard_controller import ScrcpyTouchController

    gate = Gate(RunOptions("execute", "usb", frozenset({"battle"})))

    @contextmanager
    def paused():
        gate.revoke()
        yield

    socket = Mock()
    client = SimpleNamespace(
        control_socket=socket,
        control_socket_lock=None,
        device=SimpleNamespace(serial="usb"),
        resolution=(1280, 720),
        control=Mock(),
        _wzry_use_local_scrcpy_server=True,
    )
    touch = ScrcpyTouchController(device_serial="usb", client_getter=lambda: client, auto_start=False)
    assert not touch._send_scrcpy_v3_touch(client, 0, 25, 50, touch._tap_touch_id)
    with gate.authorize("battle"):
        client.control_socket_lock = paused()
        assert not touch._send_touch(0, 25, 50, touch._tap_touch_id)
    socket.send.assert_not_called()
    socket.sendall.assert_not_called()
