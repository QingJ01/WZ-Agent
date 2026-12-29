"""Temporal, side-effect-free workflow for the 5v5 practice path."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from math import dist

from wzry_ai.config.base import HERO_SELECT_MAX_RETRY, HERO_SELECT_PRIORITY
from wzry_ai.runtime.contracts import Intent, Observation
from .state_definitions import GameState, STATE_SIGNATURES
from .state_transitions import get_possible_next_states

AI_MENU = {"battle_ai_mode", "battle_ai_difficulty", "battle_start_practice"}
SETTLEMENT = {"game_end", "mvp_display", "post_match_stats", "return_to_room"}
PROTECTED = {
    "launcher",
    "update_log",
    "select_zone",
    "rest_popup",
    "health_cooldown",
    "ranking_match_select",
    "ranking_hero_select",
    "ranking_ban_pick",
}
PRACTICE_ONLY = {
    "battle_room",
    "match_found",
    "matching",
    "match_confirmed",
    "hero_select",
    "lane_select",
}
TARGETS = {
    "hall": "battle",
    "battle_mode_select": "5v5_canyon",
    "battle_5v5_type": "ai_mode",
    "battle_ai_mode": "ai_quick",
    "battle_ai_difficulty": "ai_bronze",
    "battle_start_practice": "start_practicing",
    "battle_room": "start_match",
    "match_found": "match_confirm",
    "lane_select": "lane_support",
    "hero_select": "hero_or_confirm",
    "game_end": "continue",
    "mvp_display": "continue",
    "post_match_stats": "return_to_the_room",
    "return_to_room": "return_to_the_room",
}
TIMEOUTS = {
    "matching": 120,
    "match_confirmed": 35,
    "game_loading_vs": 180,
    "hero_select": 75,
    "in_game": 0,
}
ALL_STATES = {s.value for s in GameState}


def coverage():
    result = {}
    for state in GameState:
        name = state.value
        sig = STATE_SIGNATURES.get(state)
        result[name] = {
            "source": "modal"
            if name == "in_game"
            else ("template" if sig and sig.primary_templates else "temporal"),
            "templates": sig.primary_templates if sig else [],
            "supported": name not in PROTECTED | {"unknown"},
            "allowed_from": sorted(s for s in ALL_STATES if name in get_possible_next_states(s)),
            "action": TARGETS.get(name, "observe"),
            "expected": get_possible_next_states(name),
            "timeout": TIMEOUTS.get(name, 25),
        }
    return result


@dataclass(frozen=True)
class FlowResult:
    stage: str
    blocked: str = ""
    intent: Intent | None = None
    ended: bool = False


class PracticeFlow:
    """Debounce state AND target. Confirm only a newly observed matching skill card."""

    def __init__(self, heroes=None, *, practice=False):
        self.heroes = tuple(HERO_SELECT_PRIORITY if heroes is None else heroes)
        if not self.heroes or not set(self.heroes) <= set(HERO_SELECT_PRIORITY):
            raise ValueError("选人名单含未注册英雄")
        self.practice = practice
        self.stage = "unknown"
        self.entered = 0.0
        self.selected = ""
        self.requested = ""
        self.cancelled = False
        self.last_seen = None
        self.stable = 0
        self.last_sent = -100.0
        self.attempts = Counter()
        self.waiting = False

    def _target(self, ui):
        if ui.state != "hero_select":
            return TARGETS.get(ui.state, "")
        if ui.selected:
            if ui.selected not in self.heroes or self.requested and ui.selected != self.requested:
                return ""
            return "hero_confirm"
        for hero in self.heroes:
            target = f"hero:{hero}"
            if target in ui.hits and self.attempts[target] < HERO_SELECT_MAX_RETRY:
                return target
        if "lane_support" in ui.hits:
            return "lane_support"
        return "all_lane" if "all_lane" in ui.hits else ""

    def step(self, obs: Observation):
        ui = obs.ui
        state = ui.state
        if ui.blocked or state in PROTECTED or state not in ALL_STATES:
            self.stable = 0
            self.practice = False
            self.requested = self.selected = ""
            return FlowResult(state, ui.blocked or "manual_intervention", ended=True)
        if not obs.fresh("ui", 350):
            return FlowResult(self.stage, "ui_" + obs.status.get("ui", "expired"))
        if state == "unknown":
            self.stable = 0
            # Silence after a start proposal permits waiting only, never another tap.
            if self.stage == "battle_room" and self.attempts["start_match"]:
                self.waiting = True
            return FlowResult(self.stage, "unknown_ui")
        if ui.confidence < max(0.8, STATE_SIGNATURES[GameState(state)].required_confidence):
            self.stable = 0
            return FlowResult(state, "ui_confidence")
        target = self._target(ui)
        point = ui.hits.get(target, ())
        evidence = (state, target, ui.selected)
        if (
            self.last_seen is None
            or self.last_seen[0] != evidence
            or obs.at - self.last_seen[2] > 1.5
            or bool(point) != bool(self.last_seen[1])
            or (point and dist(point, self.last_seen[1]) > 14)
        ):
            self.stable = 0
        self.last_seen = (evidence, point, obs.at)
        self.stable += 1
        if self.stable < 2 and state != "in_game":
            return FlowResult(state, "debounce")
        old = self.stage
        if state in SETTLEMENT and old not in SETTLEMENT | {"in_game"}:
            return FlowResult(state, "unexpected_transition")
        changed = state != old
        ended = False
        if changed:
            if (
                old != "unknown"
                and state not in get_possible_next_states(old)
                and not (state in {"hall", "in_game"} or (state in SETTLEMENT and old == "in_game"))
            ):
                return FlowResult(state, "unexpected_transition")
            self.entered = obs.at
            self.stage = state
            self.attempts.clear()
            self.last_sent = -100.0
            if state in SETTLEMENT or state in {"hall", "battle_room"}:
                self.selected = self.requested = ""
                ended = True
            if state in AI_MENU:
                self.practice = True
            if state == "hall":
                self.practice = False
                self.cancelled = False
            if state == "battle_room" and old in {"match_found", "matching", "match_confirmed"}:
                self.cancelled = True
            self.waiting = False
        if state == "battle_room" and (self.cancelled or self.waiting):
            return FlowResult(state, "match_cancelled", ended=True)
        limit = TIMEOUTS.get(state, 25)
        if limit and obs.at - self.entered > limit:
            return FlowResult(state, "stage_timeout", ended=ended)
        if state in (PRACTICE_ONLY | SETTLEMENT) and not self.practice:
            return FlowResult(state, "practice_unconfirmed", ended=ended)
        if not target:
            if state == "hero_select":
                return FlowResult(state, "hero_unconfirmed")
            return FlowResult(state, ended=ended)
        if not point or len(point) != 2 or not (0 <= point[0] < 1920 and 0 <= point[1] < 1080):
            return FlowResult(state, "missing_target", ended=ended)
        if self.attempts[target] >= HERO_SELECT_MAX_RETRY:
            return FlowResult(state, "retry_budget", ended=ended)
        if obs.at - self.last_sent < (1.25 if self.attempts[target] else 0.5):
            return FlowResult(state, "await_feedback", ended=ended)
        if target.startswith("hero:"):
            self.requested = target[5:]
        elif target == "hero_confirm":
            # selected comes from the independent skill-card observation, not the tap.
            self.selected = ui.selected
        expected = tuple(get_possible_next_states(state))
        if target.startswith("hero:"):
            expected = ("selected=" + self.requested,)
        self.attempts[target] += 1
        self.last_sent = obs.at
        return FlowResult(
            state,
            intent=Intent("tap", state, 100, "ui", target, point, ttl_ms=450, expected=expected),
            ended=ended,
        )
