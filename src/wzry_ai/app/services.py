"""Game services initialization and management."""

from __future__ import annotations

import cv2
import numpy as np
import os
import re
import subprocess
import time
import threading
from dataclasses import dataclass
from queue import Queue
from typing import Optional

from wzry_ai.control.permissions import Gate, RunOptions, permitted
from wzry_ai.runtime.frame_hub import FrameHub
from wzry_ai.utils.logging_utils import get_logger
from wzry_ai.utils.thread_supervisor import ThreadSupervisor

logger = get_logger(__name__)


def init_emulator(**kwargs):
    from wzry_ai.device.emulator_manager import init_emulator as initialize

    return initialize(**kwargs)


_FRAME_SOURCE_ALIASES = {
    "scrcpy_only": "scrcpy",
    "force_scrcpy": "scrcpy",
    "forced_scrcpy": "scrcpy",
    "python_scrcpy": "scrcpy",
    "adb_screenshot": "adb",
    "screencap": "adb",
    "screenshot": "adb",
}
_FRAME_SOURCE_MODES = {"scrcpy", "auto", "adb"}


def _resolve_frame_source_mode(value: str | None = None) -> str:
    raw_value = value if value is not None else os.environ.get("WZRY_FRAME_SOURCE", "scrcpy")
    normalized = _FRAME_SOURCE_ALIASES.get(raw_value.strip().lower(), raw_value.strip().lower())
    if normalized in _FRAME_SOURCE_MODES:
        return normalized
    logger.warning(f"未知 WZRY_FRAME_SOURCE={raw_value!r}，使用 scrcpy 强制帧源")
    return "scrcpy"


def _resolve_scrcpy_first_frame_timeout(value: str | None = None) -> float:
    raw_value = value if value is not None else os.environ.get("WZRY_SCRCPY_FIRST_FRAME_TIMEOUT", "10.0")
    try:
        timeout = float(str(raw_value).strip())
    except ValueError:
        logger.warning(f"无效 WZRY_SCRCPY_FIRST_FRAME_TIMEOUT={raw_value!r}，使用 10 秒")
        return 10.0
    return max(1.0, min(30.0, timeout))


@dataclass
class AndroidDeviceConfig:
    """已连接Android设备的运行时配置。"""

    serial: str
    window_title: str
    client_size: tuple[int, int]
    port: int = 0
    window_rect: tuple[int, int, int, int] = (0, 0, 0, 0)
    saved_at: str = ""


