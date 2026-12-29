"""
Windows API 键盘控制器

功能说明：
    使用 Windows API PostMessage 向模拟器窗口发送键盘消息
    用于控制英雄移动、释放技能、使用辅助装等游戏操作

注意事项：
    需要模拟器窗口在前台或支持后台消息接收才能正常工作
"""

# 导入ctypes库，用于调用Windows系统底层的API函数
import os
import subprocess
import struct

from wzry_ai.control.permissions import key_scope, permitted

# 导入random模块，用于生成随机数（模拟人类操作的随机延迟）
import random

# 导入time模块，用于添加时间延迟
import time
import threading
from dataclasses import dataclass
from math import sqrt
from typing import Any, Callable, Optional

# 从配置导入窗口名称（如果配置中有定义）
try:
    # 尝试从config模块读取WINDOW_NAME作为默认窗口名
    from wzry_ai import config as _config_module

    _configured_window_name = getattr(_config_module, "WINDOW_NAME", None)
    DEFAULT_WINDOW_NAME = (
        _configured_window_name if isinstance(_configured_window_name, str) else "MuMu安卓设备"
    )
except ImportError:
    # 如果导入失败（config模块不存在或没有WINDOW_NAME），使用默认值
    DEFAULT_WINDOW_NAME = "MuMu安卓设备"

# 从logging_utils导入日志工具
from wzry_ai.utils.logging_utils import get_logger

# 获取当前模块的日志记录器
logger = get_logger(__name__)

ANDROID_DEVICE_MODES = {"android", "phone", "device", "physical"}
MOVEMENT_KEYS = {"w", "a", "s", "d"}
ANDROID_MOVE_SWIPE_MODES = {"swipe", "legacy"}
ANDROID_MOVE_MOTION_MODES = {
    "motion",
    "motionevent",
    "event",
    "events",
    "hold",
    "continuous",
}
_android_touch_size: Optional[tuple[int, int]] = None

SCRCPY_CONTROL_TYPE_INJECT_TOUCH_EVENT = 2
SCRCPY_TOUCH_PACKET_FORMAT_V3 = ">BBQiiHHHII"
SCRCPY_POINTER_ID_MASK = (1 << 64) - 1


@dataclass(frozen=True)
class AndroidTouchLayout:
    """真机触控布局。"""

    joystick_center: tuple[int, int]
    joystick_radius: int
    skill_taps: dict[str, tuple[int, int]]


def configure_android_touch_size(width: int, height: int) -> None:
    """从当前视频帧更新触控坐标平面。"""
    global _android_touch_size
    if width > 0 and height > 0:
        _android_touch_size = (width, height)


def build_android_touch_layout(width: int, height: int) -> AndroidTouchLayout:
    """按当前游戏画面尺寸生成默认触控坐标。"""
    joystick_center = (int(width * 0.15), int(height * 0.82))
    joystick_radius = int(min(width, height) * 0.10)
    from wzry_ai.config.keys import TOUCH_RATIOS

    skill_taps = {key: (int(width * x), int(height * y)) for key, (x, y) in TOUCH_RATIOS.items()}
    return AndroidTouchLayout(
        joystick_center=joystick_center,
        joystick_radius=joystick_radius,
        skill_taps=skill_taps,
    )


def _is_android_input_mode() -> bool:
    input_mode = os.environ.get("WZRY_INPUT_MODE", "").strip().lower()
    if input_mode in {"adb", "android", "touch", "scrcpy", "scrcpy_touch"}:
        return True
    device_mode = os.environ.get("WZRY_DEVICE_MODE", "").strip().lower()
    return device_mode in ANDROID_DEVICE_MODES


def _is_scrcpy_input_mode() -> bool:
    input_mode = os.environ.get("WZRY_INPUT_MODE", "").strip().lower()
    if input_mode in {"scrcpy", "scrcpy_touch"}:
        return True
    if input_mode in {"adb", "android", "touch"}:
        return False
    frame_source = os.environ.get("WZRY_FRAME_SOURCE", "").strip().lower()
    return frame_source == "scrcpy"


def _parse_size(value: str) -> Optional[tuple[int, int]]:
    parts = value.lower().replace("x", ",").split(",")
    if len(parts) != 2:
        return None
    try:
        width, height = int(parts[0].strip()), int(parts[1].strip())
    except ValueError:
        return None
    if width <= 0 or height <= 0:
        return None
    return width, height


def _parse_int_env(name: str, default: int, min_value: int, max_value: int) -> int:
    value = os.environ.get(name, "").strip()
    if not value:
        return default
    try:
        parsed = int(value)
    except ValueError:
        return default
    return max(min_value, min(max_value, parsed))


def _resolve_android_move_mode() -> str:
    value = os.environ.get("WZRY_ADB_MOVE_MODE", "").strip().lower()
    if not value or value in ANDROID_MOVE_MOTION_MODES:
        return "motion"
    if value in ANDROID_MOVE_SWIPE_MODES:
        return "swipe"
    logger.warning(f"Unknown WZRY_ADB_MOVE_MODE={value!r}, using motion")
    return "motion"


