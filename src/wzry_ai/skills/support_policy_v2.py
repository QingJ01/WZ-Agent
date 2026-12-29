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
    special = {"cast_q", "cast_e", "attach_teammate", "basic_attack"}
    learned_actions = frozenset(RUNTIME_EXECUTABLE_ACTION_NAMES)
    ultimate = "attach_teammate"
    ranges = {"q": (689, 364, 571), "e": (599, 316, 496), "r": (599, 316, 496)}
    attached_ranges = {"q": (827, 437, 685), "e": (719, 379, 595), "r": (599, 316, 496)}

    def __init__(self, key, display):
        super().__init__(key, display)
        self.brain = YaoDecisionBrain()
        self.attached_until = -1.0

    def adjust(self, at, signals):
        if signals.get("form") == "attached":
            self.attached_until = at + self.config["attach_protect_duration"]
        return signals

    def skills(self, f, s):
        if s.yao_state == "unknown":
            return
        if s.yao_state == "deer":
            if s.cooldowns.q_ready:
                yield Intent("cast_q", "deer_state_escape", 100)
            return
        # A tap has no directed aim. More than one eligible recipient is ambiguous.
        eligible = [a for a, t in zip(f.allies, s.teammates) if t.in_r_range and a.hp != 0]
        can_attach = (
            len(eligible) == 1
            and f.protect is not None
            and f.protect.id == eligible[0].id
            and f.at >= self.attached_until
            and s.yao_state == "normal"
        )
        safe = replace(s, cooldowns=replace(s.cooldowns, r_ready=s.cooldowns.r_ready and can_attach))
        for action in self.brain.decide(safe).actions:
            name = action.action
            if name == "stay_attached":
                continue
            target = ""
            if action.target and "index" in action.target:
                group = f.allies if name in {"attach_teammate", "cast_active_item"} else f.enemies
                target = group[action.target["index"]].id
            expected = ("form=attached",) if name == "attach_teammate" else ()
            yield Intent(name, action.reason, action.priority, target=target, expected=expected)


class CaiPolicy(SupportPolicy):
    special = {"cast_q", "cast_e", "cast_r"}
    ultimate = "cast_r"
    ranges = {"q": (600, 300, 450), "e": (500, 250, 400), "r": (700, 350, 550)}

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
            yield Intent("cast_e", "control_opportunity", 55)


class MingPolicy(SupportPolicy):
    special = {"cast_q", "cast_e", "cast_r", "basic_attack"}
    ultimate = "cast_r"
    ranges = {"q": (600, 350, 550), "e": (400, 250, 400), "r": (800, 400, 600)}

    def skills(self, f, s):
        yield from self.defense(f, s)
        link = f.hud.get("link", "unknown")
        if link not in {"none", "ally", "enemy"}:
            return
        candidates = [(e, t) for e, t in zip(f.allies, s.teammates) if t.in_q_range and e.hp != 0]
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
            and len(candidates) == 1
            and candidates[0][0].id == f.protect.id
            and not any(e.in_q_range for e in s.enemies)
        ):
            yield Intent("cast_q", "link_ally", 72, target=f.protect.id, expected=("link=ally",))
        if (
            s.cooldowns.attack_ready
            and not f.moving
            and f.battle == "fight"
            and any(t.in_attack_range for t in s.enemies)
        ):
            yield Intent("basic_attack", "assist_attack", 20)
