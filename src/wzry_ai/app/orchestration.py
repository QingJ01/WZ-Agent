"""Package-owned runtime orchestration entry."""

from __future__ import annotations

import os
from typing import Optional


def main(adb_device: Optional[str] = None) -> None:
    """Own the stable packaged runtime entry without resolving through shims."""
    # 导入bootstrap并初始化环境
    from .bootstrap import bootstrap_runtime_environment

    logger = bootstrap_runtime_environment()

    # 导入配置
    resolved_device = adb_device or os.environ.get("WZRY_ADB_DEVICE", "").strip()
    from wzry_ai.config.hero_profiles import PROFILES

    logger.info("WZ-Agent · 5v5 人机练习 · " + " / ".join(p.display for p in PROFILES.values()))

    # 导入并调用主游戏循环
    from .game_loop import run_game_loop

    run_game_loop(adb_device=resolved_device)


__all__ = ["main"]
