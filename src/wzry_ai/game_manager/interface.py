"""Read-only UI detection. No click executor or emulator dependency."""

from __future__ import annotations

from hashlib import sha256
from pathlib import Path

from dataclasses import replace

import cv2
import numpy as np

from wzry_ai.config.base import HERO_SELECT_PRIORITY
from wzry_ai.config.templates import TEMPLATE_CONFIDENCE_THRESHOLDS, TEMPLATE_ROI
from wzry_ai.runtime.contracts import Interface
from wzry_ai.utils.resource_resolver import get_runtime_path_resolver
from .state_definitions import GameState, STATE_SIGNATURES

# Practice starts in a user-authenticated hall. Menu entries for ranked play are
# visible in the hall too and never constitute evidence of a ranked match alone.
BLOCKERS = {
    "rest": "rest_popup",
    "health_cooldown": "health_cooldown",
    "start_game": "select_zone",
    "ranking_match": "ranking_match_select",
    "ranking_hero_select": "ranking_hero_select",
    "ban_pick": "ranking_ban_pick",
    "wzry_icon": "launcher",
    **{f"close{i}": "update_log" for i in range(1, 5)},
}
ALIASES = {
    "return_room": "return_to_the_room",
    "start_practice": "start_practicing",
    "Hero_Confirm": "hero_confirm",
    "hero_selection": "select_hero",
}
SHARED = {"match_confirm", "hero_confirm", "confirm"}
REQUIRED = {
    "select_hero",
    "game_lobby",
    "battle",
    "battle_mode",
    "5v5_canyon",
    "wangzhe_canyon",
    "ai_mode",
    "ai_mode_choose",
    "ai_quick",
    "ai_bronze",
    "start_practicing",
    "start_match",
    "lane_support",
    "match_confirm",
    "confirmed",
    "VS",
    "victory",
    "victory1",
    "defeat",
    "continue",
    "match_statistics",
    "stats",
    "return_to_the_room",
    "ranking",
    "all_lane",
    "canyon_match",
    "ranking_support",
    "ranking_confirm",
    *BLOCKERS,
}
THRESHOLDS = {}
for rule in TEMPLATE_CONFIDENCE_THRESHOLDS.values():
    names = rule["parent_template"]
    for name in [names] if isinstance(names, str) else names:
        THRESHOLDS[name] = max(THRESHOLDS.get(name, 0), rule["threshold"])
    for name, threshold in (rule["sub_modes"] or {}).items():
        THRESHOLDS[ALIASES.get(name, name)] = threshold


def classify(matches, previous="unknown"):
    """Convert qualified hits to facts. Shared confirm graphics need stage-specific evidence."""
    matches = {k: v for k, v in matches.items() if v[0] >= max(0.8, THRESHOLDS.get(k, 0.9))}
    hits = {k: p for k, (_, p) in matches.items()}

    def identified(state, name, blocked="", selected=""):
        score = matches[name][0]
        if score < STATE_SIGNATURES[GameState(state)].required_confidence:
            return Interface()
        return Interface(state, score, hits, selected, blocked)

    for key, state in BLOCKERS.items():
        if key in hits:
            return identified(state, key, "manual_intervention")
    if "ranking_support" in hits or "ranking_confirm" in hits:
        return Interface("ranking_hero_select", 1.0, blocked="ranking")
    confirm = matches.get("match_confirm")
    for key in SHARED:
        hits.pop(key, None)
    for name in ("victory", "victory1", "defeat"):
        if name in hits and "game_lobby" not in hits and "battle" not in hits:
            return identified("game_end", name)
    if "return_to_the_room" in hits:
        return identified("return_to_room", "return_to_the_room")
    if "match_statistics" in hits or "stats" in hits:
        return identified(
            "post_match_stats", "match_statistics" if "match_statistics" in hits else "stats"
        )
    if "continue" in hits:
        if previous not in {"game_end", "mvp_display", "in_game"}:
            return Interface(blocked="ambiguous_continue")
        return identified("mvp_display", "continue")
    if "VS" in hits:
        return identified("game_loading_vs", "VS")
    if "game_lobby" in hits and not {"select_hero", "canyon_match"} & hits.keys():
        return identified("hall", "game_lobby")
    if "select_hero" in hits:
        if confirm:
            hits["hero_confirm"] = confirm[1]
        selected = [k[6:] for k in hits if k.startswith("skill:")]
        if len(selected) > 1:
            return Interface(blocked="ambiguous_hero")
        return identified("hero_select", "select_hero", selected=selected[0] if selected else "")
    if "lane_support" in hits:
        return identified("lane_select", "lane_support")
    if "confirmed" in hits and previous in {"match_found", "match_confirmed", "matching"}:
        return identified("match_confirmed", "confirmed")
    if confirm:
        if previous in {"matching", "battle_room", "match_found", "battle_start_practice"}:
            hits["match_confirm"] = confirm[1]
            return identified("match_found", "match_confirm")
        return Interface(blocked="ambiguous_confirm")
    if "start_match" in hits:
        return identified("battle_room", "start_match")
    if "ai_mode_choose" in hits:
        return identified("battle_ai_mode", "ai_mode_choose")
    if "wangzhe_canyon" in hits:
        if "ai_mode" in hits:
            return identified("battle_5v5_type", "wangzhe_canyon")
        return identified("battle_5v5_sub", "wangzhe_canyon")
    if "battle_mode" in hits and not {"ai_mode", "canyon_match"} & hits.keys():
        return identified("battle_mode_select", "battle_mode")
    return Interface()