class AndroidTouchController:
    """兼容 press/release/tap API 的 ADB 触控控制器。"""

    def __init__(
        self,
        adb_path: Optional[str] = None,
        device_serial: Optional[str] = None,
        screen_size: Optional[tuple[int, int]] = None,
        command_runner: Optional[Callable[[list[str]], object]] = None,
        auto_start: bool = True,
    ):
        self.adb_path = adb_path or os.environ.get("WZRY_ADB_PATH", "adb")
        self.device_serial = device_serial or os.environ.get("WZRY_ADB_DEVICE", "")
        self.command_runner = command_runner
        self._pressed: set[str] = set()
        self._lock = threading.Lock()
        self._command_lock = threading.RLock()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._layout_size = self._resolve_screen_size(screen_size)
        self.layout = build_android_touch_layout(*self._layout_size)
        self.movement_mode = _resolve_android_move_mode()
        self.movement_swipe_ms = _parse_int_env(
            "WZRY_ADB_MOVE_SWIPE_MS", default=650, min_value=250, max_value=1500
        )
        self._touch_active = False
        self._last_touch_pos: Optional[tuple[int, int]] = None
        logger.info(f"ADB move mode: {self.movement_mode}")
        if auto_start:
            self._thread = threading.Thread(
                target=self._movement_loop,
                name="AndroidTouchMovement",
                daemon=True,
            )
            self._thread.start()

    def _resolve_screen_size(self, screen_size: Optional[tuple[int, int]]) -> tuple[int, int]:
        if screen_size:
            return screen_size
        env_size = _parse_size(os.environ.get("WZRY_TOUCH_SIZE", ""))
        if env_size:
            return env_size
        if _android_touch_size:
            return _android_touch_size
        return (2400, 1080)

    def _run_command(self, command: list[str], scope="battle") -> None:
        with self._command_lock:
            if not self.device_serial or command[:5] != self._adb_base_command() + ["shell", "input"]:
                raise PermissionError("ADB 命令与指定设备不一致")
            args = command[5:]
            release = False
            if len(args) == 3 and args[0] == "tap":
                points = args[1:]
            elif (
                scope == "battle"
                and len(args) == 6
                and args[0] == "swipe"
                and args[-1].isdecimal()
                and 1 <= int(args[-1]) <= 1500
            ):
                points = args[1:5]
            elif (
                scope == "battle"
                and len(args) == 4
                and args[0] == "motionevent"
                and args[1] in {"DOWN", "MOVE", "UP"}
            ):
                release = args[1] == "UP"
                if release and not self._touch_active:
                    raise PermissionError("没有待释放的触点")
                points = args[2:]
            else:
                raise PermissionError("未授权的 ADB 输入类型")
            if not all(
                v.isascii() and v.isdecimal() and int(v) < self._layout_size[i % 2]
                for i, v in enumerate(points)
            ):
                raise PermissionError("ADB 坐标超出触摸范围")
            if not permitted(scope, self.device_serial, release=release):
                raise PermissionError("设备操作未授权或已过期")
            if self.command_runner is not None:
                result = self.command_runner(command)
                if getattr(result, "returncode", 0):
                    raise OSError("ADB 输入失败")
                return
            subprocess.run(
                command,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=3,
                check=True,
            )

    def _adb_base_command(self) -> list[str]:
        command = [self.adb_path]
        if self.device_serial:
            command.extend(["-s", self.device_serial])
        return command

    def _run_motion_event(self, action: str, x: int, y: int) -> None:
        logger.debug(f"ADB joystick {action}: ({x}, {y})")
        self._run_command(
            self._adb_base_command() + ["shell", "input", "motionevent", action, str(x), str(y)]
        )

    def _release_motion_touch(self) -> None:
        if self.movement_mode != "motion" or not self._touch_active:
            return
        x, y = self._last_touch_pos or self.layout.joystick_center
        self._run_motion_event("UP", x, y)
        self._touch_active = False
        self._last_touch_pos = None

    def press(self, key):
        normalized = str(key).lower()
        if not permitted(key_scope(normalized), self.device_serial):
            return False
        if normalized in MOVEMENT_KEYS:
            with self._lock:
                self._pressed.add(normalized)
            return
        self.tap(normalized)

    def release(self, key):
        normalized = str(key).lower()
        if normalized in MOVEMENT_KEYS:
            with self._lock:
                self._pressed.discard(normalized)

    def tap(self, key, duration=None):
        _ = duration
        normalized = str(key).lower()
        if not permitted(key_scope(normalized), self.device_serial):
            return False
        pos = self.layout.skill_taps.get(normalized)
        if pos is None:
            logger.debug(f"AndroidTouchController 忽略未映射按键: {key}")
            return
        x, y = pos
        logger.debug(f"ADB触控点击 {normalized}: ({x}, {y})")
        with self._command_lock:
            was_holding = self.movement_mode == "motion" and self._touch_active
            if was_holding:
                self._release_motion_touch()
            self._run_command(
                self._adb_base_command() + ["shell", "input", "tap", str(x), str(y)],
                key_scope(normalized),
            )
            if was_holding and permitted("battle", self.device_serial):
                self.pump_once()
            return True

    def pump_once(self, duration_ms: Optional[int] = None) -> bool:
        with self._command_lock:
            with self._lock:
                pressed = set(self._pressed)
            dx = (1 if "d" in pressed else 0) - (1 if "a" in pressed else 0)
            dy = (1 if "s" in pressed else 0) - (1 if "w" in pressed else 0)
            if dx == 0 and dy == 0:
                self._release_motion_touch()
                return False
            if duration_ms is None:
                duration_ms = self.movement_swipe_ms
            if not permitted("battle", self.device_serial):
                return False
            magnitude = sqrt(dx * dx + dy * dy) or 1.0
            cx, cy = self.layout.joystick_center
            radius = self.layout.joystick_radius
            end_x = int(cx + radius * dx / magnitude)
            end_y = int(cy + radius * dy / magnitude)

            if self.movement_mode == "swipe":
                self._run_command(
                    self._adb_base_command()
                    + [
                        "shell",
                        "input",
                        "swipe",
                        str(cx),
                        str(cy),
                        str(end_x),
                        str(end_y),
                        str(duration_ms),
                    ]
                )
                return True

            if not self._touch_active:
                self._run_motion_event("DOWN", cx, cy)
                self._touch_active = True
                self._last_touch_pos = (cx, cy)
            if self._last_touch_pos != (end_x, end_y):
                self._run_motion_event("MOVE", end_x, end_y)
                self._last_touch_pos = (end_x, end_y)
            return True

    def _movement_loop(self) -> None:
        while not self._stop.is_set():
            sent = self.pump_once()
            self._stop.wait(0.02 if sent else 0.05)

    def stop(self) -> None:
        self._stop.set()
        with self._command_lock:
            self._release_motion_touch()
        if self._thread is not None:
            self._thread.join(timeout=1)


