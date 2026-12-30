"""Stop a single phone practice session on focus loss."""

from __future__ import annotations

import subprocess
import threading
from time import monotonic


FOCUS = r"dumpsys window displays | grep mCurrentFocus | grep -q 'com\.tencent\.tmgp\.sgame/'"


class PracticeGuard:
    """Keep a second foreground check independent of the video recognizer."""

    def __init__(self, adb, gate):
        self.adb = [adb, "-s", gate.options.device]
        self.gate = gate
        self.closed = threading.Event()
        self.error = ""
        self.checker = None
        self.last_verified = -1.0
        self.in_match = False
        self.empty_since = None
        self.respawn_since = None

    def finish_reason(self, obs, decision, heroes):
        """No input can be authorized by this check. Only end the single run."""
        from wzry_ai.game_manager.practice_flow import SETTLEMENT

        if obs.ui.state in SETTLEMENT or decision.episode > 1:
            return "单局练习结束"
        if decision.hero:
            if decision.world.get("hero_key") not in heroes:
                return "当前英雄与配置不符"
            self.in_match = True
        if not self.in_match:
            return ""
        if obs.ui.state not in {"unknown", "in_game"} or obs.ui.blocked:
            return "已离开对局或需要人工接管"
        # A spectator countdown can outlast every detected portrait. Keep the
        # UI unknown and the writer suspended. Never wait on a frozen overlay
        # forever or extend the normal three-second timeout after it vanishes.
        if obs.ui.state == "unknown" and not obs.minimap and not obs.bars:
            if obs.ui.source == "respawn" and not decision.accepted:
                if self.respawn_since is None:
                    self.respawn_since = obs.at
                if obs.at - self.respawn_since < 65:
                    self.empty_since = None
                    return ""
            if self.empty_since is None:
                self.empty_since = obs.at
            if obs.at - self.empty_since >= 3.0:
                return "小地图和血条持续消失，已停止单局控制"
        else:
            self.empty_since = None
            self.respawn_since = None
        return ""

    def foreground(self):
        try:
            return (
                subprocess.run(
                    self.adb + ["shell", FOCUS],
                    timeout=2,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                ).returncode
                == 0
            )
        except (OSError, subprocess.SubprocessError):
            return False

    def _fault(self, reason):
        if not self.closed.is_set():
            self.error = reason
            self.gate.revoke()
            self.closed.set()

    def _watch(self):
        while not self.closed.wait(0.10):
            if not self.foreground():
                self._fault("游戏已离开前台或连接中断")
                return
            self.last_verified = monotonic()

    def start(self):
        if not self.foreground():
            raise RuntimeError("请先确认指定设备上的游戏处于前台")
        self.last_verified = monotonic()
        self.checker = threading.Thread(target=self._watch, name="GameFocus", daemon=True)
        self.checker.start()

    def close(self):
        self.closed.set()
        if self.checker:
            self.checker.join(timeout=2.5)
