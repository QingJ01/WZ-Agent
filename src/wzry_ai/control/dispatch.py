"""Single writer. No controller exists until the first permitted device command."""

from __future__ import annotations

from time import monotonic, sleep

from wzry_ai.config.keys import ACTION_KEYS, KEY_MOVE_DOWN, KEY_MOVE_LEFT, KEY_MOVE_RIGHT, KEY_MOVE_UP
from wzry_ai.runtime.contracts import Receipt
from .arbiter import valid_shape, arbitrate
from .permissions import key_scope, permitted


def _keys(point):
    x, y = point
    keys = set()
    if abs(x) > 0.38:
        keys.add(KEY_MOVE_RIGHT if x > 0 else KEY_MOVE_LEFT)
    if abs(y) > 0.38:
        keys.add(KEY_MOVE_DOWN if y > 0 else KEY_MOVE_UP)
    return keys


class SessionTransport:
    """Write through the selected client's control channel, never the global client."""

    def __init__(self, serial, layout, backend, *, client=None, window="", runner=None):
        if backend not in {"scrcpy", "adb", "win32"}:
            raise ValueError("未知控制后端")
        self.serial = serial
        self.layout = layout
        self.backend = backend
        self.client = client
        self.window = window
        self.runner = runner
        self._controller = None
        self._adb = None
        self._contact = None
        self._tap = None

    def _get_adb(self):
        if self._adb is None:
            from wzry_ai.config.base import ADB_PATH
            from wzry_ai.utils.keyboard_controller import AndroidTouchController

            self._adb = AndroidTouchController(
                adb_path=ADB_PATH,
                device_serial=self.serial,
                command_runner=self.runner,
                auto_start=False,
                screen_size=self.layout.touch,
            )
        return self._adb

    def _get_controller(self):
        if self._controller is not None:
            return self._controller
        if self.backend == "win32":
            from wzry_ai.utils.keyboard_controller import KeyboardController

            if not self.window:
                raise ValueError("未绑定 MuMu 窗口")
            self._controller = KeyboardController(window_name=self.window, device_serial=self.serial)
        elif self.backend == "scrcpy":
            from wzry_ai.utils.keyboard_controller import ScrcpyTouchController

            if self.client is None or tuple(self.client.resolution or ()) != self.layout.video:
                raise ValueError("scrcpy 画面与校准不符")
            self._controller = ScrcpyTouchController(
                device_serial=self.serial,
                auto_start=False,
                client_getter=lambda: self.client,
                screen_size=self.layout.video,
            )
        else:
            self._controller = self._get_adb()
        return self._controller

    def _point(self, p):
        convert = self.layout.to_video if self.backend == "scrcpy" else self.layout.to_touch
        return tuple(map(round, convert(p)))

    def _adb_tap(self, point, scope):
        adb = self._get_adb()
        x, y = map(round, self.layout.to_touch(point))
        adb._run_command(adb._adb_base_command() + ["shell", "input", "tap", str(x), str(y)], scope)
        return True

    def _steer(self, controller, direction):
        if self.backend == "win32":
            target = _keys(direction)
            old = set(controller._held_keys)
            return all(controller.release(k) for k in sorted(old - target)) and all(
                controller.press(k) for k in sorted(target - old)
            )
        cx, cy, r = self.layout.joystick
        start = self._point((cx, cy))
        end = self._point((cx + direction[0] * r, cy + direction[1] * r))
        if self.backend == "adb" and controller.movement_mode == "swipe":
            # Keep legacy finite swipes bounded by the movement lease.
            controller._run_command(
                controller._adb_base_command()
                + ["shell", "input", "swipe", *map(str, (*start, *end)), "100"]
            )
            return True

        def send(code, pos):
            if self.backend == "adb":
                controller._run_motion_event("DOWN" if code == 0 else "MOVE", *pos)
                return True
            return controller._send_touch(code, *pos, controller._move_touch_id)

        if self._contact is None:
            if not send(0, start):
                return False
            self._contact = start
            controller._touch_active = True
        if not send(2, end):
            return False
        self._contact = end
        return True

    def send(self, i):
        if not valid_shape(i) or not permitted(i.scope, self.serial):
            return False
        if i.scope == "ui" and self.backend != "scrcpy":
            return self._adb_tap(i.point, i.scope)
        c = self._get_controller()
        if self.backend == "scrcpy" and tuple(self.client.resolution or ()) != self.layout.video:
            return False
        if i.action == "move":
            return self._steer(c, i.point)
        if self.backend == "win32":
            return c.tap(ACTION_KEYS[i.action], duration=0.04)
        point = i.point if i.scope == "ui" else self.layout.taps[ACTION_KEYS[i.action]]
        if self.backend == "adb":
            return self._adb_tap(point, i.scope)
        x, y = self._point(point)
        if not c._send_touch(0, x, y, c._tap_touch_id, i.scope):
            return False
        self._tap = c._pending_tap = (x, y, i.scope)
        try:
            sleep(0.04)
        finally:
            c.release_pending_tap()
            self._tap = None
        return True

    def release(self, scope):
        c = self._controller
        if c is None:
            return True
        ok = True
        if self.backend == "win32":
            for k in list(c._held_keys):
                if key_scope(k) == scope:
                    ok = bool(c.release(k)) and ok
            return ok
        if self._tap and self._tap[2] == scope:
            try:
                c.release_pending_tap()
                self._tap = None
            except OSError:
                ok = False
        if scope == "battle" and self._contact:
            if self.backend == "scrcpy":
                if not c._send_touch(1, *self._contact, c._move_touch_id):
                    return False
            else:
                c._run_motion_event("UP", *self._contact)
            self._contact = None
            c._touch_active = False
        return ok


