"""An episode owns all mutable battle state, including navigation and cooldowns."""

from __future__ import annotations

from dataclasses import asdict
from math import hypot
from types import SimpleNamespace

from wzry_ai.config.base import FIGHT_ENEMY_DISTANCE, RETREAT_HP_THRESHOLD, SAFE_DISTANCE_FOR_RECALL
from wzry_ai.detection.fusion import Tracker, EventTimeline
from wzry_ai.movement.navigation import Targets, Navigator, Steering, delta, distance
from wzry_ai.runtime.contracts import Intent
from wzry_ai.skills.support_policy_v2 import Facts
from .battle_fsm import BattleFSM, BattleState
from .hero_registry import create_episode_policy
from .threat_analyzer import ThreatAnalyzer, ThreatLevel
from .world_state import EntityState, WorldState


class Episode:
    def __init__(self, key, nav, scale, levels, react_to_events):
        self.policy = create_episode_policy(key)
        self.scale = scale
        self.levels = levels
        self.react_to_events = react_to_events
        self.tracker = Tracker(scale=scale)
        self.events = EventTimeline()
        self.selector = Targets(self.policy.config, scale)
        self.navigator = Navigator(nav, scale, self.policy.config)
        self.now = 0.0
        self.fsm = BattleFSM(clock=lambda: self.now)
        self.threat = ThreatAnalyzer(clock=lambda: self.now)
        self.last_health = {}
        self.recall_until = -1.0
        self.last_receipt = -1.0

    def sent(self, intent, at):
        if intent.action == "move":
            self.navigator.sent(at)
        elif intent.action == "recall":
            self.recall_until = at + 8.0
        self.policy.sent(intent.action, at)

    def _rates(self, entities):
        rates = {}
        for e in entities:
            if e.hp is None:
                continue
            at, hp = self.last_health.get(e.id, (self.now, e.hp))
            dt = self.now - at
            if 0.02 <= dt <= 0.65:
                rates[e.id] = (e.hp - hp) / dt
        self.last_health = {e.id: (self.now, e.hp) for e in entities if e.hp is not None}
        return rates

    def _combat(self, me, allies, enemies, rates, hud):
        def state(e):
            v = delta(me, e, self.scale)
            return EntityState(
                e.id, tuple(round(c) for c in v), e.hp, rates.get(e.id, 0.0), distance_to_self=hypot(*v)
            )

        world = WorldState(
            self.now,
            me.screen,
            me.hp,
            rates.get(me.id, 0.0),
            hud.get("form") == "attached",
            [state(a) for a in allies if delta(me, a, self.scale) is not None],
            [state(e) for e in enemies if delta(me, e, self.scale) is not None],
        )
        world.teammate_count = len(world.teammates)
        world.enemy_count = len(world.enemies)
        near = any(e.distance_to_self < FIGHT_ENEMY_DISTANCE for e in world.enemies)
        danger = any(e.distance_to_self < SAFE_DISTANCE_FOR_RECALL for e in world.enemies)
        level = self.threat.evaluate(world)
        if near:
            level = max(level, ThreatLevel.MEDIUM)
        tower = self.react_to_events and self.events.threat
        hurt = world.self_health_delta < -5.0
        if danger or tower or hurt or hud.get("recall") in {"cancelled", "finished"}:
            self.recall_until = -1.0
        elif hud.get("recall") == "casting":
            self.recall_until = self.now + 0.6
        is_recalling = self.now < self.recall_until
        self.fsm.update(world, level, SimpleNamespace(is_recalling=is_recalling))
        if tower or (hurt and me.hp is not None and me.hp < RETREAT_HP_THRESHOLD):
            self.fsm.state = BattleState.RETREAT
        can_recall = not (is_recalling or danger or tower or hurt or enemies and not world.enemies)
        return level, can_recall, world

    def step(self, obs):
        self.now = obs.at
        hud = self.policy.adjust(obs.at, dict(obs.signals) if obs.fresh("icons") else {})
        entities = self.tracker.update(obs)
        me = next((e for e in entities if e.team == "self" and e.map), None)
        events = self.events.update(obs)
        result = {
            "hero_key": self.policy.key,
            "entities": [asdict(e) for e in entities],
            "association": dict(self.tracker.metrics),
            "events": events,
            "active_events": self.events.active,
            "ended_events": self.events.ended,
            "form": hud.get("form", "unknown"),
            "link": hud.get("link", "unknown"),
        }
        if not me or me.hp == 0:
            return result, None, [], "dead" if me else "no_location"

        rates = self._rates(entities)
        allies = [e for e in entities if e.team == "ally" and e.hp != 0]
        enemies = [e for e in entities if e.team == "enemy" and e.hp != 0]
        # Anonymous bars are kept for local area effects, never counted a second time as portraits.
        local_allies = [a for a in allies if a.screen and me.screen]
        local_enemies = [e for e in enemies if e.screen and me.screen]
        if "link_point" in hud:
            match = [
                a
                for a in local_allies
                if a.source == "both"
                and hud["link_point"] == f"{round(a.screen[0])},{round(a.screen[1])}"
            ]
            if len(match) == 1:
                hud["linked_id"] = match[0].id
        result["linked_id"] = hud.get("linked_id")
        follow, protect, choice = self.selector.choose(me, allies, obs.at, rates)
        result.update(choice)
        # Do not add unmatched near portraits to the same threat count as anonymous bars.
        threats = [
            e
            for e in enemies
            if e.screen or not local_enemies or distance(me, e, self.scale) > SAFE_DISTANCE_FOR_RECALL
        ]
        level, can_recall, world = self._combat(me, allies, threats, rates, hud)
        battle = self.fsm.state.value
        attached = hud.get("form") == "attached" and self.policy.config["has_attach_skill"]
        protect_window = (
            self.policy.config["has_attach_skill"]
            and hud.get("form", "unknown") == "unknown"
            and obs.at < getattr(self.policy, "attached_until", -1.0)
        )
        if attached or protect_window or battle == "recall":
            steering = Steering(
                "attached" if attached else "attach_guard" if protect_window else "recall"
            )
        elif battle == "retreat":
            steering = self.navigator.retreat(me, threats)
        else:
            steering = self.navigator.follow(me, follow, obs.at)
        proposals = []
        low = me.hp is not None and me.hp < RETREAT_HP_THRESHOLD
        safe = (
            can_recall
            and me.screen
            and me.hp is not None
            and obs.fresh("health")
            and obs.fresh("minimap")
            and not attached
            and not protect_window
            and hud.get("form") != "deer"
        )
        if (
            safe
            and (low or steering.reason == "stuck_stop")
            and self.policy.ready("recall", obs.at, hud, "recall", 12.0)
        ):
            proposals.append(Intent("recall", "safe_recall", 110, ttl_ms=200))
            steering = Steering("recall_requested")
        elif steering.intent:
            proposals.append(steering.intent)

        facts = Facts(
            obs.at,
            me,
            local_allies,
            local_enemies,
            protect,
            hud,
            battle,
            self.fsm.get_skill_policy(),
            bool(steering.intent),
            bool(me.screen),
        )
        state = self.policy.normalize(facts)
        if battle != "recall":
            if me.screen:
                proposals.extend(self.policy.skills(facts, state))
            if battle != "retreat" and not low and hud.get("form") != "deer":
                proposals.extend(self.policy.maintain(obs.at, hud, self.levels))
        result.update(
            battle=battle,
            threat=level.value,
            focus=getattr(self.threat.detect_focus_fire(world), "entity_id", None),
            navigation=steering.reason,
            path=steering.path,
            replans=self.navigator.replans,
            no_route=self.navigator.no_route,
        )
        return result, state, proposals, ""
