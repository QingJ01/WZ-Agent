"""Validate a single frame's proposals before any transport can be chosen."""

from __future__ import annotations

from dataclasses import asdict, replace
from math import hypot

from wzry_ai.config.keys import ACTION_KEYS
from wzry_ai.runtime.contracts import Intent

MAINTENANCE = {"level_1", "level_2", "level_ult", "buy_item"}
UI_TARGETS = {
    "battle",
    "5v5_canyon",
    "ai_mode",
    "ai_quick",
    "ai_bronze",
    "start_practicing",
    "start_match",
    "match_confirm",
    "hero_confirm",
    "lane_support",
    "all_lane",
    "continue",
    "return_to_the_room",
    "hero:yao",
    "hero:caiwenji",
    "hero:mingshiyin",
}
SIGNALS = {
    "attach_teammate": "form=attached",
    "cast_q": "q=cooldown",
    "cast_e": "e=cooldown",
    "cast_r": "r=cooldown",
    "cast_f": "f=cooldown",
    "cast_active_item": "active_item=cooldown",
    "recover": "recover=cooldown",
    "recall": "recall=casting",
    "basic_attack": "attack=cooldown",
}


def valid_shape(i: Intent):
    if type(i.ttl_ms) is not int or not 0 < i.ttl_ms <= (450 if i.scope == "ui" else 250):
        return False
    if i.source not in {"rule", "policy"} or (
        i.source == "policy" and i.action not in {"cast_q", "cast_e", "basic_attack"}
    ):
        return False
    if i.scope == "ui":
        return (
            i.action == "tap"
            and i.source == "rule"
            and i.target in UI_TARGETS
            and len(i.point) == 2
            and 0 <= i.point[0] < 1920
            and 0 <= i.point[1] < 1080
        )
    if i.action in MAINTENANCE:
        return i.scope == "maintenance" and i.source == "rule" and not i.point
    if i.scope != "battle":
        return False
    if i.action == "move":
        return i.source == "rule" and len(i.point) == 2 and 0.999 <= hypot(*i.point) <= 1.001
    return i.action in ACTION_KEYS and not i.point and not (i.source != "rule" and i.action == "recall")


def arbitrate(proposals, *, allowed, stage, concurrent=True, learned=()):
    accepted = []
    rejected = []
    busy = set()
    for intent in sorted(proposals, key=lambda i: -i.priority):
        name = intent.action
        reason = ""
        if not valid_shape(intent) or name not in allowed:
            reason = "invalid_action"
        elif intent.source != "rule" and (intent.source != "policy" or name not in learned):
            reason = "policy_forbidden"
        elif (stage == "in_game") != (intent.scope != "ui"):
            reason = "wrong_phase"
        elif intent.scope == "ui" and intent.reason != stage:
            reason = "stale_ui"
        channel = "move" if name == "move" else "button"
        exclusive = intent.scope != "battle" or name == "recall" or not concurrent
        if not reason and (channel in busy or "all" in busy or (busy and exclusive)):
            reason = "conflict"
        if reason:
            rejected.append((name, reason))
            continue
        accepted.append(intent)
        busy.add("all" if exclusive else channel)
    return tuple(accepted), tuple(rejected)


class Feedback:
    def __init__(self):
        self.pending = {}

    def note(self, obs, receipt, intent):
        expected = intent.expected or ((SIGNALS[intent.action],) if intent.action in SIGNALS else ())
        if expected:
            limit = obs.at + (4 if intent.scope == "ui" else 1.0)
            self.pending[receipt.request_id] = (receipt, expected, obs.frame, obs.at, limit)

    def check(self, obs, *, linked_id=None, allow_hud=True):
        results = []
        for key, (receipt, expected, frame, sent, limit) in list(self.pending.items()):
            if obs.frame <= frame or obs.at <= sent:
                continue
            matched = False
            if obs.at <= limit and not obs.ui.blocked:
                for condition in expected:
                    name, sep, value = condition.partition("=")
                    if not sep:
                        matched = obs.fresh("ui") and obs.ui.state == name and not obs.ui.blocked
                    elif name == "selected":
                        matched = obs.fresh("ui") and obs.ui.selected == value and not obs.ui.blocked
                    elif allow_hud and obs.ui.state == "in_game" and obs.fresh("icons"):
                        matched = obs.signals.get(name) == value
                        if name == "link" and receipt.target:
                            # Team colour alone does not verify a change of recipient.
                            matched = matched and linked_id == receipt.target
                    if matched:
                        break
            if matched or obs.at >= limit:
                result = replace(
                    receipt, feedback="confirmed" if matched else "unconfirmed", feedback_frame=obs.frame
                )
                item = asdict(result)
                if matched and "link=ally" in expected and linked_id:
                    item["actual_target"] = linked_id
                results.append(item)
                self.pending.pop(key)
        return results