# Android MotionEvent actions on the scrcpy control wire.
ACTION_DOWN, ACTION_UP, ACTION_MOVE = 0, 1, 2


class ScrcpyTouchController:
    """press/release/tap API backed by the active scrcpy control socket."""

    def __init__(
        self,
        screen_size: Optional[tuple[int, int]] = None,
        client_getter: Optional[Callable[[], Any | None]] = None,
        auto_start: bool = True,
        device_serial: str = "",
    ):
        self.device_serial = device_serial or os.environ.get("WZRY_ADB_DEVICE", "")
        from wzry_ai.utils.scrcpy_control import get_active_scrcpy_client

        self.client_getter = client_getter or get_active_scrcpy_client
        self._explicit_screen_size = screen_size is not None
        self._scrcpy_touch_size = _parse_size(os.environ.get("WZRY_SCRCPY_TOUCH_SIZE", ""))
        self._pressed: set[str] = set()
        self._lock = threading.Lock()
        self._command_lock = threading.RLock()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        resolved_size = self._resolve_screen_size(screen_size)
        self._layout_size = resolved_size
        self.layout = build_android_touch_layout(*resolved_size)
        self._touch_active = False
        self._last_touch_pos: Optional[tuple[int, int]] = None
        self._last_move_send_time = 0.0
        self._pending_tap = None
        self._move_touch_id = _parse_int_env(
            "WZRY_SCRCPY_MOVE_TOUCH_ID", default=1, min_value=-1, max_value=32
        )
        self._tap_touch_id = _parse_int_env(
            "WZRY_SCRCPY_TAP_TOUCH_ID", default=2, min_value=-1, max_value=32
        )
        if self._tap_touch_id == self._move_touch_id:
            self._tap_touch_id = self._move_touch_id + 1
        self._move_heartbeat_seconds = (
            _parse_int_env(
                "WZRY_SCRCPY_MOVE_HEARTBEAT_MS",
                default=80,
                min_value=0,
                max_value=1000,
            )
            / 1000.0
        )
        self._warned_missing_client = False
        self._warned_touch_send_error = False
        logger.info(f"使用 scrcpy 触控控制器，触控坐标平面: {resolved_size[0]}x{resolved_size[1]}")
        if auto_start:
            self._thread = threading.Thread(
                target=self._movement_loop,
                name="ScrcpyTouchMovement",
                daemon=True,
            )
            self._thread.start()

    def _resolve_screen_size(self, screen_size: Optional[tuple[int, int]]) -> tuple[int, int]:
        if screen_size:
            return screen_size
        if self._scrcpy_touch_size:
            return self._scrcpy_touch_size
        client = self.client_getter()
        resolution = getattr(client, "resolution", None) if client is not None else None
        if (
            isinstance(resolution, tuple)
            and len(resolution) == 2
            and int(resolution[0]) > 0
            and int(resolution[1]) > 0
        ):
            return (int(resolution[0]), int(resolution[1]))
        env_size = _parse_size(os.environ.get("WZRY_TOUCH_SIZE", ""))
        if env_size:
            return env_size
        if _android_touch_size:
            return _android_touch_size
        return (2400, 1080)

    def _refresh_layout_from_client(self) -> None:
        if self._explicit_screen_size:
            return
        resolved_size = self._resolve_screen_size(None)
        if resolved_size != self._layout_size:
            self._layout_size = resolved_size
            self.layout = build_android_touch_layout(*resolved_size)
            logger.info(f"scrcpy 触控坐标平面已更新: {resolved_size[0]}x{resolved_size[1]}")

    def _get_client(self):
        client = self.client_getter()
        if client is None and not self._warned_missing_client:
            logger.warning("scrcpy 触控控制器尚未拿到可用 control socket")
            self._warned_missing_client = True
        return client

    def _get_control(self):
        client = self._get_client()
        control = getattr(client, "control", None) if client is not None else None
        if control is None and not self._warned_missing_client:
            logger.warning("scrcpy 触控控制器尚未拿到可用 control socket")
            self._warned_missing_client = True
        return control

    def _mark_touch_send_failed(self, exc: BaseException) -> None:
        # Retain outstanding contacts for one scoped cleanup attempt.
        if not self._warned_touch_send_error:
            logger.warning(f"scrcpy 触控发送失败，control socket 可能已断开: {exc}")
            self._warned_touch_send_error = True
        else:
            logger.debug(f"scrcpy 触控发送失败: {exc}")

    def _pack_scrcpy_v3_touch(self, action: int, x: int, y: int, touch_id: int) -> bytes:
        width, height = self._layout_size
        pointer_id = int(touch_id) & SCRCPY_POINTER_ID_MASK
        pressure = 0 if int(action) == 1 else 0xFFFF
        return struct.pack(
            SCRCPY_TOUCH_PACKET_FORMAT_V3,
            SCRCPY_CONTROL_TYPE_INJECT_TOUCH_EVENT,
            int(action) & 0xFF,
            pointer_id,
            max(int(x), 0),
            max(int(y), 0),
            max(min(int(width), 0xFFFF), 0),
            max(min(int(height), 0xFFFF), 0),
            pressure,
            0,
            0,
        )

    def _allowed_touch(self, client, action, x, y, touch_id, scope):
        if scope not in {"battle", "ui", "maintenance"} or not self.device_serial:
            return False
        if getattr(getattr(client, "device", None), "serial", None) != self.device_serial:
            return False
        if touch_id == self._move_touch_id:
            if scope != "battle":
                return False
            held = self._touch_active
        elif touch_id == self._tap_touch_id:
            if action == 2:
                return False
            held = self._pending_tap is not None and self._pending_tap[2] == scope
        else:
            return False
        if (
            action not in (0, 1, 2)
            or not 0 <= x < self._layout_size[0]
            or not 0 <= y < self._layout_size[1]
            or (action == 1 and not held)
        ):
            return False
        return permitted(scope, self.device_serial, release=action == 1)

    def _send_scrcpy_v3_touch(
        self, client, action: int, x: int, y: int, touch_id: int, scope: str = "battle"
    ) -> bool:
        from contextlib import nullcontext

        control_socket = getattr(client, "control_socket", None)
        if control_socket is None:
            return False
        lock = getattr(client, "control_socket_lock", None)
        try:
            with lock if lock is not None else nullcontext():
                # Acquiring the socket lock can outlive a command lease.
                if not self._allowed_touch(client, action, x, y, touch_id, scope):
                    return False
                packet = self._pack_scrcpy_v3_touch(action, x, y, touch_id)
                if hasattr(control_socket, "sendall"):
                    control_socket.sendall(packet)
                elif control_socket.send(packet) != len(packet):
                    raise OSError("scrcpy 触控消息不完整")
            self._warned_touch_send_error = False
            return True
        except (ConnectionError, OSError) as exc:
            self._mark_touch_send_failed(exc)
            return False

    def _send_touch(self, action: int, x: int, y: int, touch_id: int, scope: str = "battle") -> bool:
        client = self._get_client()
        if not self._allowed_touch(client, action, x, y, touch_id, scope):
            return False
        control = getattr(client, "control", None) if client is not None else None
        if control is None:
            if not self._warned_missing_client:
                logger.warning("scrcpy 触控控制器尚未拿到可用 control socket")
                self._warned_missing_client = True
            return False
        if getattr(client, "_wzry_use_local_scrcpy_server", False):
            return self._send_scrcpy_v3_touch(client, action, x, y, touch_id, scope)
        try:
            control.touch(int(x), int(y), action, touch_id=touch_id)
            self._warned_touch_send_error = False
            return True
        except (ConnectionError, OSError) as exc:
            self._mark_touch_send_failed(exc)
            return False

    def _release_motion_touch(self) -> None:
        if not self._touch_active:
            return

        x, y = self._last_touch_pos or self.layout.joystick_center
        if not self._send_touch(ACTION_UP, x, y, self._move_touch_id):
            raise OSError("未能释放移动触点")
        self._touch_active = False
        self._last_touch_pos = None
        self._last_move_send_time = 0.0

    def press(self, key):
        normalized = str(key).lower()
        if not permitted(key_scope(normalized), self.device_serial):
            return False
        if normalized in MOVEMENT_KEYS:
            with self._lock:
                self._pressed.add(normalized)
            return
        self.tap(normalized)

    def release(self, key):
        normalized = str(key).lower()
        if normalized in MOVEMENT_KEYS:
            with self._lock:
                self._pressed.discard(normalized)

    def tap(self, key, duration=None):
        normalized = str(key).lower()
        self._refresh_layout_from_client()
        if not permitted(key_scope(normalized), self.device_serial):
            return False
        pos = self.layout.skill_taps.get(normalized)
        if pos is None:
            logger.debug(f"ScrcpyTouchController 忽略未映射按键: {key}")
            return

        x, y = pos
        if duration is None:
            duration = random.uniform(0.04, 0.06)
        with self._command_lock:
            scope = key_scope(normalized)
            if not self._send_touch(ACTION_DOWN, x, y, self._tap_touch_id, scope):
                return False
            self._pending_tap = (x, y, scope)
            try:
                if duration and float(duration) > 0:
                    time.sleep(float(duration))
            finally:
                self.release_pending_tap()
            return True

    def release_pending_tap(self):
        if self._pending_tap is not None:
            x, y, scope = self._pending_tap
            if not self._send_touch(1, x, y, self._tap_touch_id, scope):
                raise OSError("未能释放技能触点")
            self._pending_tap = None

    def pump_once(self, duration_ms: Optional[int] = None) -> bool:
        _ = duration_ms

        with self._command_lock:
            self._refresh_layout_from_client()
            with self._lock:
                pressed = set(self._pressed)
            dx = (1 if "d" in pressed else 0) - (1 if "a" in pressed else 0)
            dy = (1 if "s" in pressed else 0) - (1 if "w" in pressed else 0)
            if dx == 0 and dy == 0:
                self._release_motion_touch()
                return False

            if not permitted("battle", self.device_serial):
                return False
            magnitude = sqrt(dx * dx + dy * dy) or 1.0
            cx, cy = self.layout.joystick_center
            radius = self.layout.joystick_radius
            end_x = int(cx + radius * dx / magnitude)
            end_y = int(cy + radius * dy / magnitude)

            if not self._touch_active:
                if not self._send_touch(ACTION_DOWN, cx, cy, self._move_touch_id):
                    return False
                self._touch_active = True
                self._last_touch_pos = (cx, cy)
            now = time.monotonic()
            heartbeat_due = (
                self._move_heartbeat_seconds <= 0
                or now - self._last_move_send_time >= self._move_heartbeat_seconds
            )
            if self._last_touch_pos != (end_x, end_y) or heartbeat_due:
                if not self._send_touch(ACTION_MOVE, end_x, end_y, self._move_touch_id):
                    return False
                self._last_touch_pos = (end_x, end_y)
                self._last_move_send_time = now
            return True

    def _movement_loop(self) -> None:
        while not self._stop.is_set():
            sent = self.pump_once()
            self._stop.wait(0.02 if sent else 0.05)

    def stop(self) -> None:
        self._stop.set()
        with self._command_lock:
            self._release_motion_touch()
        if self._thread is not None:
            self._thread.join(timeout=1)


