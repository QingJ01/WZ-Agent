"""A transient pause cannot grant a new device, match, mode, scope or hero."""

from dataclasses import dataclass
from math import isfinite

IDENTITY_FAULTS = {"selection_mismatch", "unsupported_hero", "ambiguous_self", "identity_changed"}
HARD = {
    "practice_unconfirmed",
    "arena_mismatch",
    "wrong_device",
    "stale_generation",
    "out_of_order",
    "layout_changed",
    "manual_intervention",
    "invalid_action",
    "old_episode",
    "match_cancelled",
    "retry_budget",
    "stage_timeout",
    "strategy_unavailable",
    "unexpected_transition",
}
CRITICAL = ("ui", "minimap", "health", "arena")
CONFIRM = 3
MAX_FAULTS = 3
MAX_WAIT = 2.5


@dataclass
class Suspension:
    reason: str
    started: float
    stage: str
    episode: int
    hero: str
    good: int = 0
    faults: int = 1

    def matches(self, d):
        return (
            d.stage == self.stage
            and d.episode == self.episode
            and (
                self.stage != "in_game"
                or (
                    d.world.get("practice") is True
                    and (not self.hero or self.hero == d.world.get("hero_key"))
                )
            )
        )

    def confirm(self, obs, d, now):
        # _invalid has independently checked serial, generation, layout, UI,
        # current self identity, legal proposals and practice provenance.
        window = min([230] + [i.ttl_ms for i in d.accepted])
        roles = (
            tuple(k for k in CRITICAL if k != "arena" or obs.arena_map)
            if d.stage == "in_game"
            else ("ui",)
        )
        if (
            not self.matches(d)
            or not isfinite(now - obs.at)
            or (now - obs.at) * 1000 >= window
            or not all(obs.fresh(k) for k in roles)
        ):
            self.good = 0
            return False
        self.faults = 0
        self.good += 1
        return self.good >= CONFIRM
