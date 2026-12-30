"""One synchronous decision boundary shared by live, video and structured replay."""

from __future__ import annotations

import json
from dataclasses import asdict, replace
from hashlib import sha256

from wzry_ai.config.base import HERO_SELECT_PRIORITY, MINIMAP_SCALE_X, MINIMAP_SCALE_Y
from wzry_ai.control.arbiter import Feedback, arbitrate
from wzry_ai.detection.attachment import RiderTrack
from wzry_ai.game_manager.practice_flow import PracticeFlow
from wzry_ai.movement.camera import CameraTrack, camera_actions
from wzry_ai.runtime.contracts import Decision, Observation

from .episode import Episode
from .hero_registry import HERO_REGISTRY

_AUTO = object()
SUPPORTED = {v["key"] for v in HERO_REGISTRY.values()}


class Engine:
    def __init__(
        self,
        *,
        nav=_AUTO,
        heroes=None,
        practice=False,
        rally=None,
        policy=None,
        follow_ranker=None,
        react_to_events=False,
        scale=(MINIMAP_SCALE_X, MINIMAP_SCALE_Y),
        concurrent=True,
        aim=False,
        levels=("level_ult", "level_1", "level_2"),
    ):
        self.map_error = ""
        if nav is _AUTO:
            from wzry_ai.resources.maps import NavigationMap

            try:
                nav = NavigationMap.load()
            except (OSError, ValueError, KeyError) as exc:
                self.map_error = type(exc).__name__
                nav = None
        self.nav = nav
        self.heroes = tuple(heroes or HERO_SELECT_PRIORITY)
        if len(set(self.heroes)) != len(self.heroes) or not set(self.heroes) <= SUPPORTED:
            raise ValueError("选人顺序含重复或未支持的英雄")
        if not all(type(v) is bool for v in (practice, concurrent, react_to_events, aim)):
            raise ValueError("决策开关必须是布尔值")
        self.initial_practice = practice
        self.rally = None
        if rally is not None:
            if not practice or not nav or len(rally) != 2 or not all(type(v) is int for v in rally):
                raise ValueError("集合点需要练习地图和两个整数坐标")
            cell = nav.cell(rally)
            if not cell or not nav.layers.is_walkable(*cell):
                raise ValueError("集合点不在可行走区域")
            self.rally = tuple(rally)
        self.scale = tuple(scale)
        if len(self.scale) != 2 or not all(0 < c <= 1920 for c in self.scale):
            raise ValueError("视野缩放比例不正确")
        self.policy = policy
        self.follow_ranker = follow_ranker
        self.concurrent = concurrent
        self.aim = aim and concurrent
        self.react_to_events = react_to_events
        self.levels = tuple(levels)
        if not set(self.levels) <= {"level_1", "level_2", "level_ult"}:
            raise ValueError("升级优先级中存在未知动作")
        self.episode = 0
        self.awaiting_game = True
        self.last = None
        self.last_decision = None
        self._reset(practice)
        config = {
            "heroes": list(self.heroes),
            "practice": practice,
            "concurrent": concurrent,
            "scale": list(scale),
            "levels": list(levels),
            "react_to_events": react_to_events,
        }
        if self.aim:
            config["aim"] = True
        if self.rally:
            config["rally"] = list(self.rally)
        self.resources = {
            "engine": "practice-v6",
            "config": config,
            "config_hash": sha256(json.dumps(config, sort_keys=True).encode()).hexdigest(),
            "map": nav.version if nav else None,
            "policy": getattr(policy, "fingerprint", None),
        }
        self.resources["follow_ranker"] = getattr(follow_ranker, "fingerprint", None)

    def _clear(self):
        self.camera = CameraTrack(self.scale)
        # Keep only defensive state across reacquisition in the same match.
        # A new generation, layout or end screen invalidates even this state.
        if self.locked_hero and self.context:
            ctx = self.context
            self._safety = (
                self.locked_hero,
                ctx.field,
                ctx.threat_memory,
                ctx.recall_until,
                ctx.detach_sent,
            )
        self._reserved = None
        self._prior = None
        self.context = None
        self.identity = ""
        self.identity_count = 0
        self.identity_at = -100.0
        self.feedback_log = Feedback()

    def _reset(self, practice=False):
        self.rider = RiderTrack(self.scale)
        self.opening = False
        self.flow = PracticeFlow(self.heroes, practice=practice)
        self.layout = None
        self.locked_hero = ""
        self._safety = None
        self._clear()

    def _confirm(self, obs, ui):
        if ui.stage == "game_loading_vs" and not ui.blocked:
            self.opening = True
        if ui.ended:
            self.opening = False
            # Reconfirmation after a temporary occlusion or a transport change
            # must not split the same match across training partitions.
            if ui.stage in {
                "hall",
                "battle_room",
                "game_end",
                "mvp_display",
                "post_match_stats",
                "return_to_room",
            }:
                self.awaiting_game = True
            self.locked_hero = ""
            self._safety = None
            self._clear()
        if ui.blocked:
            return ui.blocked
        if ui.stage != "in_game":
            return ""
        found = (
            [
                m
                for m in obs.minimap
                if m.team == "self" and m.confidence >= 0.8 and 0 <= m.x < 360 and 0 <= m.y < 380
            ]
            if obs.fresh("minimap")
            else []
        )
        if not found and self.context and self.locked_hero == "yao":
            if self.overlap:
                return ""
            if self.rider.bridging(obs):
                return "rider_occluded"
            if (
                self.rider.request and 0 < obs.at - self.rider.request[2] < .8
                and obs.signals.get("camera") == "centered"
            ):
                return "rider_occluded"
        if len(found) != 1:
            hidden_attached = (
                not found
                and self.context
                and self.context.policy.config["has_attach_skill"]
                and obs.fresh("icons")
                and obs.signals.get("form") == "attached"
                and obs.at - self.identity_at < 2.5
            )
            if obs.at - self.identity_at > 0.65 and not hidden_attached:
                self._clear()
            return "no_identity" if len(found) < 2 else "ambiguous_self"
        key = found[0].key
        # Never migrate a live practice episode to another supported hero,
        # even if a misclassification persists. Rebuild only on the locked identity.
        if self.locked_hero and key != self.locked_hero and (self.context or self.flow.practice):
            if self.context:
                reserved = (self.context, self.identity_at, self.feedback_log)
                self._clear()
                self._reserved = reserved
            if not self.flow.practice:
                self.identity, self.identity_count, self.identity_at = key, 1, obs.at
            if key not in SUPPORTED:
                return "unsupported_hero"
            return "selection_mismatch" if self.flow.selected else "identity_changed"
        if self._reserved and key == self.locked_hero:
            ctx, at, pending = self._reserved
            self._clear()
            if obs.at - at <= 0.65:
                self.identity, self.identity_at, self.identity_count = key, at, 1
                self.context, self.feedback_log = ctx, pending
        if key not in SUPPORTED:
            self._clear()
            return "unsupported_hero"
        if self.flow.selected and self.flow.selected != key:
            self._clear()
            return "selection_mismatch"
        if key != self.identity:
            self._clear()
            self.identity = key
            if self.locked_hero and self.locked_hero != key:
                # Continue analysing the new identity only in observation mode.
                self.flow.practice = False
                self.identity_count = 1
                self.identity_at = obs.at
                return "identity_changed"
        if obs.at - self.identity_at > 1.5:
            self.identity_count = 0
        self.identity_at = obs.at
        self.identity_count += 1
        if self.identity_count < 2:
            self._prior = obs
            return "confirming_identity"
        if not self.context:
            try:
                self.context = Episode(
                    key,
                    self.nav,
                    self.scale,
                    self.levels,
                    self.react_to_events,
                    aim=self.aim,
                    concurrent=self.concurrent,
                )
                self.context.field.opening = self.opening
                self.context.rally = self.rally
                if self._safety and self._safety[0] == key and not self.awaiting_game:
                    (
                        _,
                        self.context.field,
                        self.context.threat_memory,
                        self.context.recall_until,
                        self.context.detach_sent,
                    ) = self._safety
                    self.context.interrupt()
                self._safety = None
                self.opening = False
                self.context.health.prime(self._prior)
                self._prior = None
            except (ImportError, ValueError, AttributeError, KeyError):
                self._clear()
                return "strategy_unavailable"
            if self.locked_hero and self.locked_hero != key:
                self.flow.practice = False
            self._reserved = None
            self.locked_hero = key
            if self.awaiting_game:
                self.episode += 1
                self.awaiting_game = False
        return ""

    def _rank(self, ctx, state, proposals, learned):
        from wzry_ai.learning.metrics import ranking_locked, OFFENSIVE

        original = tuple(proposals)
        info, ranked = self.policy.consider(ctx.policy.key, state, original, learned)
        selected, _ = arbitrate(
            original,
            allowed=ctx.policy.allowed,
            stage="in_game",
            concurrent=self.concurrent,
            learned=learned,
        )
        baseline = next(
            (i.action for i in selected if i.action in learned),
            "stay_attached" if getattr(state, "yao_state", None) == "attached" else "no_op",
        )
        info = {**info, "rule": baseline}
        if ranked is not None and baseline not in OFFENSIVE:
            return {**info, "rejected": "protected"}, original
        if ranked is None:
            return info, original
        # Independently verify that only one existing offensive proposal moved up.
        changed = tuple(ranked)
        if (
            ctx.policy.key != "yao"
            or not getattr(self.policy, "eligible", False)
            or info.get("rejected")
            or not changed
            or len(original) != len(changed)
            or not self.policy.threshold <= info["confidence"] <= 1
            or ranking_locked(original)
        ):
            raise ValueError("候选策略不能接管此局面")
        first = changed[0]
        names = OFFENSIVE & learned & self.policy.active
        if first.action not in names or info["action"] != first.action or first.source != "policy":
            raise ValueError("候选越权")
        previous = next(p for p in original if p.action == first.action)
        priority = max(p.priority for p in original if p.action in OFFENSIVE) + 1
        if first != replace(previous, priority=priority, source="policy") or changed[1:] != tuple(
            p for p in original if p is not previous
        ):
            raise ValueError("候选修改了动作内容")
        return info, changed

    def step(self, obs: Observation) -> Decision:
        def idle(reason):
            return Decision(obs.frame, obs.generation, self.episode, "", obs.ui.state, blocked=reason)

        if self.last:
            g, n, t = self.last
            if obs.generation < g or (obs.generation == g and (obs.frame <= n or obs.at < t)):
                return idle("out_of_order")
            if obs.generation != g:
                self._reset()
        self.last = obs.generation, obs.frame, obs.at
        self.last_decision = None
        if self.layout is not None and self.layout != obs.layout:
            self._clear()
            self._safety = None
            self.rider.clear()
            return idle("layout_changed")
        self.layout = obs.layout
        if (obs.cues or obs.arena_map) and (not self.nav or obs.arena_map != self.nav.version):
            return idle("arena_mismatch")
        ui = self.flow.step(obs)
        pending = self.feedback_log
        self.overlap = self.rider.observe(obs)
        self.camera.observe(obs)
        camera = None
        if (
            not ui.blocked and ui.stage == "in_game" and self.context
            and self.locked_hero == "yao" and self.flow.practice
            and obs.at >= self.context.recall_until
            and not self.overlap
            and obs.at - self.context.policy.sent_at.get("attach_teammate", -100) > 1
        ):
            camera = camera_actions(obs, self.camera, self.aim, rider=self.rider)
        if ui.ended or ui.blocked not in ("", "unknown_ui", "ui_skipped"):
            self.rider.clear()
            self.overlap = None
        # Keep bad measurements out of episode history. Protected interfaces
        # and settlement still have priority over a simultaneous detector fault.
        if (
            not ui.ended
            and ui.stage == "in_game"
            and not ui.blocked
            and any(
                obs.status.get(k) in {"error", "unavailable"}
                for k in ("ui", "minimap", "health", "arena")
            )
        ):
            problem = "perception_error"
        elif camera is not None:
            problem = ""
        else:
            problem = self._confirm(obs, ui)
        info = {"practice": self.flow.practice, "map_error": self.map_error}
        proposals = []
        state = None
        hero = ""
        allowed = {"tap"}
        learned = ()
        candidate = {}
        if not problem and camera is not None:
            ctx = self.context
            ctx.interrupt()
            hero = ctx.policy.display
            local, reactions = camera
            info.update(local)
            allowed = ctx.policy.allowed
            ctx.policy.adjust(obs.at, obs.signals)
            for reaction in reactions:
                if reaction.action == "move" and any(i.action == "move" for i in proposals):
                    continue
                if not self.camera.permits(reaction, ctx.field):
                    continue
                name = reaction.action
                interval = 1.5 if name == "attach_teammate" else .75
                if name == "basic_attack":
                    interval = ctx.policy.config["basic_attack"]["interval"]
                if name == "move" or obs.at - ctx.policy.sent_at.get(name, -100) >= interval:
                    proposals.append(reaction)
        elif not problem and ui.stage == "in_game" and self.context:
            ctx = self.context
            hero = ctx.policy.display
            battle, state, proposals, problem = ctx.step(obs, overlap=self.overlap)
            info.update(battle)
            if self.follow_ranker and state:
                # The shadow only receives copies of scalar facts, never proposals or the writer.
                try:
                    from copy import deepcopy

                    info["follow_shadow"] = self.follow_ranker.compare(
                        deepcopy(battle), obs.at, (self.episode, obs.generation, ctx.policy.key)
                    )
                except (
                    ArithmeticError,
                    ValueError,
                    KeyError,
                    TypeError,
                    RuntimeError,
                    AttributeError,
                ):
                    info["follow_shadow"] = {"abstain": "unavailable", "shadow_only": True}
            allowed = ctx.policy.allowed
            learned = ctx.policy.learned_actions
        elif ui.intent and not problem:
            proposals = [ui.intent]
        if hero and not problem:
            proposals = ctx.policy.sequence(proposals, obs, info, concurrent=self.concurrent)
            if self.policy and state and learned and not self.overlap:
                # An evaluator can only re-rank already legal proposals. A failed evaluator
                # must leave the original rules intact.
                try:
                    candidate, proposals = self._rank(ctx, state, proposals, learned)
                except Exception as exc:
                    candidate = {"rejected": "policy_error", "detail": type(exc).__name__}
        if problem and problem != "confirming_identity":
            self._prior = None
            paused = self.context or (self._reserved[0] if self._reserved else None)
            if paused:
                paused.interrupt()
        info["feedback"] = pending.check(
            obs,
            linked_id=info.get("linked_id"),
            host_id=info.get("feedback_host") or info.get("host_id"),
            allow_hud=bool(hero and not problem and pending is self.feedback_log),
        )
        accepted, rejected = arbitrate(
            proposals, allowed=allowed, stage=ui.stage, concurrent=self.concurrent, learned=learned
        )
        d = Decision(
            obs.frame,
            obs.generation,
            self.episode,
            hero,
            ui.stage,
            info,
            tuple(proposals),
            accepted if not problem else (),
            rejected,
            problem,
            asdict(state) if state else {},
            candidate,
        )
        self.last_decision = d
        return d

    def feedback(self, obs, receipts, *, recorded=None, recorded_episode=None):
        """Record only commands actually sent against this observation."""
        d = self.last_decision
        if not d or self.last != (obs.generation, obs.frame, obs.at):
            return
        actions = recorded if recorded is not None else d.accepted
        episode = d.episode if recorded_episode is None else recorded_episode
        by_id = {f"{obs.generation}/{episode}/{obs.frame}/{i}": a for i, a in enumerate(actions)}
        for receipt in receipts:
            intent = by_id.get(receipt.request_id)
            if (
                receipt.outcome != "sent"
                or not intent
                or receipt.action != intent.action
                or receipt.target != intent.target
            ):
                continue
            self.feedback_log.note(obs, receipt, intent)
            if (
                self.context
                and d.hero
                and not d.blocked
                and intent.scope != "ui"
                and intent.action in self.context.policy.allowed
            ):
                self.context.sent(intent, obs.at)
                if intent.action == "attach_teammate":
                    self.rider.sent(obs, d, intent.target)
