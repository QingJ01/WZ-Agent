"""设备通信模块 - ADB、Scrcpy、模拟器管理"""

from importlib import import_module


def __getattr__(name):
    if name not in __all__:
        raise AttributeError(name)
    source = "emulator_manager"
    if name in {"tap", "swipe", "ADBTool"}:
        source = "ADBTool"
    if name == "ScrcpyTool":
        source = "ScrcpyTool"
    value = getattr(import_module(f".{source}", __name__), name)
    globals()[name] = value
    return value


__all__ = [
    # ADB工具
    "ADBTool",
    "tap",
    "swipe",
    # Scrcpy工具
    "ScrcpyTool",
    # 模拟器管理
    "EmulatorManager",
    "EmulatorPortFinder",
    "EmulatorWindowFinder",
    "MuMuConfigManager",
    "MuMuConfig",
    "ADBPathFinder",
    "get_adb_path",
    "init_emulator",
    "init_mumu",
    "HAS_WIN32",
]
