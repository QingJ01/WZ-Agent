"""An episode owns all mutable battle state, including navigation and cooldowns."""

from __future__ import annotations

from dataclasses import asdict, replace
from math import dist, hypot
from types import SimpleNamespace

from wzry_ai.config.base import (
    FIGHT_ENEMY_DISTANCE,
    RETREAT_HP_THRESHOLD,
    SAFE_DISTANCE_FOR_RECALL,
)
from wzry_ai.control.aim import safe_host, spell_targets
from wzry_ai.detection.fusion import Entity, EventTimeline, Tracker, project_from_host
from wzry_ai.movement.field import Field
from wzry_ai.movement.navigation import Navigator, Steering, Targets, delta, distance
from wzry_ai.runtime.contracts import Intent
from wzry_ai.skills.support_policy_v2 import Facts

from .battle_fsm import BattleFSM, BattleState
from .hero_registry import create_episode_policy
from .memory import HealthHistory, ThreatMemory, attachment_anchor
from .threat_analyzer import ThreatAnalyzer, ThreatLevel
from .world_state import EntityState, WorldState


class Episode:
    def __init__(self, key, nav, scale, levels, react_to_events, *, aim=False, concurrent=True):
        self.aim = aim
        self.concurrent = concurrent
        self.maintenance_since = None
        self.last_window = -100.0
        self.detach_sent = False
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
        self.rally = None
        self.now = 0.0
        self.fsm = BattleFSM(clock=lambda: self.now)
        self.threat = ThreatAnalyzer(clock=lambda: self.now)
        self.health = HealthHistory()
        self.threat_memory = ThreatMemory(self.scale)
        self.recent_danger = False
        self.recall_until = -1.0
        self.cast_health = None
        self.cast_drops = 0
        self.lane_until = -1.0
        self.last_cover = None
        self.disengage_until = -1.0
        self.last_receipt = -1.0
        self.pending_offer = self.purchased_offer = None
        self.requested_host = None

    def interrupt(self):
        """Interrupted observations cannot contribute consecutive positive evidence."""
        self.health.low_count = 0
        self.health.prior = None
        self.cast_drops = 0
        self.shield_since = None
        self.field.interrupt()
        self.navigator.reset_steps()
        self.navigator.leg = None
        self.navigator.heading = None
        self.threat_memory.candidates.clear()

    def sent(self, intent, at):
        if intent.action == "move":
            self.navigator.sent(at, intent.point)
        elif intent.action == "detach":
            self.detach_sent = True
        elif intent.action == "recall":
            self.recall_until = at + 8.0
            self.cast_health = None
            self.cast_drops = 0
        elif intent.action == "buy_item":
            self.purchased_offer = self.pending_offer
        elif intent.action == "attach_teammate":
            tracked = self.tracker.previous.get(intent.target)
            self.requested_host = (tracked[1].key, intent.target, at) if tracked else None
        self.policy.sent(intent.action, at)

    def _recall_hit(self, obs, hud, hp):
        # A short portrait gap can split the damage history while a camp
        # hits the recalling player. Require a sent recall, a visible cast,
        # then repeated lower readings with a usable, non-casting button.
        previous, self.cast_drops = self.cast_drops, 0
        if not (
            self.now < self.recall_until
            and 0 < self.now - self.policy.sent_at.get("recall", -100) < 8
            and hud.get("roster") == "verified" and hud.get("form") == "normal"
            and obs.fresh("health") and obs.fresh("minimap") and hp
            and sum(b.team == "self" and b.confidence >= .9 and b.hp == hp for b in obs.bars) == 1
        ):
            return False
        if hud.get("recall") == "casting":
            self.cast_health = self.now, hp
        elif (
            self.cast_health and hud.get("recall") == "ready"
            and 0 < self.now - self.cast_health[0] <= 1.5
            and self.cast_health[1] - hp >= 3
        ):
            self.cast_drops = previous + 1
        return self.cast_drops >= 3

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
        # A distant ally across the jungle is not local cover. Back away
        # before hostile portraits obscure the last verified position.
        if (
            hud.get("roster") == "verified" and not nearby and near
            and hud.get("form") != "attached" and me.screen and me.hp
            and (count >= 2 or hurt)
        ):
            self.disengage_until = self.now + 2.0
        # In a solo engagement a bar crossing the camera edge can vanish
        # for a few frames. Do not immediately route back through the enemy.
        # A retreat still needs current player evidence and a safe map step.
        if (
            hud.get("form") == "attached" or not me.screen or not me.hp
            or not near and not self.recent_danger
            or any(
                a.source == "both" and a.hp is not None and a.hp > RETREAT_HP_THRESHOLD
                and distance(me, a, self.scale) < 500 for a in allies
            )
        ):
            self.disengage_until = -1.0
        if (
            danger
            or tower
            or hurt
            or hud.get("recall") in {"cancelled", "finished"}
        ):
            self.recall_until = -1.0
        elif hud.get("recall") == "casting":
            self.recall_until = max(self.recall_until, self.now + 0.6)
        is_recalling = self.now < self.recall_until
        self.fsm.update(world, level, SimpleNamespace(is_recalling=is_recalling))
        # React on the current low reading. For sustained damage with a
        # nearby enemy, also account for the next short control interval.
        falling = (
            near and hurt and me.hp is not None and rates.get(me.id, 0) < 0
            and me.hp + max(-10, .35 * rates[me.id]) < RETREAT_HP_THRESHOLD
        )
        if not is_recalling and (
            (tower and hud.get("form") != "attached")
            or hud.get("form") != "attached" and (
                world.outnumbered or falling or self.now < self.disengage_until
                or me.hp is not None and me.hp < RETREAT_HP_THRESHOLD
            )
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

    def step(self, obs, *, overlap=None):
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
        if overlap and self.policy.config["has_attach_skill"]:
            # This is a position estimate only. Never synthesize a detector box or
            # credit a host, health measurement or confirmed recipient from it.
            me = Entity(
                me.id if me else "rider",
                self.policy.key,
                "self",
                overlap.position,
                overlap.anchor,
                None,
                0.9,
                "host_anchor",
            )
            entities = project_from_host(
                [me, *(e for e in entities if e.team != "self")], me, self.scale
            )
            result["overlap"] = overlap.missing
            result["rider_host"] = overlap.host
            if overlap.host and self.requested_host and 0 < obs.at - self.requested_host[2] <= 8:
                requested, target, _ = self.requested_host
                result["requested_host"] = requested
                result["rider_match"] = requested == overlap.host
                # Match across tracker ID changes without granting detach or
                # navigation. This observation is used only for cast feedback.
                if requested == overlap.host:
                    result["feedback_host"] = target
                else:
                    result["feedback_host"] = next(
                        (e.id for e in entities if e.team == "ally" and e.key == overlap.host), None
                    )
        if not me or me.hp == 0:
            return result, None, [], "dead" if me else "no_location"

        attached = hud.get("form") == "attached" and self.policy.config["has_attach_skill"]
        raw_hp = me.hp
        observed = entities
        if overlap:
            anchor, host_id = "host", None
        else:
            me, entities, anchor, host_id = attachment_anchor(me, entities, self.scale, attached)
        entities, rates = self.health.update(entities, self.now)
        if self._recall_hit(obs, hud, raw_hp):
            self.health.hurt = True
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
        self.field.update(obs, me, self.react_to_events and self.events.threat, observed)
        result.update(self.field.snapshot())
        shield = hud.get("roster") == "verified" and self.policy.config["has_attach_skill"]
        follow, protect, choice = self.selector.choose(
            me, allies, obs.at, rates, field=self.field, enemies=enemies,
            roster=hud.get("roster") == "verified",
            protection_range=self.policy.ranges["r"] if shield and me.screen and not attached else None,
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
        training = (
            hud.get("roster") == "verified" and hud.get("form") == "normal"
            and me.screen and raw_hp and obs.fresh("health") and obs.fresh("minimap")
        )
        block = None
        if training and raw_hp >= 65 and me.hp >= 65 and not world.outnumbered:
            nearby = [a for a in local_allies if a.hp and distance(me, a, self.scale) <= 850]
            if nearby:
                unit = min(nearby, key=lambda a: a.hp)
                self.last_cover = obs.at, tuple(
                    p + v / s for p, v, s in zip(me.map, delta(me, unit, self.scale), self.scale)
                )
                self.lane_until = obs.at + 6
            elif self.last_cover and 0 < obs.at - self.last_cover[0] <= .75:
                # Keep screening only with a current portrait near the last
                # observed bar. Never carry forward identity or hit points.
                nearby = [a for a in allies if a.map and a.confidence >= .8
                          and dist(a.map, self.last_cover[1]) <= 14]
                if len(nearby) != 1:
                    nearby = []
            if nearby and points and not self.field.exposed and battle != "recall":
                block = self.field.interpose(me, nearby, points)
            elif (
                self.last_cover and obs.at - self.last_cover[0] <= .45
                and battle == "fight" and not self.field.exposed and not self.health.hurt
                and raw_hp >= 80 and len(local_enemies) == 1
            ):
                block = Steering("cover_hold")
        elif not training or raw_hp < 45:
            self.lane_until = -1.0
            self.last_cover = None
        # Retain uncertainty for battle state and recall. Once it exceeds
        # the clearance used for steering, the old point is no longer a
        # reliable obstacle and can flip a retreat across the same wall.
        remembered = [
            e["map"] for e in self.threat_memory.missing
            if e["danger"] and e["uncertainty"] <= 35
        ]
        if attached or protect_window or battle == "recall":
            steering = Steering(
                "attached" if attached else "attach_guard" if protect_window else "recall"
            )
        elif self.policy.config["has_attach_skill"] and obs.at - self.policy.sent_at.get(
            "attach_teammate", -100
        ) < .8:
            steering = Steering("takeoff")
        elif block and (battle != "retreat" or not self.health.hurt and raw_hp >= 80):
            steering = block
            self.fsm.state = BattleState.FIGHT
            battle = "fight"
        elif battle == "retreat":
            steering = self.field.retreat(me, points + remembered, allies)
        elif battle == "fight":
            cover = protect or follow
            # A local carry may be visible only as a bar while their map
            # portrait is covered. Do not path across the enemy front line
            # to get behind a named ally in a different lane.
            if (
                hud.get("roster") == "verified" and cover and me.screen and me.hp
                and local_enemies and distance(me, cover, self.scale) > SAFE_DISTANCE_FOR_RECALL
            ):
                cover = None
            steering = self.field.position(me, cover, points, self.policy.config)
            if (
                steering.reason in {"no_target", "holding"} and me.screen and me.hp
                and points and (self.health.hurt or not cover)
            ):
                # A brief loss of the lane partner on the minimap is not
                # evidence that a healthy support should run all the way
                # home. Stay local and only take a cleared step. Never
                # project the hidden teammate into the current scene.
                prior = self.selector.previous.get(self.selector.target_key)
                if (
                    training and choice["selection"] == "missing_hold" and not cover
                    and prior and 0 < obs.at - prior[0] <= .65
                    and (
                        dist(me.map, prior[1]) <= 50
                        or dist(me.map, prior[1]) <= 70 and not self.health.hurt
                        and all(dist(me.map, p) >= 45 for p in points + remembered)
                    )
                    and raw_hp >= 80 and me.hp >= 80 and not local_enemies
                    and not self.field.exposed and not world.outnumbered
                ):
                    steering = Steering("cover_hold")
                else:
                    steering = self.field.retreat(me, points, allies)
        elif (
            training and self.now < self.lane_until and self.field.home
            and hypot(me.map[0] - self.field.home[0], me.map[1] - self.field.home[1]) > 85
            and (not follow or distance(me, follow, self.scale) > 1200)
        ):
            steering = Steering("guard_lane")
        elif follow is None and choice["selection"] != "missing_hold":
            steering = self.field.regroup(me)
        else:
            steering = self.field.guard(
                me, self.navigator.follow(me, follow, obs.at, field=self.field)
            )
        low = me.hp is not None and me.hp < RETREAT_HP_THRESHOLD
        escort = follow.map if follow else None
        if (
            training and battle == "follow" and not low and raw_hp >= RETREAT_HP_THRESHOLD
            and not self.health.hurt and not local_enemies
        ):
            key = self.selector.target_key
            if (
                not self.recent_danger and choice["selection"] == "missing_hold"
                and steering.reason == "no_target"
            ):
                # Revalidate a route only. Never restore a missing entity for a cast.
                last = self.selector.previous.get(key)
                if last and 0 < obs.at - last[0] <= .85 and dist(me.map, last[1]) > 18:
                    escort = last[1]
                    step = self.navigator.rendezvous(
                        me, escort, obs.at, self.field, points, escort=key
                    )
                    if step.reason == "rally":
                        steering = self.field.path_intent(step.path, "escort_route")
            if not self.recent_danger and escort and steering.reason in {"unreachable", "no_target"}:
                steering = self.navigator.resume_route(me, escort, self.field, points) or steering
            steering = self.navigator.escort_step(
                me, key, escort, steering, self.field, points + remembered
            )
        else:
            self.navigator.leg = None
        if (
            self.rally and steering.reason in {"no_target", "unreachable"}
            and (not training or choice["selection"] != "missing_hold")
            and battle == "follow" and not low
            and not self.field.exposed and not local_enemies and me.screen and me.hp is not None
            and not self.health.hurt and hud.get("form") != "deer"
            and obs.fresh("health") and obs.fresh("minimap")
        ):
            if not self.recent_danger:
                steering = self.navigator.rendezvous(me, self.rally, obs.at, self.field, points)
            elif (
                steering.reason == "unreachable" and hud.get("roster") == "verified"
                and hud.get("form") == "normal" and raw_hp is not None
                and raw_hp >= RETREAT_HP_THRESHOLD
            ):
                steering = self.navigator.leave_margin(
                    me, self.field, points + remembered, self.rally, obs.at
                ) or steering
        quiet_route = (
            training and battle == "follow" and not low and raw_hp >= RETREAT_HP_THRESHOLD
            and steering.reason in {"rally", "avoid_tower", "map", "approach", "escort_route"}
            and not self.recent_danger and not local_enemies
        )
        if quiet_route:
            steering = self.navigator.shorten_bend(me, self.field, steering, points + remembered)
        if quiet_route and not self.health.hurt and steering.reason != "detour":
            steering = self.navigator.round_corner(me, self.field, steering, points)
        else:
            self.navigator.corner = None
        if (
            training and self.now >= self.recall_until and hud.get("recall") != "casting"
            and (
                battle == "retreat"
                or not low and raw_hp >= RETREAT_HP_THRESHOLD
                and (follow or self.last_cover or points or self.rally or self.field.home)
            )
        ):
            steering = self.navigator.keep_moving(
                me, self.field, steering, points + remembered,
                escort=escort, retreat=battle == "retreat",
            )
        else:
            self.navigator.reset_steps()
        proposals = []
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
        if hud.get("form") in {"normal", "deer"}:
            self.detach_sent = False
        clear = (
            attached
            and not self.detach_sent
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
        result["can_detach"] = bool(clear and obs.at - self.shield_since >= 0.18)
        facts = Facts(
            obs.at,
            me,
            local_allies,
            spell_targets(obs, local_enemies),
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
            bool(
                shield and protect and (
                    self.recent_danger and protect.hp is not None and protect.hp < 75
                    or rates.get(protect.id, 0) < -5
                    or any(distance(protect, e, self.scale) < 900 for e in enemies)
                )
            ),
        )
        state = self.policy.normalize(facts)
        if battle != "recall":
            if me.screen:
                proposals.extend(self.policy.skills(facts, state))
            if battle != "retreat" and not low and hud.get("form") != "deer":
                self.pending_offer = hud.get("offer_id")
                if self.pending_offer and self.pending_offer == self.purchased_offer:
                    hud["buy_item"] = "unknown"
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
            in_enemy_tower=bool(me.map and self.field.in_enemy_tower(me.map)),
            threat=level.value,
            focus=getattr(self.threat.detect_focus_fire(world), "entity_id", None),
            navigation=steering.reason,
            path=steering.path,
            replans=self.navigator.replans,
            no_route=self.navigator.no_route,
        )
        if overlap:
            proposals = [i for i in proposals if i.action in {"cast_q", "cast_e"}]
        return result, state, proposals, ""