class GameServices:
    """管理所有游戏服务的生命周期"""

    def __init__(self, adb_device: Optional[str] = None, *, options: RunOptions | None = None):
        options = options or RunOptions.from_env(device=adb_device)
        if options.mode == "replay":
            raise ValueError("录像不应初始化设备服务")
        self.gate = Gate(options)
        if adb_device and options.device and adb_device != options.device:
            raise ValueError("会话设备和授权设备不一致")
        self.adb_device = options.device or adb_device
        self.hub = FrameHub(self.adb_device or "unbound")
        self.source = ""
        self._stream_thread: threading.Thread | None = None
        self._stream_error: Exception | None = None
        self._closed = False
        self._windows_open = False
        self.emulator_config = None
        self.scrcpy_tool = None
        self.practice_guard = None
        self.frame_container = [None]
        self.frame_update_counter = [0]
        self._adb_screenshot_stop = threading.Event()
        self._adb_screenshot_thread: Optional[threading.Thread] = None

        # 队列
        self.skill_queue = Queue(maxsize=1)
        self.status_queue = Queue(maxsize=5)
        self.model1_data_queue = Queue(maxsize=1)
        self.model2_data_queue = Queue(maxsize=1)
        self.pause_event = threading.Event()
        self.pause_event.set()  # 默认暂停

        # 检测器和执行器
        self.template_matcher = None
        self.click_executor = None
        self.state_detector = None
        self.thread_supervisor = ThreadSupervisor()

        # 状态
        self.combat_active = False
        self.modules_loaded = False
        self.current_hero_name = None

    def initialize(self) -> bool:
        """Acquire just the selected frame source. No implicit combat or skill workers."""
        if self.source or self._closed:
            raise RuntimeError("此会话已启动或已关闭")
        try:
            if os.environ.get("WZRY_ONE_MATCH") == "1":
                from wzry_ai.config import ADB_PATH
                from wzry_ai.device.practice_guard import PracticeGuard

                if (
                    self.gate.options.mode != "execute"
                    or self.gate.options.scopes - {"battle", "maintenance"}
                    or _resolve_frame_source_mode() != "scrcpy"
                    or os.getenv("WZRY_INPUT_MODE", "auto").strip().lower()
                    not in {"auto", "scrcpy", "scrcpy_touch"}
                    or not self._should_use_android_device()
                    or os.environ.get("WZRY_PRACTICE_CONFIRMED") != "1"
                ):
                    raise ValueError("单局执行只允许已确认的手机练习和局内权限")
                self.practice_guard = PracticeGuard(ADB_PATH, self.gate)
                self.practice_guard.start()
            if not self.adb_device or not self._init_emulator():
                raise RuntimeError("设备初始化失败")
            self.hub = FrameHub(self.adb_device)
            self._init_scrcpy()
            return True
        except Exception as exc:
            logger.error("启动帧源失败 %s", exc)
            self.cleanup()
            return False

    def _init_emulator(self) -> bool:
        """初始化设备连接（MuMu模拟器或已连接Android设备）"""
        try:
            if self._should_use_android_device():
                return self._init_android_device()

            from wzry_ai.config import ADB_PATH

            self.emulator_config = init_emulator(adb_path=ADB_PATH, serial=self.adb_device)
            if self.adb_device and self.adb_device != self.emulator_config.serial:
                raise RuntimeError("MuMu 窗口与指定 ADB 设备不符")
            self.adb_device = self.emulator_config.serial
            logger.info(f"模拟器窗口: {self.emulator_config.window_title}")
            logger.info(f"ADB设备: {self.adb_device}")
            logger.info(
                f"分辨率: {self.emulator_config.client_size[0]}x{self.emulator_config.client_size[1]}"
            )
            return True
        except (OSError, RuntimeError, ConnectionError) as e:
            logger.error(f"模拟器初始化失败: {e}")
            logger.error("请确保模拟器已启动，分辨率为 1920x1080")
            return False

    def _init_android_device(self) -> bool:
        """初始化已通过ADB连接的Android设备。"""
        from wzry_ai.config import DEFAULT_REGIONS

        serial = self.adb_device
        if not serial:
            logger.error("未指定Android设备序列号")
            return False

        fallback_size = (
            DEFAULT_REGIONS["full"]["width"],
            DEFAULT_REGIONS["full"]["height"],
        )
        with self.gate.authorize("prepare"):
            self._prepare_android_device(serial)
        client_size = self._query_android_device_size(serial) or fallback_size

        self.adb_device = serial
        self.emulator_config = AndroidDeviceConfig(
            serial=serial,
            window_title=f"Android device {serial}",
            client_size=client_size,
            saved_at=time.strftime("%Y-%m-%d %H:%M:%S"),
        )

        logger.info("=" * 50)
        logger.info("初始化成功")
        logger.info("  设备类型: Android真机/通用ADB设备")
        logger.info("已绑定 Android 设备")
        logger.info(f"  屏幕大小: {client_size[0]}x{client_size[1]}")
        logger.info("=" * 50)
        return True

    def _should_use_android_device(self) -> bool:
        """判断是否跳过MuMu窗口探测，直接使用已连接Android设备。"""
        from wzry_ai.config import DEVICE_MODE

        mode = os.environ.get("WZRY_DEVICE_MODE", DEVICE_MODE).strip().lower()
        if mode in {"android", "phone", "device", "physical"}:
            return True
        if mode in {"mumu", "emulator", "simulator"}:
            return False

        if not self.adb_device:
            return False
        return not self._is_local_tcp_serial(self.adb_device)

    @staticmethod
    def _is_local_tcp_serial(serial: str) -> bool:
        """MuMu等本地模拟器通常使用127.0.0.1:port形式。"""
        normalized = serial.strip().lower()
        return (
            normalized.startswith("127.0.0.1:")
            or normalized.startswith("localhost:")
            or normalized.startswith("[::1]:")
        )

    def _query_android_device_size(self, serial: str) -> Optional[tuple[int, int]]:
        """通过ADB读取Android设备屏幕尺寸。"""
        from wzry_ai.config import ADB_PATH

        startupinfo = None
        if os.name == "nt":
            startupinfo = subprocess.STARTUPINFO()
            startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW

        try:
            result = subprocess.run(
                [ADB_PATH, "-s", serial, "shell", "wm", "size"],
                capture_output=True,
                text=True,
                timeout=5,
                startupinfo=startupinfo,
            )
        except (OSError, subprocess.TimeoutExpired) as e:
            logger.warning(f"读取Android设备屏幕尺寸失败: {e}")
            return None

        if result.returncode != 0:
            stderr = result.stderr.strip()
            logger.warning(f"读取Android设备屏幕尺寸失败: {stderr}")
            return None

        matches = re.findall(r"(?:Physical|Override) size:\s*(\d+)x(\d+)", result.stdout)
        if not matches:
            logger.warning(f"无法解析Android设备屏幕尺寸: {result.stdout.strip()}")
            return None

        return int(matches[-1][0]), int(matches[-1][1])

    def _prepare_android_device(self, serial: str, command_runner=None) -> None:
        """显式授权后才允许唤醒、解锁和修改常亮设置。"""
        if not permitted("prepare", serial):
            return
        from wzry_ai.config import ADB_PATH

        startupinfo = None
        if os.name == "nt":
            startupinfo = subprocess.STARTUPINFO()
            startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW

        runner = command_runner or subprocess.run
        commands = [
            [ADB_PATH, "-s", serial, "shell", "input", "keyevent", "KEYCODE_WAKEUP"],
            [ADB_PATH, "-s", serial, "shell", "wm", "dismiss-keyguard"],
            [ADB_PATH, "-s", serial, "shell", "svc", "power", "stayon", "true"],
        ]

        for command in commands:
            if not permitted("prepare", serial):
                return
            try:
                result = runner(
                    command,
                    capture_output=True,
                    text=True,
                    timeout=5,
                    startupinfo=startupinfo,
                )
            except (OSError, subprocess.TimeoutExpired) as e:
                logger.warning(f"Android设备准备命令失败: {command[3:]}: {e}")
                continue

            if getattr(result, "returncode", 0) != 0:
                stderr = getattr(result, "stderr", "") or ""
                logger.debug(f"Android设备准备命令未生效: {command[3:]}: {stderr.strip()}")

        logger.info("已发送Android设备唤醒/常亮指令")

    def _create_debug_windows(self):
        """创建调试窗口"""
        if os.environ.get("WZRY_DEBUG_WINDOWS", "1").strip().lower() in {
            "0",
            "false",
            "no",
            "off",
        }:
            logger.info("OpenCV debug windows disabled")
            return
        from wzry_ai.config import DEFAULT_REGIONS

        self._windows_open = True
        cv2.namedWindow("EVE", cv2.WINDOW_NORMAL)
        cv2.namedWindow("EVE Check", cv2.WINDOW_NORMAL)
        cv2.moveWindow("EVE", 50, 50)
        cv2.moveWindow("EVE Check", 700, 50)
        cv2.imshow("EVE", np.zeros((360, 640, 3), dtype=np.uint8))

        _mm = DEFAULT_REGIONS["minimap"]
        cv2.resizeWindow("EVE Check", _mm["width"], _mm["height"])
        cv2.imshow("EVE Check", np.zeros((300, 300, 3), dtype=np.uint8))
        cv2.waitKey(1)
        logger.info("调试窗口已创建 (EVE / EVE Check)")

    def _init_state_detection(self):
        """初始化状态检测系统"""
        logger.info("初始化状态检测系统...")
        from wzry_ai.game_manager import TemplateMatcher, ClickExecutor, GameStateDetector

        self.template_matcher = TemplateMatcher(match_scale=1.0)
        self.click_executor = ClickExecutor(adb_device=self.adb_device, use_adb=True)  # pyright: ignore[reportArgumentType]
        self.state_detector = GameStateDetector(
            self.template_matcher,
            self.click_executor,
            confirm_threshold=3,
            unknown_threshold=10,
        )
        logger.info("状态检测系统初始化完成")

    def _listener(self):
        generation = self.hub.generation

        def publish(image, *, at=None):
            if self.hub.publish(image, generation, at=at):
                frame = self.hub.latest
                if frame is not None:
                    self.frame_container[0] = frame.image
                    self.frame_update_counter[0] = frame.number

        return publish

    def _init_scrcpy(self):
        """Own the decoder thread so that fallback cannot leave an old stream alive."""
        mode = _resolve_frame_source_mode()
        if not self.adb_device:
            raise RuntimeError("需明确指定设备")
        if mode == "adb":
            self.source = "adb"
            self._start_adb_screenshot_fallback(self._listener())
            return

        self._stream_error = None
        try:
            import scrcpy
            from wzry_ai.device.ScrcpyTool import ScrcpyTool

            self.scrcpy_tool = ScrcpyTool(device_serial=self.adb_device)
            client = self.scrcpy_tool.client
            client._wzry_control_enabled = (
                self._should_use_android_device()
                and os.getenv("WZRY_INPUT_MODE", "auto").strip().lower()
                not in {"adb", "android", "touch"}
                and any(self.gate.allows(s) for s in ("ui", "battle", "maintenance"))
            )
            client.add_listener(scrcpy.EVENT_FRAME, self._listener())
            client.max_fps = 30

            def stream():
                try:
                    client.start(threaded=False)
                except Exception as exc:
                    self._stream_error = exc
                finally:
                    if self._closed or self.scrcpy_tool is None:
                        client.stop()

            self._stream_thread = threading.Thread(target=stream, name="ScrcpyStream", daemon=True)
            self._stream_thread.start()
            timeout = _resolve_scrcpy_first_frame_timeout()
            if not self._wait_for_first_scrcpy_frame(timeout=timeout):
                raise RuntimeError(self._stream_error or f"{timeout:.1f} 秒内未收到有效首帧")
            self.source = "scrcpy"
        except Exception as exc:
            self._stop_source()
            if mode != "auto" or not self._should_use_android_device():
                raise RuntimeError(f"scrcpy 强制帧源启动失败 {exc}") from exc
            logger.warning("scrcpy 不可用，退到 ADB 截图观察 %s", exc)
            self.gate.revoke()
            self.source = "adb"
            self._start_adb_screenshot_fallback(self._listener())

    def _wait_for_first_scrcpy_frame(self, timeout: float = 2.0) -> bool:
        deadline = time.monotonic() + timeout
        cursor = self.hub.subscribe()
        while time.monotonic() < deadline:
            if cursor.read(0.05) is not None:
                return True
            if self._stream_error or not self._stream_thread.is_alive():
                break
        return False

    def _start_adb_screenshot_fallback(self, on_frame) -> None:
        """启动ADB screencap后备帧源，用于不兼容scrcpy视频流的真机。"""
        if self._adb_screenshot_thread is not None and self._adb_screenshot_thread.is_alive():
            return

        self._adb_screenshot_stop.clear()
        fps_raw = os.environ.get("WZRY_ADB_SCREENSHOT_FPS", "8")
        try:
            fps = max(1.0, min(15.0, float(fps_raw)))
        except ValueError:
            fps = 8.0
        interval = 1.0 / fps

        def run_loop() -> None:
            logger.info(f"ADB截图帧源启动，目标FPS: {fps:.1f}")
            while not self._adb_screenshot_stop.is_set():
                started = time.monotonic()
                frame = self._capture_adb_screenshot_frame()
                if frame is not None:
                    on_frame(frame, at=started)
                elapsed = time.monotonic() - started
                self._adb_screenshot_stop.wait(max(0.0, interval - elapsed))
            logger.info("ADB截图帧源已停止")

        self._adb_screenshot_thread = threading.Thread(
            target=run_loop,
            name="AdbScreenshotFrameSource",
            daemon=True,
        )
        self._adb_screenshot_thread.start()

    def _capture_adb_screenshot_frame(self) -> Optional[np.ndarray]:
        """通过ADB screencap抓取一帧并解码成BGR图像。"""
        from wzry_ai.config import ADB_PATH

        if not self.adb_device:
            return None

        try:
            result = subprocess.run(
                [ADB_PATH, "-s", self.adb_device, "exec-out", "screencap", "-p"],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=3,
                check=False,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            logger.debug(f"ADB截图失败: {exc}")
            return None

        if result.returncode != 0 or not result.stdout:
            stderr = result.stderr.decode("utf-8", errors="replace").strip()
            logger.debug(f"ADB截图命令失败: {stderr or result.returncode}")
            return None

        data = np.frombuffer(result.stdout, dtype=np.uint8)
        frame = cv2.imdecode(data, cv2.IMREAD_COLOR)
        if frame is None:
            logger.debug("ADB截图解码失败")
            return None
        return frame

    def _stop_source(self) -> None:
        self.hub.invalidate()
        self.frame_container[0] = None
        self._adb_screenshot_stop.set()
        if self.practice_guard:
            self.practice_guard.close()
            self.practice_guard = None
        if self.scrcpy_tool:
            try:
                self.scrcpy_tool.client.stop()
            except Exception as exc:
                logger.warning("关闭 scrcpy 通道失败 %s", exc)
        for thread in (self._stream_thread, self._adb_screenshot_thread):
            if thread and thread is not threading.current_thread():
                thread.join(timeout=3.5)
                if thread.is_alive():
                    raise RuntimeError(f"旧帧源仍在运行 {thread.name}，拒绝启动新帧源")
        self._stream_thread = self._adb_screenshot_thread = self.scrcpy_tool = None
        self.source = ""

    def reconnect(self):
        if self._closed:
            raise RuntimeError("会话已结束")
        self.gate.revoke()
        self._stop_source()
        self._init_scrcpy()

    def cleanup(self):
        if self._closed:
            return
        self._closed = True
        self.gate.revoke()
        self.hub.close()
        self.thread_supervisor.stop_event.set()
        try:
            self._stop_source()
        finally:
            self.thread_supervisor.stop_all()
            if self._windows_open:
                cv2.destroyAllWindows()


__all__ = ["GameServices"]