class KeyboardController:
    """
    键盘控制器类

    功能说明：
        使用Windows API PostMessage向模拟器窗口发送键盘消息
        支持按键按下、释放、点击等操作
    """

    # 虚拟键码映射表
    # 将字符按键映射到Windows虚拟键码（VK Code）
    # 虚拟键码是Windows系统用于标识按键的数字代码
    VK_CODES = {
        "w": 0x57,
        "a": 0x41,
        "s": 0x53,
        "d": 0x44,  # 方向键WASD
        "q": 0x51,
        "e": 0x45,
        "r": 0x52,
        "t": 0x54,  # 技能键QERT
        "f": 0x46,
        "c": 0x43,
        "u": 0x55,
        "b": 0x42,  # 功能键FCUB
        "1": 0x31,
        "2": 0x32,
        "3": 0x33,
        "4": 0x34,  # 数字键1-4
        "space": 0x20,  # 空格键
    }

    # 扩展键标记集合
    # 这些键在发送消息时需要设置扩展标志位
    EXTENDED_KEYS = {
        "up",
        "down",
        "left",
        "right",
        "home",
        "end",
        "prior",
        "next",
        "insert",
        "delete",
    }

    def __init__(
        self, window_name: Optional[str] = None, hwnd: Optional[int] = None, *, device_serial: str = ""
    ):
        """
        初始化键盘控制器

        功能说明：
            查找目标窗口并建立连接，准备发送键盘消息
            优先查找渲染子窗口（class name 包含 "subWin" 或 "NativeWindow"），
            如果找不到则使用顶层窗口

        参数说明：
            window_name: 目标窗口名称，如果为None则使用默认配置中的窗口名
            hwnd: 直接指定窗口句柄（优先使用），如果提供则跳过窗口查找
        """
        self.device_serial = device_serial
        self._held_keys = set()
        if os.name != "nt":
            raise RuntimeError("MuMu 窗口输入需要 Windows")
        from wzry_ai.device.emulator_manager import EmulatorWindowFinder, HAS_WIN32
        import win32gui

        self._gui = win32gui
        # 如果直接提供了窗口句柄，直接使用
        if hwnd is not None and hwnd != 0:
            self._hwnd = hwnd
            self._top_hwnd = self._gui.GetAncestor(hwnd, 2) or hwnd
            self.window_name = window_name or "Unknown"
            logger.info(f"使用指定窗口句柄: {self._hwnd}")
            return

        # 设置窗口名称，优先使用传入的参数，否则使用默认值
        self.window_name = window_name or DEFAULT_WINDOW_NAME

        # 尝试使用 EmulatorWindowFinder 查找窗口（支持进程名/类名匹配）
        top_hwnd = 0
        if not window_name and HAS_WIN32 and EmulatorWindowFinder is not None:
            try:
                finder = EmulatorWindowFinder()
                # 尝试查找窗口（不检查分辨率，因为我们只需要发送消息）
                hwnd_found, title_found, rect_found, emu_type = finder.find_window(
                    check_resolution=False
                )
                top_hwnd = hwnd_found
                if title_found:
                    self.window_name = title_found
                logger.info(f"通过 EmulatorWindowFinder 找到窗口: '{title_found}' (HWND: {top_hwnd})")
            except Exception as e:
                logger.warning(f"EmulatorWindowFinder 查找失败: {e}，回退到标题查找")
                top_hwnd = 0

        # 如果 finder 没有找到，使用传统标题查找
        if top_hwnd == 0:
            top_hwnd = self._gui.FindWindow(None, self.window_name)
            if top_hwnd == 0:
                # 抛出运行时错误，提示用户检查窗口名称
                raise RuntimeError(f"找不到窗口: {self.window_name}")

        # 尝试查找渲染子窗口
        self._top_hwnd = top_hwnd
        render_hwnd = self._find_render_child_window(top_hwnd)

        if render_hwnd:
            self._hwnd = render_hwnd
            self._render_hwnd = render_hwnd
            logger.info(f"已连接到渲染子窗口: {self.window_name} (HWND: {self._hwnd})")
        else:
            # 降级使用顶层窗口
            self._hwnd = top_hwnd
            self._render_hwnd = None
            logger.info(f"已连接到顶层窗口: {self.window_name} (HWND: {self._hwnd})")

        # 记录初始化成功信息
        logger.info(f"KeyboardController 初始化完成: hwnd={self._hwnd}, 渲染子窗口={self._render_hwnd}")

    def _find_render_child_window(self, parent_hwnd: int) -> Optional[int]:
        """
        查找渲染子窗口

        功能说明：
            使用EnumChildWindows枚举父窗口的所有子窗口，
            查找class name包含"subWin"、"NativeWindow"或MuMu特有的Qt窗口类的渲染窗口

        参数说明：
            parent_hwnd: 父窗口句柄

        返回：
            渲染子窗口句柄，如果找不到则返回None
        """
        child_windows = []

        def enum_child_callback(hwnd, extra):
            """枚举子窗口回调函数"""
            try:
                class_name = self._gui.GetClassName(hwnd)
                child_windows.append((hwnd, class_name))
            except Exception:
                pass
            return True

        # 枚举所有子窗口
        try:
            self._gui.EnumChildWindows(parent_hwnd, enum_child_callback, None)
        except Exception as e:
            logger.warning(f"枚举子窗口时出错: {e}")
            return None

        # 查找渲染子窗口（支持多种class name模式）
        RENDER_CLASS_PATTERNS = [
            "subwin",  # 通用子窗口
            "nativewindow",  # 原生窗口
            "qt5156qwindowicon",  # MuMu 12 Qt5.15 渲染窗口
            "qt5154qwindowicon",  # MuMu Qt5.15.4 渲染窗口
            "qt6qwindowicon",  # MuMu Qt6 渲染窗口
            "qt5qwindowicon",  # MuMu Qt5 渲染窗口
            "nemuwin",  # MuMu 渲染窗口
            "mumurender",  # MuMu 渲染窗口
        ]

        for hwnd, class_name in child_windows:
            class_name_lower = class_name.lower()
            for pattern in RENDER_CLASS_PATTERNS:
                if pattern in class_name_lower:
                    logger.debug(f"找到渲染子窗口: {class_name} (HWND: {hwnd})")
                    return hwnd

        # 没有找到渲染子窗口，尝试使用最大可见子窗口策略
        if child_windows:
            logger.debug("未找到匹配的渲染子窗口，尝试使用最大可见子窗口策略")
            largest_visible = self._find_largest_visible_child(parent_hwnd)
            if largest_visible:
                return largest_visible

        logger.debug(f"未找到渲染子窗口，找到的子窗口: {[(hwnd, cls) for hwnd, cls in child_windows]}")
        return None

    def _find_largest_visible_child(self, parent_hwnd: int) -> Optional[int]:
        """
        查找最大的可见子窗口

        功能说明：
            当无法通过class name匹配渲染窗口时，选择面积最大的可见子窗口

        参数说明：
            parent_hwnd: 父窗口句柄

        返回：
            最大可见子窗口句柄，如果找不到则返回None
        """
        largest_hwnd = None
        largest_area = 0

        def enum_callback(hwnd, extra):
            nonlocal largest_hwnd, largest_area
            try:
                if self._gui.IsWindowVisible(hwnd):
                    rect = self._gui.GetWindowRect(hwnd)
                    width = rect[2] - rect[0]
                    height = rect[3] - rect[1]
                    area = width * height
                    if area > largest_area:
                        largest_area = area
                        largest_hwnd = hwnd
            except Exception:
                pass
            return True

        try:
            self._gui.EnumChildWindows(parent_hwnd, enum_callback, None)
        except Exception as e:
            logger.warning(f"枚举子窗口查找最大可见窗口时出错: {e}")

        if largest_hwnd:
            class_name = self._gui.GetClassName(largest_hwnd)
            logger.debug(
                f"选择最大可见子窗口: {class_name} (HWND: {largest_hwnd}, area: {largest_area})"
            )

        return largest_hwnd

    def _send_key(self, key, is_press):
        """
        发送单个按键消息（内部方法）

        功能说明：
            向目标窗口发送按键按下或释放的消息（使用PostMessage异步发送）

        参数说明：
            key: 要发送的按键字符
            is_press: True表示按下，False表示释放
        """
        if not permitted(key_scope(key), getattr(self, "device_serial", ""), release=not is_press):
            return False
        if not is_press and key not in self._held_keys:
            return False
        from ctypes import windll
        import win32api
        import win32con

        # 检查窗口句柄是否有效
        if not self._hwnd:
            logger.error("PostMessage 失败: 窗口句柄为空，请检查模拟器是否启动")
            return

        # 使用IsWindow验证句柄是否仍然有效
        if not self._gui.IsWindow(self._hwnd):
            logger.error(f"窗口句柄已失效: {self._hwnd}，尝试重新查找")
            # 可以尝试重新初始化
            return

        # 将按键转换为小写，确保大小写不敏感
        normalized_key = key.lower()
        # 检查按键是否在支持的映射表中
        if normalized_key not in self.VK_CODES:
            # 不支持的按键，记录错误日志并返回
            logger.error(f"未知按键: {key}")
            return

        # 获取该按键的虚拟键码
        vk_code = self.VK_CODES[normalized_key]
        # 使用MapVirtualKeyW将虚拟键码转换为扫描码（scancode）
        # 扫描码是键盘硬件层面的按键标识
        scan_code = windll.user32.MapVirtualKeyW(vk_code, 0)

        # 构建lparam参数（消息附加参数）
        # 如果是扩展键，设置第24位扩展标志
        extended = 1 << 24 if normalized_key in self.EXTENDED_KEYS else 0

        # 根据是按下还是释放构建不同的消息参数
        if is_press:
            # WM_KEYDOWN消息：按键按下
            # lparam格式：(扫描码 << 16) | 重复次数(1) | 扩展标志
            lparam = (scan_code << 16) | 1 | extended
            msg = win32con.WM_KEYDOWN
            msg_name = "DOWN"
        else:
            # WM_KEYUP消息：按键释放
            # lparam格式：(扫描码 << 16) | 重复次数 | 扩展标志 | 先前按键状态(1<<30) | 转换状态(1<<31)
            lparam = (scan_code << 16) | 0xC0000001 | extended
            msg = win32con.WM_KEYUP
            msg_name = "UP"

        # 调用Windows API PostMessage异步发送消息到目标窗口
        # PostMessage是异步的，不等待窗口处理完成
        # 注意: pywin32的PostMessage成功时返回None，失败时抛出异常
        try:
            if (
                self._gui.GetAncestor(self._hwnd, 2) != self._top_hwnd
                or self._gui.GetWindowText(self._top_hwnd) != self.window_name
                or (is_press and self._gui.GetForegroundWindow() != self._top_hwnd)
                or not permitted(key_scope(key), self.device_serial, release=not is_press)
            ):
                return False
            win32api.PostMessage(self._hwnd, msg, vk_code, lparam)
            if is_press:
                self._held_keys.add(key)
            else:
                self._held_keys.discard(key)

            # 使用类级别的计数器控制日志频率
            if not hasattr(self, "_key_send_count"):
                self._key_send_count = 0
            self._key_send_count += 1
            # 前10次每次都输出，之后每100次输出一次
            if self._key_send_count < 10:
                logger.debug(f"PostMessage: key={key}, msg={msg_name}, hwnd={self._hwnd}")
            elif self._key_send_count % 100 == 0:
                logger.debug(f"PostMessage (第{self._key_send_count}次): key={key}")
            return True
        except Exception as e:
            logger.error(f"PostMessage 失败: key={key}, hwnd={self._hwnd}, msg={msg_name}, error={e}")

    def press(self, key):
        """
        按下按键（按住不放）

        功能说明：
            发送按键按下消息，但不发送释放消息，实现按住效果

        参数说明：
            key: 要按下的按键字符
        """
        # 调用内部方法发送按下消息
        return self._send_key(key, True)

    def release(self, key):
        """
        释放按键

        功能说明：
            发送按键释放消息，与press方法配对使用

        参数说明：
            key: 要释放的按键字符
        """
        # 调用内部方法发送释放消息
        return self._send_key(key, False)

    def tap(self, key, duration=None):
        """
        点击按键（按下后释放）

        功能说明：
            模拟一次完整的按键点击操作（按下+延迟+释放）
            延迟时间可以随机化，模仿人类操作

        参数说明：
            key: 要点击的按键字符
            duration: 按键持续时间（秒），None则使用随机值(0.04-0.06秒)
        """
        # 如果未指定持续时间，生成随机持续时间（40-60毫秒）
        # 随机延迟可以使操作更像人类而非机器
        if duration is None:
            duration = random.uniform(0.04, 0.06)

        # 发送按下消息
        if not self.press(key):
            return False
        # 等待指定的持续时间
        try:
            time.sleep(duration)
        finally:
            released = self.release(key)
        return released


