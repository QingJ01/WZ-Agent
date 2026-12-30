"""Single writer. No controller exists until the first permitted device command."""

from __future__ import annotations

from time import monotonic

from wzry_ai.config.hero_profiles import HERO_TARGETS, PROFILES
from wzry_ai.config.keys import (
    ACTION_KEYS,
    KEY_MOVE_DOWN,
    KEY_MOVE_LEFT,
    KEY_MOVE_RIGHT,
    KEY_MOVE_UP,
)
from wzry_ai.detection.attachment import RiderTrack
from wzry_ai.movement.camera import CameraTrack, camera_actions
from wzry_ai.runtime.contracts import Receipt

from .aim import in_range, uncertain_targets, verified
from .arbiter import arbitrate, valid_shape
from .permissions import permitted
from .recovery import ATTENTION_AFTER, CRITICAL, HARD, IDENTITY_FAULTS, Suspension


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
        self.button_due = -1.0
        self.button_scope = ""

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
            old = set(controller._held_keys) & {
                KEY_MOVE_DOWN,
                KEY_MOVE_UP,
                KEY_MOVE_LEFT,
                KEY_MOVE_RIGHT,
            }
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
        if i.aim and (self.backend != "scrcpy" or not self.layout.aim_radius):
            return False
        if i.scope == "ui" and self.backend != "scrcpy":
            return self._adb_tap(i.point, i.scope)
        c = self._get_controller()
        if self.backend == "scrcpy" and tuple(self.client.resolution or ()) != self.layout.video:
            return False
        if i.action == "move":
            return self._steer(c, i.point)
        if self.button_scope:
            return False
        if self.backend == "win32":
            key = ACTION_KEYS[i.action]
            if not c.press(key):
                return False
            self._tap = (key, None, i.scope)
            self.button_due, self.button_scope = monotonic() + 0.04, i.scope
            return True
        point = i.point if i.scope == "ui" else self.layout.taps[ACTION_KEYS[i.action]]
        if self.backend == "adb":
            return self._adb_tap(point, i.scope)
        x, y = self._point(point)
        if not c._send_touch(0, x, y, c._tap_touch_id, i.scope):
            return False
        self._tap = c._pending_tap = (x, y, i.scope)
        self.button_due, self.button_scope = monotonic() + 0.04, i.scope
        if i.aim:
            dest = self._point(tuple(p + u * self.layout.aim_radius for p, u in zip(point, i.aim)))
            c._aim_segment = (self._tap, dest)
            try:
                if dest == (x, y) or not c._send_touch(2, *dest, c._tap_touch_id, i.scope):
                    return False
                self._tap = c._pending_tap = (*dest, i.scope)
                self.button_due = monotonic() + 0.06
            finally:
                c._aim_segment = None
        return True

    def release_button(self, scope):
        if self._tap and self.button_scope == scope:
            if self.backend == "win32":
                if not self._controller.release(self._tap[0]):
                    return False
            else:
                self._controller.release_pending_tap()
            self._tap = None
            self.button_scope = ""
            self.button_due = -1.0
        return True

    def release_motion(self, scope):
        c = self._controller
        if scope != "battle" or c is None:
            return True
        if self.backend == "win32":
            held = set(c._held_keys) & {KEY_MOVE_DOWN, KEY_MOVE_UP, KEY_MOVE_LEFT, KEY_MOVE_RIGHT}
            return all([bool(c.release(k)) for k in sorted(held)])
        if self._contact:
            if self.backend == "scrcpy":
                if not c._send_touch(1, *self._contact, c._move_touch_id):
                    return False
            else:
                c._run_motion_event("UP", *self._contact)
            self._contact = None
            c._touch_active = False
        return True

    def release(self, scope):
        # Always attempt both releases, including when one of the contacts failed.
        ok = True
        for release in (self.release_button, self.release_motion):
            try:
                ok = release(scope) and ok
            except Exception:
                ok = False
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
        self.pause = None
        self.suspensions = self.recoveries = 0
        self.last_fault = ""
        self.last_at = -1.0
        self.missing = 0
        self.rider = RiderTrack((1920 / layout.view[0], 1080 / layout.view[1]))
        self.camera = CameraTrack(self.rider.scale)

    def status(self):
        return {
            "suspended": self.gate.suspended,
            "attention": bool(self.pause and self.pause.attention),
            "revoked": self.gate.revoked,
            "cause": self.pause.reason if self.pause else self.last_fault,
            "confirmations": self.pause.good if self.pause else 0,
            "recoveries": self.recoveries,
            "suspensions": self.suspensions,
        }

    def _hard(self, reason):
        self.last_fault = reason
        self.pause = None
        self.gate.revoke()

    def _suspend(self, reason, d, now):
        if self.gate.revoked:
            return
        if not self.pause:
            self.pause = Suspension(reason, now, d.stage, d.episode, self.hero)
            self.suspensions += 1
        else:
            self.pause.good = 0
            self.pause.reason = reason
        self.gate.suspend()

    @property
    def pending(self):
        return getattr(self.transport, "button_scope", "")

    def _partial_release(self, scope, kind):
        # A joystick lease can expire while a second pointer is still down.
        ok = False
        try:
            with self.gate.authorize(scope, cleanup=True) as allowed:
                callback = getattr(self.transport, kind, self.transport.release)
                ok = allowed and callback(scope)
        except Exception:
            ok = False
        if not ok:
            self._hard("release_failed")
            self._release()
            self.last_release = Receipt(
                f"{self.generation}/cleanup/{self.last}", "release", "unconfirmed", "cleanup"
            )
            return self.last_release
        if kind == "release_motion":
            self.lease = -1.0
        if scope != self.pending and (scope != "battle" or self.lease < 0):
            self.active.discard(scope)
        self.last_release = Receipt(
            f"{self.generation}/cleanup/{self.last}", "release", "released", "cleanup"
        )
        return self.last_release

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
            self._hard("release_failed")
        self.last_release = Receipt(
            f"{self.generation}/cleanup/{self.last}",
            "release",
            "released" if ok else "unconfirmed",
            "cleanup",
        )
        return self.last_release

    def tick(self, now=None):
        now = monotonic() if now is None else now
        if self.pause and now - self.pause.started >= ATTENTION_AFTER:
            self.pause.attention = True
        if self.gate.revoked:
            return self._release()
        released = None
        if self.pending and now >= self.transport.button_due:
            released = self._partial_release(self.pending, "release_button")
        if self.lease >= 0 and now >= self.lease:
            released = self._partial_release("battle", "release_motion")
        return released

    def stop(self):
        self.gate.revoke()
        return self._release()

    @staticmethod
    def _overlap_skill(i, obs, witness):
        if i.action not in {"cast_q", "cast_e"} or i.source != "rule":
            return False
        button = i.action[-1]
        ranges = PROFILES["yao"].attached_ranges[button]
        x, y = witness.anchor
        excluded = uncertain_targets(obs)
        return obs.signals.get(button) == "ready" and any(
            b.team == "enemy"
            and b.point not in excluded
            and b.hp != 0
            and b.confidence >= 0.9
            and in_range((b.x - x, b.y - y), ranges)
            for b in obs.bars
        )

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
        if d.stage != "in_game" or d.blocked not in {"", "unknown_ui", "ui_skipped", "no_identity",
                                                    "rider_occluded", "confirming_identity"}:
            self.camera.clear()
        else:
            self.camera.observe(obs)
        if d.stage == "in_game" and d.blocked in {
            "no_identity", "rider_occluded", "unknown_ui", "ui_skipped"
        }:
            self.rider.observe(obs)
        elif (
            d.blocked not in ("", "unknown_ui", "ui_skipped")
            or obs.ui.blocked
            or d.stage != "in_game"
        ):
            self.rider.clear()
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
            witness = self.rider.observe(obs)
            if d.world.get("camera"):
                if key != "yao" or key != self.hero or d.episode != self.episode or witness:
                    return "identity_changed"
                if self.pause:
                    return "recovering"
                aim = self.layout.aim_radius > 0 and getattr(self.transport, "backend", "") == "scrcpy"
                camera = camera_actions(obs, self.camera, aim, rider=self.rider)
                if camera is None:
                    return "no_identity"
                if any(i not in camera[1] for i in d.accepted) or any(
                    d.world.get(k) != camera[0][k] for k in ("entities", "protect")
                ):
                    return "invalid_action"
            elif d.world.get("overlap") or witness:
                if key != self.hero or key != "yao" or d.episode != self.episode:
                    return "identity_changed"
                if not witness:
                    return "unverified_overlap"
                if witness.missing != d.world.get("overlap") or not all(
                    self._overlap_skill(i, obs, witness) for i in d.accepted
                ):
                    return "invalid_action" if d.accepted else "no_identity"
            elif found != [key] or self.hero and self.hero != key:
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
            from wzry_ai.game_manager.practice_flow import (
                PRACTICE_ONLY,
                SETTLEMENT,
                TARGETS,
            )

            if d.stage in {"hall", "battle_room"} | SETTLEMENT:
                self.hero = ""
            if d.stage in (PRACTICE_ONLY | SETTLEMENT) and d.world.get("practice") is not True:
                return "practice_unconfirmed"
            valid_targets = {TARGETS.get(d.stage)}
            if d.stage == "hero_select":
                valid_targets = {
                    *HERO_TARGETS,
                    "hero_confirm",
                    "lane_support",
                    "all_lane",
                }
            if any(
                i.target not in valid_targets
                or i.reason != obs.ui.state
                or obs.ui.hits.get(i.target) != i.point
                for i in d.accepted
            ):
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
        if d.stage == "in_game" and any(
            not verified(i, obs, d, self.layout, getattr(self.transport, "backend", None))
            for i in checked
        ):
            return "invalid_action"
        if checked != d.accepted or any(i not in d.proposed for i in d.accepted):
            return "invalid_action"
        return ""

    def _screen(self, obs, d, now):
        reason = self._invalid(obs, d)
        if self.gate.options.mode != "execute" or self.gate.revoked:
            return reason
        if reason in HARD or obs.ui.blocked:
            self._hard(reason or "manual_intervention")
            return reason or "manual_intervention"
        if obs.at < self.last_at:
            self._hard("out_of_order")
            return (
                "expired"
                if any(now >= obs.at + i.ttl_ms / 1000 for i in d.accepted)
                else "out_of_order"
            )
        # A missing portrait can also leave Vision without enough evidence to
        # classify the game UI. All such frames release contacts immediately.
        lost = reason == "no_identity" or (
            d.stage == "in_game"
            and reason in {"unknown_ui", "ui_skipped"}
            and not any(m.team == "self" and m.confidence >= 0.8 for m in obs.minimap)
            and not self.rider.transitioning(obs.at)
        )
        self.missing = self.missing + 1 if lost else 0
        if (
            reason in IDENTITY_FAULTS
            and not self.hero
            and not d.accepted
            and d.stage == "in_game"
            and not self.pause
            and d.world.get("practice") is True
        ):
            # Still waiting for a first identity. There is no previously
            # authorized hero to restore or to transfer to a different player.
            return reason
        if reason in IDENTITY_FAULTS or (self.hero and self.missing >= 2):
            # Only an explicitly blocked, actionless inference can be transient.
            # Never accept a proposal whose identity disagrees with the frame.
            if (
                d.accepted
                or d.stage != "in_game"
                or not self.hero
                or self.episode != d.episode
                or not d.world.get("practice")
            ):
                self._hard(reason)
            else:
                self._suspend(reason, d, now)
            return reason
        if self.pause and (
            self.pause.episode != d.episode
            or self.pause.stage != d.stage
            or (not reason and not self.pause.matches(d))
            or reason == "practice_unconfirmed"
        ):
            self._hard("recovery_context_changed")
            return "recovery_context_changed"
        if any(obs.status.get(k) in {"error", "unavailable"} for k in CRITICAL):
            # Don't bind a recovery to a fictitious episode before the first
            # identity lock. A later first grant still requires normal checks.
            if self.hero or d.episode or d.accepted or self.pause:
                self._suspend("perception_error", d, now)
            return "perception_error"
        if reason:
            if self.pause:
                self.pause.good = 0
            return reason
        if any(now >= obs.at + i.ttl_ms / 1000 for i in d.accepted):
            self._suspend("expired", d, now)
            return "expired"
        if self.pause:
            if d.world.get("overlap"):
                self.pause.good = 0
                return "recovering"
            if not self.pause.confirm(obs, d, now):
                return "recovering"
            self.pause = None
            self.gate.resume_verified()
            self.recoveries += 1
            self.last_fault = ""
        return ""

    def apply(self, obs, d):
        self.tick()
        now = monotonic()
        invalid = self._screen(obs, d, now)
        self.last = max(self.last, obs.frame)
        self.last_at = max(self.last_at, obs.at)
        if invalid or self.episode != d.episode:
            self._release()
        elif self.lease >= 0 and not any(i.action == "move" for i in d.accepted):
            self._partial_release("battle", "release_motion")
        self.episode = d.episode
        receipts = [None] * len(d.accepted)
        # Earliest deadline first. Never delay a more urgent protective action.
        order = sorted(
            enumerate(d.accepted),
            key=lambda row: (row[1].priority < 90, row[1].ttl_ms, row[1].action != "move", row[0]),
        )
        for idx, i in order:
            now = monotonic()
            until = obs.at + i.ttl_ms / 1000
            reason = invalid
            result = "rejected"
            if not reason:
                if self.gate.revoked:
                    reason = "revoked"
                elif self.gate.suspended:
                    reason = "recovering"
                elif now >= until:
                    reason = "expired"
                    self._suspend(reason, d, now)
                elif i.action != "move" and self.pending:
                    reason = "button_busy"
                elif not self.gate.allows(i.scope):
                    reason = "scope_denied"
            if not reason:
                try:
                    with self.gate.authorize(i.scope, until=until) as allowed:
                        if not allowed:
                            reason = "revoked" if self.gate.revoked else "expired"
                            self._suspend(reason, d, now)
                        else:
                            self.active.add(i.scope)
                            if not self.transport.send(i):
                                raise OSError("设备未接受请求")
                            result, reason = "sent", "ok"
                            if i.action == "attach_teammate":
                                self.rider.sent(obs, d, i.target)
                            if i.action == "move":
                                self.lease = until
                            elif i.scope != self.pending and (
                                i.scope != "battle" or self.lease < 0
                            ):
                                self.active.discard(i.scope)
                except Exception as exc:
                    result, reason = "failed", type(exc).__name__
                    # An uncertain transport write must not be retried.
                    self._hard("transport_failed")
            receipts[idx] = Receipt(
                d.request_id(idx),
                i.action,
                result,
                reason,
                i.target,
                latency_ms=round(1000 * (now - obs.at), 3),
                duration_ms=round(1000 * (monotonic() - now), 3),
            )
        if self.gate.revoked or self.gate.suspended:
            self._release()
        else:
            self.tick()
        return tuple(receipts)
