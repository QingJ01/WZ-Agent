"""Hero policies operating on the same immutable, frame-local facts."""

from __future__ import annotations

from dataclasses import dataclass, replace
from math import hypot

from wzry_ai.battle.yao_decision_brain import (
    CooldownState,
    TargetSummary,
    YaoDecisionBrain,
    YaoDecisionState,
)
from wzry_ai.config.base import HEAL_RANGE, REDEMPTION_RANGE
from wzry_ai.config.hero_profiles import PROFILES
from wzry_ai.control.aim import plan
from wzry_ai.detection.fusion import Entity
from wzry_ai.learning.human_policy import RUNTIME_EXECUTABLE_ACTION_NAMES
from wzry_ai.runtime.contracts import Intent
from .hero_skill_logic_base import EpisodeSkillBase


@dataclass
class Facts:
    at: float
    me: Entity
    allies: list[Entity]
    enemies: list[Entity]
    protect: Entity | None
    hud: dict[str, str]
    battle: str
    mode: str
    moving: bool
    stable: bool
    entities: tuple = ()
    scale: tuple = (19.0, 19.0)
    aim: bool = False
    can_detach: bool = False
    host_id: str = ""

    def gesture(self, key, action, target):
        return plan(
            key,
            action,
            self.me,
            target,
            self.entities or [*self.allies, *self.enemies],
            self.scale,
            self.aim,
            attached=self.hud.get("form") == "attached" and key == "yao",
        )


def _ellipse(delta, radii):
    dx, dy = delta
    width, up, down = radii
    return (dx / width) ** 2 + (dy / (up if dy < 0 else down)) ** 2 <= 1


def _target(me, e, ranges):
    vector = (e.screen[0] - me.screen[0], e.screen[1] - me.screen[1])
    return TargetSummary(
        hypot(*vector),
        e.hp,
        **{
            "in_" + key + "_range": _ellipse(vector, radius)
            for key, radius in {
                **ranges,
                "attack": (569, 300, 471),
                "active_item": REDEMPTION_RANGE,
                "f": HEAL_RANGE,
            }.items()
        },
        source=e.source,
    )


def _key(e):
    return e.id if e else ""


class SupportPolicy(EpisodeSkillBase):
    def __init_subclass__(cls):
        super().__init_subclass__()
        profile = next((p for p in PROFILES.values() if p.policy == cls.__name__), None)
        if profile is None:
            return
        cls.special = frozenset(profile.skills)
        cls.ranges = profile.ranges
        cls.attached_ranges = profile.attached_ranges
        cls.ultimate = "attach_teammate" if profile.attached_ranges else "cast_r"

    def normalize(self, f: Facts):
        def available(action, name, delay=0.75):
            return self.ready(action, f.at, f.hud, name, delay)

        cds = CooldownState(
            available("cast_q", "q"),
            available("cast_e", "e"),
            available(self.ultimate, "r", 1.5),
            available("cast_f", "f", 3.0),
            available("cast_active_item", "active_item", 2.0),
            available("recover", "recover", 3.0),
            self.config["basic_attack"]["enabled"] and available("basic_attack", "attack", 0.5),
        )
        form = f.hud.get("form", "unknown") if self.config["has_attach_skill"] else "unknown"
        ranges = self.attached_ranges if form == "attached" else self.ranges
        return YaoDecisionState(
            form,
            f.battle,
            f.mode,
            f.me.hp,
            f.moving,
            f.stable,
            tuple(_target(f.me, a, ranges) for a in f.allies),
            tuple(_target(f.me, e, ranges) for e in f.enemies),
            cds,
        )

    def defense(self, f, s):
        low = [a for a in s.teammates if a.health is not None and a.health < 50 and a.in_f_range]
        if s.cooldowns.f_ready and (len(low) >= 2 or (s.self_health is not None and s.self_health < 30)):
            yield Intent("cast_f", "emergency_support", 95)
        if (
            s.cooldowns.active_item_ready
            and f.protect
            and f.protect.hp < 50
            and any(
                e.id == f.protect.id and t.in_active_item_range for e, t in zip(f.allies, s.teammates)
            )
        ):
            yield Intent("cast_active_item", "shield_low_ally", 85, target=f.protect.id)
        if (
            s.cooldowns.recover_ready
            and not f.enemies
            and s.self_health is not None
            and s.self_health < 55
        ):
            yield Intent("recover", "safe_recovery", 75)

    def adjust(self, at, signals):
        return signals