class Dispatcher:
    """The caller serializes apply, tick and stop. Any thread may revoke the gate."""

    def __init__(self, gate, transport, layout, generation):
        self.gate = gate
        self.transport = transport
        self.layout = layout
        self.generation = generation
        self.last = -1
        self.episode = None
        self.hero = ""
        self.active = set()
        self.lease = -1.0
        self.last_release = None

    def _release(self):
        if not self.active:
            return None
        ok = True
        for scope in sorted(self.active):
            try:
                with self.gate.authorize(scope, cleanup=True) as allowed:
                    if not allowed or not self.transport.release(scope):
                        ok = False
            except Exception:
                ok = False
        self.active.clear()
        self.lease = -1.0
        if not ok:
            self.gate.revoke()
        self.last_release = Receipt(
            f"{self.generation}/cleanup/{self.last}",
            "release",
            "released" if ok else "unconfirmed",
            "cleanup",
        )
        return self.last_release

    def tick(self, now=None):
        if self.gate.revoked or (monotonic() if now is None else now) >= self.lease:
            return self._release()
        return None

    def stop(self):
        self.gate.revoke()
        return self._release()

    def _invalid(self, obs, d):
        if self.gate.revoked:
            return "revoked"
        if self.gate.options.mode != "execute":
            return self.gate.options.mode
        if self.transport.serial != self.gate.options.device:
            return "wrong_device"
        if d.generation != obs.generation or self.generation != obs.generation:
            return "stale_generation"
        if d.frame != obs.frame or self.last >= obs.frame or obs.at > monotonic() + 0.005:
            return "out_of_order"
        if self.layout.fingerprint != obs.layout:
            return "layout_changed"
        if d.blocked or obs.ui.blocked:
            return d.blocked or obs.ui.blocked
        if d.stage != obs.ui.state or not obs.fresh("ui", 350):
            return "stale_ui"
        if obs.ui.confidence < 0.8:
            return "stale_ui"
        if d.stage == "in_game":
            from wzry_ai.battle.hero_registry import HERO_REGISTRY, episode_policy_class

            if d.world.get("practice") is not True:
                return "practice_unconfirmed"
            key = d.world.get("hero_key")
            if not key or not d.hero or d.episode < 1:
                return "no_identity"
            if HERO_REGISTRY.get(d.hero, {}).get("key") != key:
                return "unsupported_hero"
            found = (
                [
                    v.key
                    for v in obs.minimap
                    if v.team == "self" and v.confidence >= 0.8 and 0 <= v.x < 360 and 0 <= v.y < 380
                ]
                if obs.fresh("minimap")
                else []
            )
            if found != [key] or self.hero and self.hero != key:
                return "identity_changed"
            if self.episode is not None and d.episode < self.episode:
                return "old_episode"
            self.hero = key
            try:
                _, profile = episode_policy_class(key)
                allowed = profile.allowed_actions()
                learned = profile.learned_actions
            except (ImportError, AttributeError, KeyError, ValueError):
                return "strategy_unavailable"
        else:
            from wzry_ai.game_manager.practice_flow import TARGETS, PRACTICE_ONLY, SETTLEMENT

            if d.stage in {"hall", "battle_room"} | SETTLEMENT:
                self.hero = ""
            if d.stage in (PRACTICE_ONLY | SETTLEMENT) and d.world.get("practice") is not True:
                return "practice_unconfirmed"
            valid_targets = {TARGETS.get(d.stage)}
            if d.stage == "hero_select":
                valid_targets = {
                    "hero:yao",
                    "hero:caiwenji",
                    "hero:mingshiyin",
                    "hero_confirm",
                    "lane_support",
                    "all_lane",
                }
            if any(i.target not in valid_targets for i in d.accepted):
                return "stale_ui"
            allowed = {"tap"}
            learned = ()
        # Re-validate even the shape and mutual exclusion of a faulty policy output.
        checked, _ = arbitrate(
            d.accepted,
            allowed=allowed,
            stage=d.stage,
            concurrent=getattr(self.transport, "backend", None) != "adb",
            learned=learned,
        )
        if checked != d.accepted or any(i not in d.proposed for i in d.accepted):
            return "invalid_action"
        return ""

    def apply(self, obs, d):
        invalid = self._invalid(obs, d)
        if (
            invalid
            in {
                "wrong_device",
                "stale_generation",
                "out_of_order",
                "layout_changed",
                "selection_mismatch",
                "unsupported_hero",
                "ambiguous_self",
                "manual_intervention",
                "invalid_action",
                "identity_changed",
                "old_episode",
                "match_cancelled",
                "retry_budget",
                "stage_timeout",
                "strategy_unavailable",
                "unexpected_transition",
            }
            or obs.ui.blocked
        ):
            self.gate.revoke()
        self.last = max(self.last, obs.frame)
        if invalid or self.episode != d.episode or not any(i.action == "move" for i in d.accepted):
            self._release()
        self.episode = d.episode
        receipts = []
        moving = False
        for idx, i in enumerate(d.accepted):
            now = monotonic()
            until = obs.at + i.ttl_ms / 1000
            reason = invalid
            result = "rejected"
            if not reason:
                if self.gate.revoked:
                    reason = "revoked"
                elif now >= until:
                    reason = "expired"
                    self.gate.revoke()
                elif not valid_shape(i) or (d.stage == "in_game") != (i.scope != "ui"):
                    reason = "invalid_action"
                elif i.scope == "ui" and (
                    obs.ui.hits.get(i.target) != i.point or i.reason != obs.ui.state
                ):
                    reason = "stale_ui"
                elif not self.gate.allows(i.scope):
                    reason = "scope_denied"
            if not reason:
                try:
                    with self.gate.authorize(i.scope, until=until) as allowed:
                        if not allowed:
                            reason = "expired"
                            self.gate.revoke()
                        else:
                            self.active.add(i.scope)
                            if not self.transport.send(i):
                                raise OSError("设备未接受请求")
                            result, reason = "sent", "ok"
                            if i.action == "move":
                                moving = True
                                self.lease = until
                            elif i.scope != "battle" or self.lease < 0:
                                self.active.discard(i.scope)
                except Exception as exc:
                    result, reason = "failed", type(exc).__name__
                    self.gate.revoke()
            receipts.append(
                Receipt(
                    d.request_id(idx),
                    i.action,
                    result,
                    reason,
                    i.target,
                    latency_ms=round(1000 * (now - obs.at), 3),
                    duration_ms=round(1000 * (monotonic() - now), 3),
                )
            )
        if not moving or self.gate.revoked:
            self._release()
        return tuple(receipts)
