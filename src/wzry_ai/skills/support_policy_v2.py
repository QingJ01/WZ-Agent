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
from wzry_ai.control.aim import (
    BASIC_ATTACK_RANGE, attached_crowd, plan, training_attack_ok, visible_threat,
)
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
    escort: bool = False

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
                "attack": BASIC_ATTACK_RANGE,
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
            self.config["basic_attack"]["enabled"]
            and available("basic_attack", "attack", self.config["basic_attack"]["interval"]),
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

    def sequence(self, proposals, obs, world, *, concurrent):
        return proposals


class YaoPolicy(SupportPolicy):
    learned_actions = frozenset(RUNTIME_EXECUTABLE_ACTION_NAMES)

    def __init__(self, key, display):
        super().__init__(key, display)
        self.brain = YaoDecisionBrain()
        self.attached_until = -1.0
        self.last_form = "unknown"
        self.last_attached = -100.0
        self.on_training_ride = False
        self.ride_e_samples: int | None = None
        self.duel_since: float | None = None
        self.chain_until = -1.0
        self.chain_target = ""

    def sent(self, action, at):
        super().sent(action, at)
        if self.last_form == "deer" and action == "cast_q":
            self.chain_until = at + 1.6
        if action == "attach_teammate":
            self.chain_until = -1.0
        if action in {"attach_teammate", "detach"}:
            self.ride_e_samples = None
        elif action == "cast_e":
            self.ride_e_samples = 0 if self.on_training_ride else None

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
        self.on_training_ride = self.last_form == "attached" and signals.get("roster") == "verified"
        if not self.on_training_ride or at - self.last_attached > 1.5:
            self.ride_e_samples = None
        elif self.ride_e_samples is not None and self.ride_e_samples < 2:
            # A receipt alone does not prove the cast landed. Require two
            # consecutive countdown observations in the feedback window.
            elapsed = at - self.sent_at["cast_e"]
            if elapsed > 1:
                self.ride_e_samples = None
            elif elapsed > 0:
                self.ride_e_samples = self.ride_e_samples + 1 if signals.get("e") == "cooldown" else 0
        if self.last_form == "attached":
            self.last_attached = at
            self.attached_until = at + self.config["attach_protect_duration"]
        return signals

    def sequence(self, proposals, obs, world, *, concurrent):
        # A single visible frame may be the only chance for a second E.
        # Defer Q for this frame only. Both paths still require a legal E
        # and the writer must recognize the original, unmodified intent.
        if self.ride_e_samples == 2 and any(i.action == "cast_e" for i in proposals):
            self.duel_since = None
            return [i for i in proposals if i.action != "cast_q"]
        if obs.signals.get("roster") != "verified" or self.last_form != "normal":
            self.duel_since = None
            return proposals

        # Both camera and map paths share the same actual send times. A tap
        # must never replace the joystick on a single-touch transport.
        attack = next((i for i in proposals if i.action == "basic_attack"), None)
        since_attack = obs.at - self.sent_at.get("basic_attack", -100)
        area = next((i for i in proposals if i.action == "cast_e"), None)
        # After an actual tap the attack interval hides its proposal. Recheck
        # the current E target before allowing any wind-up time.
        candidate = attack or (area if since_attack < .2 else None)
        if (
            not candidate or not self.config["basic_attack"]["enabled"]
            or not concurrent and any(i.action == "move" for i in proposals)
            or obs.at - self.sent_at.get("attach_teammate", -100) < .8
            or obs.at - self.sent_at.get("cast_e", -100) < .25
            or not training_attack_ok(obs, world, candidate.target)
        ):
            self.duel_since = None
            return [i for i in proposals if i.action != "basic_attack"]

        # Against one opponent, leave room for a single sword tap between
        # control and the area spell that darkens the sword. Never hold E
        # for a missing target, an emergency, or a second basic attack.
        duel = (
            (world.get("hp_raw") or 0) >= 65 and world.get("battle") == "fight"
            and sum(b.team == "enemy" and b.confidence >= .9 and bool(b.hp) for b in obs.bars) == 1
        )
        if duel and area:
            if self.duel_since is None:
                self.duel_since = obs.at
            # A rejected tap must not keep pushing E back indefinitely.
            waiting = attack and since_attack >= 1 and obs.at - self.duel_since < .35
            if waiting or since_attack < .2:
                proposals = [i for i in proposals if i.action != "cast_e"]
        else:
            self.duel_since = None
        if obs.at - self.sent_at.get("cast_q", -100) < .14:
            proposals = [i for i in proposals if i.action != "basic_attack"]
        return proposals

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
            yield Intent("detach", "shield_low", 72, target=f.host_id, expected=("form=normal",))
        chain = f.at < self.chain_until and f.protect and f.protect.id == self.chain_target
        training = f.hud.get("roster") == "verified"
        urgent = bool(f.protect and f.protect.hp is not None and f.protect.hp < 55)
        # Fight can outlive a visible threat. Following a healthy ally or
        # remembering an earlier fight alone must not spend the shield.
        danger = urgent or f.escort or any(t.in_q_range or t.in_e_range for t in s.enemies)
        # An observed ready icon overrides the old blind five-second delay.
        can_attach = (
            s.yao_state == "normal"
            and aim is not None
            and (not training or chain or danger or f.battle == "retreat")
            and (chain or f.at - self.last_attached >= 0.18)
            and f.at - self.sent_at.get("detach", -100) > 1.5
        )
        safe = replace(
            s, cooldowns=replace(s.cooldowns, r_ready=bool(s.cooldowns.r_ready and can_attach))
        )
        for action in self.brain.decide(safe, mobile_cover=training).actions:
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
                    "deer_reattach" if chain else "shield_urgent" if training and urgent else action.reason,
                    98 if chain else 94 if training and urgent else action.priority,
                    target=f.protect.id,
                    expected=("form=attached",),
                    aim=aim,
                )
                continue
            if training and name in {"cast_q", "cast_e", "basic_attack"}:
                if s.yao_state == "normal" and f.at - self.sent_at.get("attach_teammate", -100) < .55:
                    continue
                ranges = self.attached_ranges if s.yao_state == "attached" else self.ranges
                radius = BASIC_ATTACK_RANGE if name == "basic_attack" else ranges[name[-1]]
                targets = [e for e in f.enemies if e.hp] if name == "basic_attack" else f.enemies
                enemy = visible_threat(f.me, targets, radius, f.protect)
                if not enemy:
                    continue
                target = enemy.id
            direction = ()
            priority = action.priority
            if (
                training and s.yao_state == "attached" and name == "cast_e"
                and attached_crowd(f.me, f.enemies)
            ):
                priority = 60
            if name == "cast_q" and f.aim:
                direction = f.gesture(
                    self.key, name, next((e for e in f.enemies if e.id == target), None)
                )
                if direction is None:
                    continue
            yield Intent(name, action.reason, priority, target=target, aim=direction)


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
