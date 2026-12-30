"""An episode owns all mutable battle state, including navigation and cooldowns."""

from __future__ import annotations

from dataclasses import asdict, replace
from math import hypot
from types import SimpleNamespace

from wzry_ai.config.base import FIGHT_ENEMY_DISTANCE, RETREAT_HP_THRESHOLD, SAFE_DISTANCE_FOR_RECALL
from wzry_ai.control.aim import safe_host
from wzry_ai.detection.fusion import Tracker, EventTimeline
from wzry_ai.movement.field import Field
from wzry_ai.movement.navigation import Targets, Navigator, Steering, delta, distance
from wzry_ai.runtime.contracts import Intent
from wzry_ai.skills.support_policy_v2 import Facts
from .memory import HealthHistory, ThreatMemory, attachment_anchor
from .battle_fsm import BattleFSM, BattleState
from .hero_registry import create_episode_policy
from .threat_analyzer import ThreatAnalyzer, ThreatLevel
from .world_state import EntityState, WorldState


class Episode:
    def __init__(self, key, nav, scale, levels, react_to_events, *, aim=False, concurrent=True):
        self.aim = aim
        self.concurrent = concurrent
        self.maintenance_since = None
        self.last_window = -100.0
        self.shield_since = None
        self.shield_host = None
        self.shield_at = -100.0
        self.policy = create_episode_policy(key)
        self.scale = scale
        self.levels = levels
        self.react_to_events = react_to_events
        self.field = Field(nav, scale)
        self.tracker = Tracker(scale=scale)
        self.events = EventTimeline()
        self.selector = Targets(self.policy.config, scale)
        self.navigator = Navigator(nav, scale, self.policy.config)
        self.now = 0.0
        self.fsm = BattleFSM(clock=lambda: self.now)
        self.threat = ThreatAnalyzer(clock=lambda: self.now)
        self.health = HealthHistory()
        self.threat_memory = ThreatMemory(self.scale)
        self.recent_danger = False
        self.recall_until = -1.0
        self.last_receipt = -1.0

    def interrupt(self):
        """Interrupted observations cannot contribute consecutive positive evidence."""
        self.health.low_count = 0
        self.health.prior = None
        self.shield_since = None
        self.field.spawn.clear()
        self.field.gone.clear()

    def sent(self, intent, at):
        if intent.action == "move":
            self.navigator.sent(at)
        elif intent.action == "recall":
            self.recall_until = at + 8.0
        self.policy.sent(intent.action, at)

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
        tower = self.field.exposed
        if tower or self.recent_danger:
            level = max(level, ThreatLevel.MEDIUM)
        world.elapsed = self.field.elapsed
        world.home = self.field.home
        world.towers = tuple(self.field.towers.values())
        world.minions = tuple(self.field.mobs)
        world.objectives = tuple(self.field.objectives)
        world.recent_enemies = tuple(self.threat_memory.missing)
        world.tower_danger = tower
        local = [a for a in world.teammates if a.distance_to_self < FIGHT_ENEMY_DISTANCE]
        count = sum(e.distance_to_self < FIGHT_ENEMY_DISTANCE for e in world.enemies)
        # Do not count a single ally twice as a portrait and anonymous bar.
        nearby = max(
            sum(
                a.screen is not None and distance(me, a, self.scale) < FIGHT_ENEMY_DISTANCE
                for a in allies
            ),
            sum(
                a.map is not None and distance(me, a, self.scale) < FIGHT_ENEMY_DISTANCE
                for a in allies
            ),
        )
        vulnerable = any(a.health is not None and a.health < 35 for a in local) or (
            me.hp is not None and me.hp < 55
        )
        world.outnumbered = count >= (1 + nearby) + (1 if vulnerable else 2)
        hurt = self.health.hurt
        if (
            danger
            or self.recent_danger
            or tower
            or hurt
            or hud.get("recall") in {"cancelled", "finished"}
        ):
            self.recall_until = -1.0
        elif hud.get("recall") == "casting":
            self.recall_until = max(self.recall_until, self.now + 0.6)
        is_recalling = self.now < self.recall_until
        self.fsm.update(world, level, SimpleNamespace(is_recalling=is_recalling))
        if (
            tower
            or world.outnumbered
            or ((hurt or self.recent_danger) and me.hp is not None and me.hp < RETREAT_HP_THRESHOLD)
        ):
            self.fsm.state = BattleState.RETREAT
        can_recall = not (
            is_recalling
            or danger
            or self.recent_danger
            or tower
            or hurt
            or enemies
            and not world.enemies
        )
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

        attached = hud.get("form") == "attached" and self.policy.config["has_attach_skill"]
        raw_hp = me.hp
        me, entities, anchor, host_id = attachment_anchor(me, entities, self.scale, attached)
        entities, rates = self.health.update(entities, self.now)
        me = next(e for e in entities if e.id == me.id)
        self.recent_danger = self.threat_memory.update(
            me, [e for e in entities if e.team == "enemy"], obs.at
        )
        result.update(
            entities=[asdict(e) for e in entities],
            anchor=anchor,
            host_id=host_id,
            hp_raw=raw_hp,
            hp_filtered=me.hp,
            hurt=self.health.hurt,
            low_frames=self.health.low_count,
            recent_danger=self.recent_danger,
            missing_enemies=self.threat_memory.missing,
        )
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
        self.field.update(obs, me, self.react_to_events and self.events.threat)
        result.update(self.field.snapshot())
        follow, protect, choice = self.selector.choose(
            me, allies, obs.at, rates, field=self.field, enemies=enemies
        )
        result.update(choice)
        # Do not add unmatched near portraits to the same threat count as anonymous bars.
        threats = [
            e
            for e in enemies
            if e.screen or not local_enemies or distance(me, e, self.scale) > SAFE_DISTANCE_FOR_RECALL
        ]
        level, can_recall, world = self._combat(me, allies, threats, rates, hud)
        battle = self.fsm.state.value
        protect_window = (
            self.policy.config["has_attach_skill"]
            and hud.get("form", "unknown") == "unknown"
            and obs.at < getattr(self.policy, "attached_until", -1.0)
        )
        points = []
        for e in threats:
            if e.map:
                points.append(e.map)
            elif me.screen and e.screen:
                dx, dy = delta(me, e, self.scale)
                points.append((me.map[0] + dx / self.scale[0], me.map[1] + dy / self.scale[1]))
        if attached or protect_window or battle == "recall":
            steering = Steering(
                "attached" if attached else "attach_guard" if protect_window else "recall"
            )
        elif battle == "retreat":
            remembered = [e["map"] for e in self.threat_memory.missing if e["danger"]]
            steering = self.field.retreat(me, points + remembered, allies)
        elif battle == "fight":
            steering = self.field.position(me, protect or follow, points, self.policy.config)
        elif follow is None and choice["selection"] != "missing_hold":
            steering = self.field.regroup(me)
        else:
            steering = self.field.guard(me, self.navigator.follow(me, follow, obs.at))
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
        result["recall_clear"] = bool(safe)
        if (
            safe
            and (
                (low and self.health.low_count >= 2) or steering.reason == "stuck_stop" and not low
            )
            and self.policy.ready("recall", obs.at, hud, "recall", 12.0)
        ):
            proposals.append(Intent("recall", "safe_recall", 110, ttl_ms=200))
            steering = Steering("recall_requested")
        elif steering.intent:
            proposals.append(steering.intent)

        # A normal attached icon does not imply shield remaining. Require
        # sustained, separate, calibrated evidence and a known, healthy host.
        host = next((a for a in allies if a.id == host_id), None)
        clear = (
            attached
            and safe_host(obs, host, self.scale)
            and not self.recent_danger
            and not any(distance(me, e, self.scale) < 1100 for e in enemies)
            and not self.field.exposed
            and battle not in {"fight", "retreat", "recall"}
        )
        if not clear or host_id != self.shield_host or obs.at - self.shield_at > 0.45:
            self.shield_since = None
        self.shield_at = obs.at
        if clear and self.shield_since is None:
            self.shield_since = obs.at
        self.shield_host = host_id
        result["can_detach"] = bool(clear and obs.at - self.shield_since >= 2.0)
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
            tuple(entities),
            self.scale,
            self.aim,
            result["can_detach"],
            host_id or "",
        )
        state = self.policy.normalize(facts)
        if battle != "recall":
            if me.screen:
                proposals.extend(self.policy.skills(facts, state))
            if battle != "retreat" and not low and hud.get("form") != "deer":
                pending = self.policy.maintain(obs.at, hud, self.levels)
                if (
                    not self.concurrent
                    and pending
                    and steering.intent
                    and battle != "fight"
                    and not self.recent_danger
                    and not self.field.exposed
                    and not local_enemies
                ):
                    if self.maintenance_since is None:
                        self.maintenance_since = obs.at
                    if (
                        obs.at - self.maintenance_since >= 0.45
                        and obs.at - self.last_window >= 0.75
                    ):
                        pending[0] = replace(pending[0], priority=45)
                        self.last_window = obs.at
                        self.maintenance_since = None
                else:
                    self.maintenance_since = None
                proposals.extend(pending)
            else:
                self.maintenance_since = None
        result.update(
            battle=battle,
            outnumbered=world.outnumbered,
            threat=level.value,
            focus=getattr(self.threat.detect_focus_fire(world), "entity_id", None),
            navigation=steering.reason,
            path=steering.path,
            replans=self.navigator.replans,
            no_route=self.navigator.no_route,
        )
        return result, state, proposals, ""