class InterfaceReader:
    def __init__(self, root=None):
        resolver = get_runtime_path_resolver()
        folder = Path(root or resolver.templates_dir())
        self.templates = {}
        self.scaled = {}
        fingerprint = sha256()

        def register(name, path):
            if not path.is_file():
                return
            raw = path.read_bytes()
            tile = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_GRAYSCALE)
            if tile is not None and tile.std() > 1:
                self.templates[name] = tile
                self.scaled[name] = cv2.resize(
                    tile, None, fx=0.25, fy=0.25, interpolation=cv2.INTER_AREA
                )
                fingerprint.update(name.encode() + raw)

        for name in sorted(REQUIRED):
            register(name, folder / f"{name}.png")
        for key in HERO_SELECT_PRIORITY:
            register(f"hero:{key}", resolver.heroes_dir() / f"{key}.jpg")
            register(f"skill:{key}", folder / "hero_skills" / f"{key}_skill.png")
        self.fingerprint = fingerprint.hexdigest()
        self.previous = "unknown"

    def coverage(self):
        result = {}
        for state in GameState:
            sig = STATE_SIGNATURES.get(state)
            names = [ALIASES.get(n, n) for n in sig.primary_templates] if sig else []
            result[state.value] = {
                "templates": names,
                "missing": [n for n in names if n not in self.templates],
                "group": sig.group if sig else "unknown",
                "manual": state.value in BLOCKERS.values() or state == GameState.UNKNOWN,
            }
        return result

    def _match(self, name, gray, small):
        tile = self.templates[name]
        h, w = tile.shape
        roi = TEMPLATE_ROI.get("start_practice" if name == "start_practicing" else name)
        if roi:
            x, y = roi["x"], roi["y"]
            patch = gray[y : y + roi["h"], x : x + roi["w"]]
        else:
            coarse = self.scaled[name]
            if any(a > b for a, b in zip(coarse.shape, small.shape)):
                return
            _, score, _, (left, top) = cv2.minMaxLoc(
                cv2.matchTemplate(small, coarse, cv2.TM_CCOEFF_NORMED)
            )
            if score < 0.45:
                return
            x, y = max(0, 4 * left - 6), max(0, 4 * top - 6)
            patch = gray[y : y + h + 16, x : x + w + 16]
        if patch.shape[0] < h or patch.shape[1] < w:
            return
        _, score, _, (u, v) = cv2.minMaxLoc(cv2.matchTemplate(patch, tile, cv2.TM_CCOEFF_NORMED))
        if score >= max(0.8, THRESHOLDS.get(name, 0.9)):
            return min(1.0, score), (x + u + w // 2, y + v + h // 2)

    def observe(self, frame, *, battle_only=False):
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        small = cv2.resize(gray, None, fx=0.25, fy=0.25, interpolation=cv2.INTER_AREA)
        matches = {}
        for name in self.templates:
            if (
                battle_only
                and name not in BLOCKERS
                and name
                not in {
                    "victory",
                    "victory1",
                    "defeat",
                    "continue",
                    "match_statistics",
                    "stats",
                    "return_to_the_room",
                    "game_lobby",
                    "battle",
                    "ranking_support",
                    "ranking_confirm",
                    "match_confirm",
                    "canyon_match",
                    "VS",
                    "select_hero",
                }
            ):
                continue
            if ":" in name and "select_hero" not in matches:
                continue
            hit = self._match(name, gray, small)
            if hit:
                matches[name] = hit
        result = classify(matches, self.previous)
        if result.state == "battle_ai_mode":

            def highlighted(name, threshold):
                if name not in matches:
                    return False
                cx, cy = matches[name][1]
                h, w = self.templates[name].shape
                return gray[cy - h // 2 : cy + h // 2, cx - w // 2 : cx + w // 2].mean() >= threshold

            if highlighted("ai_quick", 100):
                phase = (
                    "battle_start_practice" if highlighted("ai_bronze", 110) else "battle_ai_difficulty"
                )
                result = replace(result, state=phase)
        if result.state != "unknown" or result.blocked:
            self.previous = result.state
        return result