class YaoPolicy(SupportPolicy):
    learned_actions = frozenset(RUNTIME_EXECUTABLE_ACTION_NAMES)

    def __init__(self, key, display):
        super().__init__(key, display)
        self.brain = YaoDecisionBrain()
        self.attached_until = -1.0
        self.last_form = "unknown"
        self.last_attached = -100.0
        self.chain_until = -1.0
        self.chain_target = ""

    def sent(self, action, at):
        super().sent(action, at)
        if self.last_form == "deer" and action == "cast_q":
            self.chain_until = at + 1.6
        if action == "attach_teammate":
            self.chain_until = -1.0

    def normalize(self, f):
        state = super().normalize(f)
        if f.hud.get("r") == "ready" and (
            f.at < self.chain_until
            or self.last_attached > self.sent_at.get("attach_teammate", -100.0)
        ):
            state = replace(state, cooldowns=replace(state.cooldowns, r_ready=True))
        return state

    def adjust(self, at, signals):
        self.last_form = signals.get("form", "unknown")
        if self.last_form == "attached":
            self.last_attached = at
            self.attached_until = at + self.config["attach_protect_duration"]
        return signals

    def skills(self, f, s):
        if s.yao_state == "unknown":
            return
        aim = (
            f.gesture(self.key, "attach_teammate", f.protect) if s.yao_state != "attached" else None
        )
        if s.yao_state == "deer":
            if s.cooldowns.q_ready and s.cooldowns.r_ready and aim is not None:
                self.chain_target = f.protect.id
                yield Intent(
                    "cast_q", "deer_to_attach", 100, target=f.protect.id, expected=("form=normal",)
                )
            return
        if (
            s.yao_state == "attached"
            and f.can_detach
            and f.at - self.sent_at.get("detach", -100) > 2
        ):
            yield Intent(
                "detach", "shield_preserved", 72, target=f.host_id, expected=("form=normal",)
            )
        chain = f.at < self.chain_until and f.protect and f.protect.id == self.chain_target
        # An observed ready icon overrides the old blind five-second delay.
        can_attach = (
            s.yao_state == "normal"
            and aim is not None
            and (chain or f.at - self.last_attached >= 0.18)
            and f.at - self.sent_at.get("detach", -100) > 1.5
        )
        safe = replace(
            s, cooldowns=replace(s.cooldowns, r_ready=bool(s.cooldowns.r_ready and can_attach))
        )
        for action in self.brain.decide(safe).actions:
            name = action.action
            if name == "stay_attached":
                continue
            target = ""
            if action.target and "index" in action.target:
                group = f.allies if name in {"attach_teammate", "cast_active_item"} else f.enemies
                target = group[action.target["index"]].id
            if name == "attach_teammate":
                yield Intent(
                    name,
                    "deer_reattach" if chain else action.reason,
                    98 if chain else action.priority,
                    target=f.protect.id,
                    expected=("form=attached",),
                    aim=aim,
                )
                continue
            direction = ()
            if name == "cast_q" and f.aim:
                direction = f.gesture(
                    self.key, name, next((e for e in f.enemies if e.id == target), None)
                )
                if direction is None:
                    continue
            yield Intent(name, action.reason, action.priority, target=target, aim=direction)


class CaiPolicy(SupportPolicy):

    def skills(self, f, s):
        yield from self.defense(f, s)
        injured = [t for t in s.teammates if t.health is not None and 0 < t.health < 72 and t.in_q_range]
        emergency = [
            t for t in s.teammates if t.health is not None and 0 < t.health < 35 and t.in_r_range
        ]
        own = s.self_health
        if s.cooldowns.r_ready and (emergency or own is not None and own < 35):
            yield Intent("cast_r", "critical_heal", 96, target=_key(f.protect))
        if s.cooldowns.q_ready and (injured or own is not None and own < 65):
            yield Intent("cast_q", "area_heal", 80)
        if f.battle != "retreat" and s.cooldowns.e_ready and any(t.in_e_range for t in s.enemies):
            if not f.aim:
                yield Intent("cast_e", "control_opportunity", 55)
            else:
                for e, t in sorted(zip(f.enemies, s.enemies), key=lambda row: row[1].distance):
                    if not t.in_e_range:
                        continue
                    aim = f.gesture(self.key, "cast_e", e)
                    if aim is not None:
                        yield Intent("cast_e", "control_opportunity", 55, target=e.id, aim=aim)
                        break


class MingPolicy(SupportPolicy):

    def skills(self, f, s):
        yield from self.defense(f, s)
        link = f.hud.get("link", "unknown")
        if link not in {"none", "ally", "enemy"}:
            return
        aim = f.gesture(self.key, "cast_q", f.protect)
        actual = f.hud.get("linked_id", "")
        linked = next(
            (
                (a, t)
                for a, t in zip(f.allies, s.teammates)
                if a.id == actual and a.key and a.hp and a.source == "both"
            ),
            None,
        )
        # A coloured icon indicates a team, never the specific recipient.
        if link == "ally" and linked:
            e, t = linked
            if (
                s.cooldowns.r_ready
                and s.self_health is not None
                and s.self_health >= 65
                and t.in_r_range
                and t.health < 38
                and f.battle != "retreat"
            ):
                yield Intent("cast_r", "linked_ally_critical", 94, target=e.id)
            if s.cooldowns.e_ready and t.health < 45 and f.hud.get("stance") == "attack":
                yield Intent("cast_e", "defensive_stance", 74, target=e.id)
        switch = (
            link == "none"
            or link == "enemy"
            or (
                link == "ally"
                and linked
                and f.protect
                and linked[0].id != f.protect.id
                and linked[0].hp - f.protect.hp >= 25
            )
        )
        if (
            switch
            and f.protect
            and s.cooldowns.q_ready
            and f.battle != "retreat"
            and f.at - self.sent_at.get("cast_q", -100) >= 2.5
            and aim is not None
        ):
            yield Intent(
                "cast_q", "link_ally", 72, target=f.protect.id, expected=("link=ally",), aim=aim
            )
        if (
            s.cooldowns.attack_ready
            and not f.moving
            and f.battle == "fight"
            and any(t.in_attack_range for t in s.enemies)
        ):
            yield Intent("basic_attack", "assist_attack", 20)