# 全局键盘控制器实例（单例模式）
# 使用全局变量存储键盘控制器实例，避免重复创建
_keyboard = None


def _get_keyboard():
    """
    获取键盘控制器实例（内部函数）

    功能说明：
        使用单例模式获取键盘控制器实例
        如果实例不存在则创建，存在则直接返回
    """
    # 声明使用全局变量_keyboard
    global _keyboard
    # 检查实例是否已创建
    if _keyboard is None:
        # 实例不存在，创建新的键盘控制器
        if _is_android_input_mode():
            if _is_scrcpy_input_mode():
                _keyboard = ScrcpyTouchController()
            else:
                logger.info("使用 ADB 触控控制器")
                _keyboard = AndroidTouchController()
        else:
            _keyboard = KeyboardController()
    # 返回键盘控制器实例
    return _keyboard


def press(key):
    """
    按下按键（便捷函数）

    功能说明：
        全局便捷函数，无需创建KeyboardController实例即可使用

    参数说明：
        key: 要按下的按键字符
    """
    try:
        if not permitted(key_scope(str(key))):
            return False
        # 获取键盘控制器实例并调用其press方法
        _get_keyboard().press(key)
    except Exception as e:
        logger.error(f"press({key}) 失败: {e}")


def release(key):
    """
    释放按键（便捷函数）

    功能说明：
        全局便捷函数，无需创建KeyboardController实例即可使用

    参数说明：
        key: 要释放的按键字符
    """
    if not permitted(key_scope(str(key)), release=True):
        return False
    # 获取键盘控制器实例并调用其release方法
    _get_keyboard().release(key)


def tap(key, times=1, interval=None):
    """
    点击按键（便捷函数）

    功能说明：
        全局便捷函数，支持多次点击和自定义点击间隔

    参数说明：
        key: 要点击的按键字符
        times: 点击次数，默认为1次
        interval: 点击间隔（秒），None则使用随机值(0.03-0.07秒)
    """
    if not permitted(key_scope(str(key))):
        return False
    kb = _get_keyboard()
    # 循环执行指定次数的点击
    for i in range(times):
        # 调用实例的tap方法，使用随机持续时间
        kb.tap(key, duration=None)
        # 如果不是最后一次点击，添加间隔延迟
        if i < times - 1:
            # 如果未指定间隔，生成随机间隔（30-70毫秒）
            sleep_time = interval if interval is not None else random.uniform(0.03, 0.07)
            # 等待指定时间
            time.sleep(sleep_time)
